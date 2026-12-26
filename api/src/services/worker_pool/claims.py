"""The reusable worker's side of the pool protocol (all fenced in PostgreSQL)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import bindparam, exists, func, insert, select, text, tuple_, update
from sqlalchemy.sql.sqltypes import TupleType

from src.core.database import get_db_context, get_liveness_db_context
from src.models.orm.execution_workers import MANAGED_WORKER_FORMS, ExecutionWorker, ExecutionWorkerClaim
from src.models.orm.work_dispatches import WorkDispatch
from src.services.execution.agent_run_dispatch import FAMILY as AGENT_RUN_FAMILY, addressed_turn_is_ready
from src.services.execution.workflow_dispatch import HANDLER as WORKFLOW_HANDLER, claim_workflow_dispatch
from src.services.kubernetes_execution import load_kubernetes_policy
from src.services.maintenance import draining, synchronous
from src.worker.remote.fencing import current_remote_lease_ref, fence_remote_owner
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

# --- The claim's statements ---
# Built once, from Core columns, with parameters: every run passes through
# them, and building them costs the API far more CPU than running them.
_dispatches = WorkDispatch.__table__.c
_workers = ExecutionWorker.__table__.c
_WORKER_ID = bindparam("claiming_worker", type_=_workers.id.type)
_FITS_BYTES = bindparam("fits_bytes", type_=_dispatches.memory_request_bytes.type)
_IS_CLAIMING_WORKER = _workers.id == _WORKER_ID


def _claimable_work(*, sync_only: bool) -> tuple[Any, ...]:
    """Unassigned work of the worker's lane and offered handlers; only sync
    runs while the instance drains."""
    return (
        _dispatches.assigned_worker_id.is_(None),
        (_dispatches.family != AGENT_RUN_FAMILY) | addressed_turn_is_ready(_dispatches.subject_id),
        _dispatches.execution_lane
        == select(_workers.execution_lane).where(_IS_CLAIMING_WORKER).scalar_subquery(),
        tuple_(_dispatches.handler, _dispatches.handler_version).in_(
            bindparam(
                "offered_handlers",
                type_=TupleType(_dispatches.handler.type, _dispatches.handler_version.type),
                expanding=True,
            )
        ),
        *((synchronous(),) if sync_only else ()),
    )


def _candidate_statement(*, sync_only: bool):  # type: ignore[no-untyped-def]
    reserved = _dispatches.id == (
        select(_workers.reserved_for_dispatch_id).where(_IS_CLAIMING_WORKER).scalar_subquery()
    )
    return (
        select(
            _dispatches.id,
            _dispatches.handler,
            _dispatches.message,
            _dispatches.family,
            _dispatches.subject_id,
            _dispatches.memory_request_bytes,
            _dispatches.created_at,
        )
        .where(
            *_claimable_work(sync_only=sync_only),
            exists().where(
                _IS_CLAIMING_WORKER, _workers.supported_handlers.op("?")(_dispatches.handler)
            ),
            (_dispatches.memory_request_bytes <= _FITS_BYTES)
            | (reserved & (_dispatches.handler == WORKFLOW_HANDLER)),
        )
        .order_by(reserved.is_(True).desc(), _dispatches.created_at.asc())
        .limit(1)
        .with_for_update(skip_locked=True)
    )


def _blocked_statement(*, sync_only: bool):  # type: ignore[no-untyped-def]
    created_at = _dispatches.created_at
    return select(
        exists().where(
            *_claimable_work(sync_only=sync_only),
            created_at < bindparam("candidate_created_at", type_=created_at.type),
            created_at < bindparam("waiting_since", type_=created_at.type),
            _dispatches.memory_request_bytes > _FITS_BYTES,
            _dispatches.memory_request_bytes
            <= bindparam("budget_bytes", type_=_dispatches.memory_request_bytes.type),
        )
    )


# By whether the instance is draining.
_CANDIDATE = {sync_only: _candidate_statement(sync_only=sync_only) for sync_only in (False, True)}
_BLOCKED = {sync_only: _blocked_statement(sync_only=sync_only) for sync_only in (False, True)}
_ASSIGN = (
    update(WorkDispatch.__table__)
    .where(_dispatches.id == bindparam("claimed_dispatch", type_=_dispatches.id.type))
    .values(assigned_worker_id=_WORKER_ID)
)
_RECORD_CLAIM = insert(ExecutionWorkerClaim.__table__)
# The worker must still be able to take work when its claim commits.
_COUNT_CLAIM = (
    update(ExecutionWorker.__table__)
    .where(_IS_CLAIMING_WORKER, _workers.state == "ready")
    .values(
        last_claim_at=bindparam("claimed_at", type_=_workers.last_claim_at.type),
        reserved_for_dispatch_id=None,
    )
    .returning(_workers.id)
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
) -> UUID | None:
    """Bind the first physical process to a prepared external incarnation."""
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
            )
            .values(
                state="ready", remote_launcher_id=launcher_id, version=version, hostname=hostname,
                ready_at=_now(), heartbeat_at=func.now(), last_claim_at=_now(),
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
    (and claims nothing) until ``mark_static_ready`` reports its measured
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


async def mark_static_ready(incarnation_id: UUID, *, memory_budget_bytes: int) -> bool:
    """``starting → ready`` with the budget measured once the pool is up."""
    now = _now()
    async with get_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return False
        ready = await db.scalar(
            update(ExecutionWorker)
            .where(ExecutionWorker.id == incarnation_id, ExecutionWorker.state == "starting")
            .values(
                state="ready",
                memory_budget_bytes=memory_budget_bytes,
                ready_at=now,
                last_claim_at=now,
            )
            .returning(ExecutionWorker.id)
        )
    return ready is not None


async def report_worker_handlers(incarnation_id: UUID, handlers: list[str]) -> str | None:
    """Report capabilities and read the admission state under the same owner fence."""
    async with get_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return None
        return await db.scalar(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == incarnation_id,
                ExecutionWorker.state.in_(("starting", "ready", "draining")),
            )
            .values(supported_handlers=list(dict.fromkeys(handlers)))
            .returning(ExecutionWorker.state)
        )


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
    claim: PoolClaim | None = None
    reserved = False
    try:
        async with get_db_context() as db:
            sync_only = await draining(db)
            if not await fence_remote_owner(db, for_update=True, claiming=True):
                return None
            worker = {"claiming_worker": incarnation_id}
            offered = {
                **worker,
                "offered_handlers": [pair for pair in handlers if pair in SUPPORTED_HANDLERS],
                "fits_bytes": fits_bytes,
            }
            # Its row lock is held until this transaction ends, so what it
            # read here is what is claimed.
            picked = (await db.execute(_CANDIDATE[sync_only], offered)).one_or_none()
            if picked is None:
                return None
            blocked = await db.scalar(
                _BLOCKED[sync_only],
                {
                    **offered,
                    "budget_bytes": budget_bytes,
                    "candidate_created_at": picked.created_at,
                    "waiting_since": _now() - HEAD_OF_LINE_WAIT,
                },
            )
            if blocked:
                return None
            claimed = None
            if picked.handler == WORKFLOW_HANDLER:
                # One transaction for assignment and the run's own claim, which
                # deletes the dispatch: it is never seen assigned. A run
                # that moved on (cancelled) leaves claimed None: the consumer then
                # finds nothing to claim and discards it, waking a sync caller.
                claimed = await claim_workflow_dispatch(
                    db, dispatch_id=picked.id, execution_id=picked.subject_id
                )
            else:
                await db.execute(_ASSIGN, {**worker, "claimed_dispatch": picked.id})
            claim_id = uuid4()
            await db.execute(
                _RECORD_CLAIM,
                {
                    "id": claim_id,
                    "worker_id": incarnation_id,
                    "family": picked.family,
                    "subject_id": picked.subject_id,
                },
            )
            if await db.scalar(_COUNT_CLAIM, {**worker, "claimed_at": _now()}) is None:
                # It stopped being ready meanwhile: leave the work for others.
                await db.rollback()
                return None
            claim = PoolClaim(
                dispatch_id=picked.id,
                handler=picked.handler,
                message={
                    **picked.message,
                    **({"claim_id": str(claim_id)} if picked.family == "agent_summary" else {}),
                },
                subject_id=picked.subject_id,
                memory_request_bytes=picked.memory_request_bytes,
                queued_at=picked.created_at,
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
    package_generation: int | None,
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
                # A replacement owner can renew liveness before it has read
                # the physical worker's package checkpoint.
                package_generation=func.coalesce(package_generation, ExecutionWorker.package_generation),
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


async def acknowledge_drain(incarnation_id: UUID) -> None:
    """Record a remote-owned static worker's settled admission drain."""
    owner = current_remote_lease_ref()
    if owner is None or owner.lease.worker_id != incarnation_id:
        return
    async with get_liveness_db_context() as db:
        if not await fence_remote_owner(db, for_update=True):
            return
        await db.execute(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == incarnation_id,
                ExecutionWorker.form == "static",
                ExecutionWorker.state == "draining",
                ExecutionWorker.drain_acknowledged_at.is_(None),
            )
            .values(drain_acknowledged_at=func.now())
        )


async def begin_idle_drain(incarnation_id: UUID) -> bool:
    """Drain an idle job worker unless it is needed for the warm minimum.

    Serialized with launches by the capacity lock, so idle workers never
    collectively drop below Warm workers, read from Settings -> Kubernetes
    under the lock (lowering it lets running idle workers drain).
    """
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
            select(ExecutionWorker.resource_class, ExecutionWorker.execution_lane).where(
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
            else policy.warm_workers
        )
        ready_jobs = await db.scalar(
            select(func.count(ExecutionWorker.id)).where(
                ExecutionWorker.form.in_(MANAGED_WORKER_FORMS),
                ExecutionWorker.resource_class == "standard",
                ExecutionWorker.state == "ready",
                ExecutionWorker.execution_lane == worker_row.execution_lane,
            )
        ) or 0
        if not sized and ready_jobs <= keep_ready:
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
    "mark_static_ready",
    "acknowledge_drain",
    "begin_drain",
    "begin_idle_drain",
    "claim_next",
    "heartbeat_worker",
    "retire_worker",
]
