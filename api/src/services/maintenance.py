"""Durable instance admission policy. A transition fences short claim and intake transactions."""
from contextvars import ContextVar
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import InstanceDrainStatus
from src.models.orm.config import SystemConfig
from src.models.enums import ExecutionStatus
from src.models.orm.agent_runs import AgentRun, LIVE_AGENT_RUN_STATUSES
from src.models.orm.executions import Execution
from src.models.orm.platform_jobs import PlatformJob
from src.models.orm.scheduler_diagnostics import SchedulerReplica
from src.models.orm.services import ServiceAttempt, _SERVICE_LIVE_STATES
from src.models.orm.work_dispatches import WorkDispatch

_STATE_ID = UUID("12ae6f0e-3375-49b3-afde-5b501c4c065f")
_LOCK = func.hashtextextended("bifrost:instance-maintenance", 0)
# Built once: every claim and synchronous call reads the state.
_LOCK_STATE = {
    exclusive: select((func.pg_advisory_xact_lock if exclusive else func.pg_advisory_xact_lock_shared)(_LOCK))
    for exclusive in (False, True)
}
_READ_STATE = select(SystemConfig.__table__.c.value_json).where(SystemConfig.__table__.c.id == _STATE_ID)

# HTTP request tokens span the final response send, including SDK result delivery.
request_token: ContextVar[object | None] = ContextVar("maintenance_request", default=None)
active_responses: set[object] = set()
active_agent: ContextVar[UUID | None] = ContextVar("maintenance_parent_agent", default=None)


async def state(db: AsyncSession, *, exclusive: bool = False) -> dict:
    await db.execute(_LOCK_STATE[exclusive])
    # A separate READ COMMITTED statement sees a transition we waited behind.
    return await db.scalar(_READ_STATE) or {}


async def draining(db: AsyncSession) -> bool:
    return bool((await state(db)).get("generation"))


async def _live_parent(db: AsyncSession, root_id: UUID | None) -> bool:
    agent = active_agent.get()
    if agent is not None:
        return await db.scalar(select(AgentRun.id).where(
            AgentRun.id == agent, AgentRun.status.in_(LIVE_AGENT_RUN_STATUSES),
        ).with_for_update(read=True)) is not None
    if root_id is None:
        return False
    return await db.scalar(select(Execution.id).where(
        Execution.id == root_id, Execution.status == ExecutionStatus.RUNNING,
    ).with_for_update(read=True)) is not None


async def admit_sync(db: AsyncSession, *, root_id: UUID | None = None) -> None:
    token = request_token.get()
    # An admitted MCP call or a live parent may still need synchronous
    # children to finish. Only server-bound identities reach this boundary.
    if token in active_responses:
        return
    if await draining(db) and not await _live_parent(db, root_id):
        from fastapi import HTTPException

        raise HTTPException(503, "Instance is draining", headers={"Retry-After": "30"})
    if token is not None:
        active_responses.add(token)


def synchronous():
    return WorkDispatch.message["sync"].astext == "true"


async def transition(db: AsyncSession, *, resume: UUID | None = None) -> InstanceDrainStatus:
    from fastapi import HTTPException
    from src.services.audit import emit_audit

    current = await state(db, exclusive=True)
    previous = current.get("generation")
    if resume is not None and str(resume) != previous:
        raise HTTPException(409, "Drain generation is no longer active")
    if resume is None and previous:
        return await status(db)

    generation = resume or uuid4()
    row = await db.get(SystemConfig, _STATE_ID)
    if row is None:
        row = SystemConfig(id=_STATE_ID, category="maintenance", key="instance")
        db.add(row)
    if resume is None:
        row.value_json = {**current, "generation": str(generation)}
        # Supervisors already honor requested stops without changing desired state.
        await db.execute(
            update(ServiceAttempt)
            .where(ServiceAttempt.state.in_(_SERVICE_LIVE_STATES), ServiceAttempt.stop_requested_at.is_(None))
            .values(stop_requested_at=func.clock_timestamp())
        )
    else:
        row.value_json = {"resumed_at": datetime.now(timezone.utc).isoformat()}
    await db.flush()
    await emit_audit(
        db, "maintenance.resume" if resume else "maintenance.drain",
        resource_type="maintenance", resource_id=generation,
    )
    return await status(db)


async def status(db: AsyncSession) -> InstanceDrainStatus:
    from src.services.scheduler_diagnostics import REPLICA_ONLINE_WINDOW

    generation = (await state(db)).get("generation")
    replicas = (
        select(SchedulerReplica.drain_ack)
        .where(
            SchedulerReplica.runs_platform_jobs.is_(False),
            SchedulerReplica.last_heartbeat_at >= func.now() - REPLICA_ONLINE_WINDOW,
        ).subquery()
    )
    # Worker claim history survives completion. Count the live domain rows
    # and assignments awaiting their agent/summary consumer instead.
    workflows, agents, summaries, assigned, pending, jobs, services, online, awaiting = (await db.execute(select(
        select(func.count()).select_from(Execution).where(
            Execution.status.in_((ExecutionStatus.RUNNING, ExecutionStatus.CANCELLING)),
        ).scalar_subquery(),
        select(func.count()).select_from(AgentRun).where(
            AgentRun.status.in_(LIVE_AGENT_RUN_STATUSES),
        ).scalar_subquery(),
        select(func.count()).select_from(AgentRun).where(
            AgentRun.summary_status == "generating",
        ).scalar_subquery(),
        select(func.count()).select_from(WorkDispatch).where(
            WorkDispatch.assigned_worker_id.is_not(None),
        ).scalar_subquery(),
        select(func.count()).select_from(WorkDispatch).where(
            WorkDispatch.assigned_worker_id.is_(None), synchronous(),
        ).scalar_subquery(),
        select(func.count()).select_from(PlatformJob).where(
            PlatformJob.status.in_(("running", "cancel_requested")),
        ).scalar_subquery(),
        select(func.count()).select_from(ServiceAttempt).where(
            ServiceAttempt.state.in_(_SERVICE_LIVE_STATES),
        ).scalar_subquery(),
        select(func.count()).select_from(replicas).scalar_subquery(),
        select(func.count()).select_from(replicas).where(
            replicas.c.drain_ack.is_distinct_from(UUID(generation) if generation else None),
        ).scalar_subquery(),
    ))).one()
    claims = workflows + agents + summaries + assigned
    return InstanceDrainStatus(
        generation=generation, draining=bool(generation),
        ready_to_stop=bool(generation and online and not (claims or pending or jobs or services or awaiting)),
        in_flight=claims, pending_sync=pending, platform_jobs=jobs, services=services,
        awaiting_replicas=awaiting if generation else 0,
    )
