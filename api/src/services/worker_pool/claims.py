"""The reusable worker's side of the pool protocol (all fenced in PostgreSQL)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, Uuid, bindparam, case, exists, func, insert, select, text, tuple_, update
from sqlalchemy.orm import aliased

from src.core.database import get_db_context, get_liveness_db_context
from src.models.orm.execution_workers import ExecutionWorker, ExecutionWorkerClaim
from src.models.orm.work_dispatches import WorkDispatch
from src.services.kubernetes_execution import load_kubernetes_policy, provider_warm_workers
from src.services.worker_pool.placement import allows_execution_claim, has_legacy_capacity_configuration
from src.worker.remote.fencing import fence_remote_owner
from src.worker.remote.protocol import EXECUTION_HANDLERS

# Shared with the capacity controller: launches and idle drains serialize.
CAPACITY_LOCK = "bifrost:worker-pool:capacity"
# Work that has waited this long without fitting anywhere stops executors
# that could hold it from claiming newer work, so it is never starved.
HEAD_OF_LINE_WAIT = timedelta(seconds=30)

# Handlers this worker build can run, by version. A dispatch for any other
# (handler, version) stays for a compatible worker.
SUPPORTED_HANDLERS = EXECUTION_HANDLERS
REMOTE_WORKER_HANDLERS = EXECUTION_HANDLERS
# Capacity stores names once; claim eligibility still uses every negotiated version.
REMOTE_WORKER_HANDLER_NAMES: tuple[str, ...] = tuple(
    dict.fromkeys(handler for handler, _version in REMOTE_WORKER_HANDLERS)
)


@dataclass(frozen=True)
class PoolClaim:
    dispatch_id: UUID
    handler: str
    message: dict[str, Any]
    subject_id: UUID
    memory_request_bytes: int
    # When the work was accepted: work handed back keeps its place in line.
    queued_at: datetime
    # A workflow run is claimed (PENDING -> RUNNING) in the same transaction
    # as its dispatch; this is its context. None when the consumer still has
    # to claim (agent runs) or when the run had already moved on.
    claimed: dict[str, Any] | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def admit_worker(
    incarnation_id: UUID, *, job_uid: str, pod_uid: str, version: str | None,
    execution_lane: str = "normal",
) -> UUID | None:
    """Bind this pod to its incarnation once; None if it was refused.

    Only the first pod of the UID-bound Job can admit: a second start of the
    same Job, or a pod of another Job, is refused. ``version`` is the build
    the pod runs (not the admitting API's), which decides when an upgrade
    replaces it; a pod that reports none counts as outdated.
    """
    now = _now()
    async with get_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return None
        return await db.scalar(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == incarnation_id,
                ExecutionWorker.state == "starting",
                ExecutionWorker.kubernetes_job_uid == job_uid,
                ExecutionWorker.kubernetes_pod_uid.is_(None),
                ExecutionWorker.execution_lane == execution_lane,
            )
            .values(
                state="ready",
                kubernetes_pod_uid=pod_uid,
                version=version,
                ready_at=now,
                heartbeat_at=func.now(),
                last_claim_at=now,
            )
            .returning(ExecutionWorker.id)
        )


async def admit_external_worker(
    incarnation_id: UUID, *, resource_uid: str, launcher_id: UUID, version: str | None, hostname: str,
    actual_handlers: list[str], actual_compute: list[str],
) -> UUID | None:
    """Bind an authenticated launcher. It remains starting through runtime setup."""
    async with get_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return None
        return await db.scalar(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == incarnation_id,
                ExecutionWorker.form == "external",
                ExecutionWorker.state == "starting",
                ExecutionWorker.capacity_resource_uid == resource_uid,
                ExecutionWorker.remote_launcher_id.is_(None),
                ExecutionWorker.version.is_not(None),
                ExecutionWorker.version == version,
                ExecutionWorker.supported_handlers.contained_by(actual_handlers),
                ExecutionWorker.supported_compute.contained_by(actual_compute),
            )
            .values(
                remote_launcher_id=launcher_id, version=version, hostname=hostname,
                heartbeat_at=func.now(),
            )
            .returning(ExecutionWorker.id)
        )


async def register_static_worker(
    *,
    hostname: str,
    supported_handlers: list[str] | None = None,
    incarnation_id: UUID | None = None,
    version: str | None = None,
    execution_lane: str = "normal",
) -> UUID:
    """A long-running executor joins the pool as ``starting``.

    Its pool can take a minute or more to start, so it offers no capacity
    (and claims nothing) until ``mark_executor_ready`` reports its measured
    budget. A remote physical launcher may supply its immutable incarnation
    UUID; this always creates a new row and never adopts or overwrites one.
    ``version`` is the executor's reported build; missing reports stay unknown.
    """
    worker = ExecutionWorker(
        **({"id": incarnation_id} if incarnation_id is not None else {}),
        form="static",
        state="starting",
        resource_class="standard",
        hostname=hostname,
        supported_handlers=list(dict.fromkeys(
            supported_handlers if supported_handlers is not None else REMOTE_WORKER_HANDLER_NAMES
        )),
        version=version,
        execution_lane=execution_lane,
        heartbeat_at=func.now(),
    )
    async with get_db_context() as db:
        db.add(worker)
        await db.flush()
        worker_id = worker.id
    return worker_id


async def mark_executor_ready(
    incarnation_id: UUID, *, memory_budget_bytes: int, allow_adopted: bool = False,
) -> bool:
    """Open claims with the measured budget, also after fenced owner adoption."""
    now = _now()
    eligible_states = ("starting", "ready", "draining") if allow_adopted else ("starting",)
    async with get_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return False
        ready = await db.scalar(
            update(ExecutionWorker)
            .where(ExecutionWorker.id == incarnation_id, ExecutionWorker.state.in_(eligible_states))
            .values(
                state=case((ExecutionWorker.state == "starting", "ready"), else_=ExecutionWorker.state),
                memory_budget_bytes=memory_budget_bytes,
                ready_at=func.coalesce(ExecutionWorker.ready_at, now),
                last_claim_at=func.coalesce(ExecutionWorker.last_claim_at, now),
            )
            .returning(ExecutionWorker.id)
        )
    return ready is not None


async def report_worker_handlers(
    incarnation_id: UUID, handlers: list[str], *, compute: list[str] | None = None,
) -> bool:
    """Persist negotiated physical capabilities under the current owner fence."""
    async with get_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return False
        return await db.scalar(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == incarnation_id,
                ExecutionWorker.state.in_(("starting", "ready", "draining")),
            )
            .values(supported_handlers=list(dict.fromkeys(handlers)),
                    supported_compute=list(dict.fromkeys(compute or [])))
            .returning(ExecutionWorker.id)
        ) is not None


@lru_cache(maxsize=32)
def _claim_statement(pairs: tuple[tuple[str, int], ...], environment_scope: bool):
    """Build the claim shape once per supported handler set.

    Worker identity, budgets and time are fresh bind values. Placement remains
    part of the transaction and reads the current installation rules in SQL.
    """
    incarnation_id = bindparam("claim_worker", type_=Uuid())
    fits_bytes = bindparam("claim_fits_bytes", type_=BigInteger())
    budget_bytes = bindparam("claim_budget_bytes", type_=BigInteger())
    worker_lane = (
        select(ExecutionWorker.execution_lane)
        .where(ExecutionWorker.id == incarnation_id)
        .scalar_subquery()
    )

    def unassigned(dispatch):
        return (
            dispatch.assigned_worker_id.is_(None),
            dispatch.execution_lane == worker_lane,
            tuple_(dispatch.handler, dispatch.handler_version).in_(pairs),
            allows_execution_claim(
                incarnation_id, dispatch.handler, dispatch.memory_request_bytes,
                environment_scope=environment_scope,
                execution_lane=dispatch.execution_lane, dispatch_id=dispatch.id,
            ),
        )

    reserved_for = (
        select(ExecutionWorker.reserved_for_dispatch_id)
        .where(ExecutionWorker.id == incarnation_id)
        .scalar_subquery()
    )
    worker_supports_handler = exists().where(
        ExecutionWorker.id == incarnation_id,
        ExecutionWorker.supported_handlers.op("?")(WorkDispatch.handler),
    )
    candidate = (
        select(WorkDispatch.id, WorkDispatch.created_at)
        .where(
            *unassigned(WorkDispatch),
            worker_supports_handler,
            (WorkDispatch.memory_request_bytes <= fits_bytes)
            | (
                (WorkDispatch.id == reserved_for)
                & (WorkDispatch.handler == "workflow.execute")
            ),
        )
        .order_by(
            (WorkDispatch.id == reserved_for).is_(True).desc(),
            WorkDispatch.created_at.asc(),
        )
        .limit(1)
        .with_for_update(of=WorkDispatch, skip_locked=True)
        .cte("claim_candidate")
        .prefix_with("MATERIALIZED")
    )
    ready = exists().where(
        ExecutionWorker.id == incarnation_id,
        ExecutionWorker.state == "ready",
        ExecutionWorker.supported_handlers.op("?")(WorkDispatch.handler),
    )
    older = aliased(WorkDispatch)
    blocked = (
        select(1)
        .where(
            *unassigned(older),
            older.created_at < candidate.c.created_at,
            older.created_at < bindparam("starved_before", type_=DateTime(timezone=True)),
            older.memory_request_bytes > fits_bytes,
            older.memory_request_bytes <= budget_bytes,
        )
        .correlate(candidate)
        .exists()
    )
    # Pick and assign from the same queue snapshot. The dependent insert uses
    # the returned row, so a blocked or unavailable candidate has no claim.
    assigned = (
        update(WorkDispatch)
        .where(WorkDispatch.id == candidate.c.id, ready, ~blocked)
        .values(assigned_worker_id=incarnation_id)
        .returning(
            WorkDispatch.id.label("dispatch_id"),
            WorkDispatch.handler.label("handler"),
            WorkDispatch.message.label("message"),
            WorkDispatch.family.label("dispatch_family"),
            WorkDispatch.subject_id.label("subject"),
            WorkDispatch.memory_request_bytes.label("memory_request_bytes"),
            WorkDispatch.created_at.label("queued_at"),
        )
        .cte("assigned_dispatch")
    )
    recorded = (
        insert(ExecutionWorkerClaim)
        .from_select(
            ["id", "worker_id", "family", "subject_id"],
            select(
                bindparam("claim_id", type_=Uuid()), incarnation_id,
                assigned.c.dispatch_family, assigned.c.subject,
            ),
        )
        .cte("recorded_claim")
    )
    return select(assigned).add_cte(recorded)


async def claim_next(
    incarnation_id: UUID,
    handlers: tuple[tuple[str, int], ...] = SUPPORTED_HANDLERS,
    *,
    fits_bytes: int,
    budget_bytes: int,
    reserve_claim: Callable[[PoolClaim], None] | None = None,
    release_reservation: Callable[[PoolClaim], None] | None = None,
) -> PoolClaim | None:
    """Assign the oldest unassigned dispatch this worker can take now.

    ``handlers`` narrows the claim to the (handler, version) pairs with free
    capacity on this worker; it is always a subset of what the build supports.
    Only work whose memory request fits ``fits_bytes`` (the free budget) is
    taken, except that a worker launched for one dispatch takes it first
    whatever it measured: it exists for that work, and the real-memory gate
    and the dangerous-memory stop still apply. When older work
    that fits ``budget_bytes`` (but not the free budget) has waited past
    HEAD_OF_LINE_WAIT, nothing newer is taken until it fits. When supplied,
    ``reserve_claim`` runs after the assignment is fenced but before the
    transaction commits; ``release_reservation`` undoes that local hold if
    the transaction fails.
    """
    pairs = tuple(pair for pair in handlers if pair in SUPPORTED_HANDLERS)
    claim_id = uuid4()
    claim: PoolClaim | None = None
    reserved = False
    try:
        async with get_db_context() as db:
            if not await fence_remote_owner(db, for_update=True):
                return None
            row = (
                await db.execute(
                    _claim_statement(pairs, has_legacy_capacity_configuration()),
                    {
                        "claim_id": claim_id,
                        "claim_worker": incarnation_id,
                        "claim_fits_bytes": fits_bytes,
                        "claim_budget_bytes": budget_bytes,
                        "starved_before": _now() - HEAD_OF_LINE_WAIT,
                    },
                )
            ).one_or_none()
            if row is None:
                return None
            claimed = None
            if row.handler == "workflow.execute":
                from src.services.execution.workflow_dispatch import claim_workflow_dispatch

                # One transaction for assignment and the run's own claim. A run
                # that moved on (cancelled) leaves claimed None: the consumer then
                # finds nothing to claim and discards it, waking a sync caller.
                claimed = await claim_workflow_dispatch(
                    db, dispatch_id=row.dispatch_id, execution_id=row.subject
                )
            await db.execute(
                update(ExecutionWorker)
                .where(ExecutionWorker.id == incarnation_id)
                .values(last_claim_at=_now(), reserved_for_dispatch_id=None)
            )
            claim = PoolClaim(
                dispatch_id=row.dispatch_id,
                handler=row.handler,
                message={
                    **row.message,
                    **({"claim_id": str(claim_id)} if row.dispatch_family == "agent_summary" else {}),
                },
                subject_id=row.subject,
                memory_request_bytes=row.memory_request_bytes,
                queued_at=row.queued_at,
                claimed=dict(claimed) if claimed is not None else None,
            )
            if reserve_claim is not None:
                reserve_claim(claim)
                reserved = True
            # Keep commit inside the reservation's cleanup guard so a failed
            # transaction cannot retain a local admission hold.
            await db.commit()
    except BaseException:
        if reserved and claim is not None and release_reservation is not None:
            release_reservation(claim)
        raise
    return claim


async def heartbeat_worker(
    incarnation_id: UUID,
    *,
    active_runs: int,
    runs_handled: int,
    package_generation: int,
    memory_pressured: bool,
    memory_budget_bytes: int | None,
    memory_reserved_bytes: int,
    active_handler_counts: dict[str, int] | None = None,
) -> str | None:
    """Renew liveness; return the state the controller sees (None if gone).

    A static executor heartbeats while ``starting`` too: its pool start can
    outlast the window after which a silent executor is lost. On the
    executor's own heartbeat connection, so a heartbeat never waits behind
    the runs' queries. Missing handler occupancy is stored as unknown, never
    inferred to mean that constrained handler slots are idle."""
    async with get_liveness_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return None
        return await db.scalar(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == incarnation_id,
                ExecutionWorker.state.in_(("starting", "ready", "draining")),
            )
            .values(
                # The database's clock: liveness is judged against it.
                heartbeat_at=func.now(),
                active_runs=active_runs,
                active_handler_counts=active_handler_counts,
                runs_handled=runs_handled,
                package_generation=package_generation,
                memory_pressured=memory_pressured,
                memory_budget_bytes=memory_budget_bytes,
                memory_reserved_bytes=memory_reserved_bytes,
            )
            .returning(ExecutionWorker.state)
        )


async def begin_drain(incarnation_id: UUID, reason: str) -> bool:
    """``ready → draining``; after this the worker can never claim again."""
    async with get_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return False
        drained = await db.scalar(
            update(ExecutionWorker)
            .where(ExecutionWorker.id == incarnation_id, ExecutionWorker.state == "ready")
            .values(state="draining", end_reason=reason)
            .returning(ExecutionWorker.id)
        )
    return drained is not None


async def begin_idle_drain(incarnation_id: UUID) -> bool:
    """Drain an idle job worker unless it is needed for the warm minimum.

    Serialized with launches by the capacity lock, so idle workers never
    collectively drop below Warm workers, read from Settings -> Kubernetes
    under the lock (lowering it lets running idle workers drain).
    """
    from src.config import get_settings
    from src.services.kubernetes_control import kubernetes_capacity_available

    # Resolve cluster access outside the capacity reservation lock.
    kubernetes_available = await kubernetes_capacity_available(get_settings())
    async with get_db_context() as db:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
            {"key": CAPACITY_LOCK},
        )
        # Keep the capacity lock before the worker lock: the controller uses
        # this order while changing worker state, so reversing it can deadlock.
        if not await fence_remote_owner(db, for_update=True):
            return False
        policy = await load_kubernetes_policy(db)
        # A sized Job always drains once idle: only standard Jobs make up the
        # warm minimum.
        worker = await db.execute(
            select(
                ExecutionWorker.resource_class, ExecutionWorker.execution_lane,
                ExecutionWorker.form, ExecutionWorker.capacity_scope,
            ).where(
                ExecutionWorker.id == incarnation_id
            )
        )
        worker_row = worker.one_or_none()
        if worker_row is None:
            return False
        sized = worker_row.resource_class == "sized"
        keep_ready = (
            policy.reserved_fast_path_workers
            if worker_row.execution_lane == "fast_path"
            else provider_warm_workers(policy, worker_row.form, kubernetes_available=kubernetes_available)
        )
        if not sized and keep_ready:
            ready_jobs = await db.scalar(
                select(func.count(ExecutionWorker.id)).where(
                    ExecutionWorker.form == worker_row.form,
                    ExecutionWorker.capacity_scope.is_not_distinct_from(worker_row.capacity_scope),
                    ExecutionWorker.isolated_platform_job_id.is_(None),
                    ExecutionWorker.resource_class == "standard",
                    ExecutionWorker.state == "ready",
                    ExecutionWorker.execution_lane == worker_row.execution_lane,
                )
            ) or 0
            if ready_jobs <= keep_ready:
                return False
        drained = await db.scalar(
            update(ExecutionWorker)
            .where(ExecutionWorker.id == incarnation_id, ExecutionWorker.state == "ready")
            .values(state="draining", end_reason="idle")
            .returning(ExecutionWorker.id)
        )
    return drained is not None


async def retire_worker(incarnation_id: UUID, *, runs_handled: int) -> None:
    async with get_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return
        await db.execute(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == incarnation_id,
                ExecutionWorker.state.in_(("ready", "draining")),
            )
            .values(
                state="retired",
                active_runs=0,
                memory_reserved_bytes=0,
                runs_handled=runs_handled,
                ended_at=_now(),
            )
        )


__all__ = [
    "PoolClaim",
    "REMOTE_WORKER_HANDLERS",
    "REMOTE_WORKER_HANDLER_NAMES",
    "SUPPORTED_HANDLERS",
    "admit_worker",
    "register_static_worker",
    "mark_executor_ready",
    "begin_drain",
    "begin_idle_drain",
    "claim_next",
    "heartbeat_worker",
    "retire_worker",
]
