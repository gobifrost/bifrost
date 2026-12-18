"""Operator inventory and planned drains of canonical execution workers."""

from uuid import UUID

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import (
    WorkerInstance,
    WorkerInstanceCursor,
    WorkerInstanceListQuery,
    WorkerInstancePage,
)
from src.models.orm.execution_workers import ExecutionWorker


class StaticWorkerDrainUnavailable(Exception):
    """The requested static worker cannot accept a planned drain."""


async def drain_static_worker(db: AsyncSession, worker_id: UUID) -> WorkerInstance | None:
    """Start or retrieve a planned drain for one static worker incarnation.

    Locking the canonical row serializes this transition with the remote
    owner's fenced claims and lease renewal.  A repeated request returns the
    original incarnation while it is draining or after it has retired; it
    never targets a replacement launcher.
    """
    worker = await db.scalar(
        select(ExecutionWorker)
        .where(ExecutionWorker.id == worker_id, ExecutionWorker.form == "static")
        .with_for_update()
    )
    if worker is None:
        return None
    if (
        worker.execution_lane != "normal"
        or worker.remote_launcher_id is None
        or worker.remote_owner_id is None
        or worker.remote_session_generation < 1
    ):
        raise StaticWorkerDrainUnavailable(
            "Static worker is not a normal-lane remote incarnation"
        )
    if worker.state == "ready":
        now = await db.scalar(select(func.clock_timestamp()))
        if (
            worker.remote_owner_lease_expires_at is None
            or now is None
            or worker.remote_owner_lease_expires_at <= now
        ):
            raise StaticWorkerDrainUnavailable("Static worker has no current remote owner")
        worker.state = "draining"
        worker.end_reason = "planned_upgrade"
    elif (
        worker.state not in ("draining", "retired")
        or worker.end_reason != "planned_upgrade"
    ):
        raise StaticWorkerDrainUnavailable(
            f"Static worker cannot retry a planned drain from state {worker.state!r}"
        )
    await db.flush()
    return WorkerInstance.model_validate(worker)


async def list_worker_instances(
    db: AsyncSession, query: WorkerInstanceListQuery
) -> WorkerInstancePage:
    worker = ExecutionWorker
    # Select only fields from the public projection, including for terminal workers.
    stmt = select(
        worker.id,
        worker.form,
        worker.state,
        worker.capacity_scope,
        worker.capacity_resource_uid,
        worker.version,
        worker.created_at,
        worker.drain_acknowledged_at,
        worker.ended_at,
        worker.end_reason,
    )
    if query.worker_id is not None:
        stmt = stmt.where(worker.id == query.worker_id)
    if query.form:
        stmt = stmt.where(worker.form == query.form)
    if query.before_created_at is not None and query.before_id is not None:
        stmt = stmt.where(
            tuple_(worker.created_at, worker.id)
            < tuple_(query.before_created_at, query.before_id)
        )
    rows = (
        await db.execute(
            stmt.order_by(worker.created_at.desc(), worker.id.desc()).limit(query.limit + 1)
        )
    ).all()
    items = [WorkerInstance.model_validate(row) for row in rows[:query.limit]]
    return WorkerInstancePage(
        items=items,
        next_cursor=WorkerInstanceCursor(
            before_created_at=items[-1].created_at, before_id=items[-1].id
        )
        if len(rows) > query.limit
        else None,
    )
