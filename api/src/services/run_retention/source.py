"""The one history source for workflow runs.

Every finished workflow run is counted exactly once: in ``executions`` while it
is kept, and in ``workflow_run_daily`` after the retention job deletes it.
Readers aggregate this source instead of ``executions`` so their totals are the
same before and after a deletion.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    DateTime,
    Integer,
    Subquery,
    and_,
    case,
    cast,
    false,
    func,
    literal,
    or_,
    select,
    true,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.enums import ExecutionStatus
from src.models.orm import AIUsage, Execution, WorkflowRunDaily


def _filters(
    model: type[Execution] | type[WorkflowRunDaily],
    organization_id: UUID | None,
    workflow_id: UUID | None,
    workflow_name_like: str | None,
    status: ExecutionStatus | None,
) -> list:
    conditions = []
    if organization_id is not None:
        conditions.append(model.organization_id == organization_id)
    if workflow_id is not None:
        conditions.append(model.workflow_id == workflow_id)
    if workflow_name_like:
        conditions.append(model.workflow_name.ilike(f"%{workflow_name_like}%"))
    if status is not None:
        conditions.append(model.status == status)
    return conditions


def workflow_run_source(
    *,
    start: datetime,
    end: datetime,
    organization_id: UUID | None = None,
    workflow_id: UUID | None = None,
    workflow_name_like: str | None = None,
    status: ExecutionStatus | None = None,
) -> Subquery:
    """Kept runs started in ``[start, end]`` plus rolled-up days starting in ``[start, end)``.

    A kept run is placed by ``coalesce(started_at, completed_at)``, the instant
    the rollup takes its day from, so a run that finished without starting is
    counted the same before and after deletion. Kept runs give one row each
    with ``run_count = 1``, whatever their status, and their AI usage
    pre-aggregated by execution. ``kept`` is true for kept runs and false for
    rolled-up rows. A rolled-up
    ``workflow_run_daily`` row is included when its day's UTC midnight falls in
    ``[start, end)``, so a window ending at midnight leaves the next day out;
    its ``last_started_at`` is that midnight. ``start`` and ``end`` must be
    timezone-aware.
    """
    filters = (organization_id, workflow_id, workflow_name_like, status)
    # Spelled out rather than coalesce() so Postgres can combine the
    # started_at and completed_at indexes.
    kept_conditions = (
        or_(
            and_(Execution.started_at >= start, Execution.started_at <= end),
            and_(Execution.started_at.is_(None), Execution.completed_at >= start, Execution.completed_at <= end),
        ),
        *_filters(Execution, *filters),
    )

    ai_per_run = (
        select(
            AIUsage.execution_id,
            func.coalesce(func.sum(AIUsage.cost), Decimal("0")).label("ai_cost"),
            func.count(AIUsage.id).label("ai_calls"),
        )
        .where(AIUsage.execution_id.in_(select(Execution.id).where(*kept_conditions)))
        .group_by(AIUsage.execution_id)
        .subquery("ai_per_run")
    )
    kept = (
        select(
            Execution.workflow_id.label("workflow_id"),
            Execution.workflow_name.label("workflow_name"),
            Execution.organization_id.label("organization_id"),
            Execution.status.label("status"),
            literal(1, Integer).label("run_count"),
            Execution.duration_ms.label("total_duration_ms"),
            Execution.cpu_total_seconds.label("total_cpu_seconds"),
            Execution.peak_cpu_cores.label("max_peak_cpu_cores"),
            Execution.peak_process_rss_bytes.label("max_peak_process_rss_bytes"),
            Execution.peak_memory_bytes.label("max_peak_memory_bytes"),
            func.coalesce(Execution.started_at, Execution.completed_at).label("last_started_at"),
            func.coalesce(ai_per_run.c.ai_cost, Decimal("0")).label("ai_cost"),
            func.coalesce(ai_per_run.c.ai_calls, 0).label("ai_calls"),
            Execution.cpu_total_seconds.label("min_cpu_seconds"),
            Execution.cpu_total_seconds.label("max_cpu_seconds"),
            Execution.duration_ms.label("min_duration_ms"),
            Execution.duration_ms.label("max_duration_ms"),
            Execution.peak_memory_bytes.label("min_peak_memory_bytes"),
            case((Execution.cpu_total_seconds.is_not(None), 1), else_=0).label("measured_cpu"),
            case((Execution.peak_memory_bytes.is_not(None), 1), else_=0).label("measured_memory"),
            case((Execution.duration_ms.is_not(None), 1), else_=0).label("measured_duration"),
            true().label("kept"),
        )
        .select_from(Execution)
        .outerjoin(ai_per_run, ai_per_run.c.execution_id == Execution.id)
        .where(*kept_conditions)
    )

    day_start = func.timezone("UTC", cast(WorkflowRunDaily.day, DateTime()), type_=DateTime(timezone=True))
    rolled_up = select(
        WorkflowRunDaily.workflow_id,
        WorkflowRunDaily.workflow_name,
        WorkflowRunDaily.organization_id,
        WorkflowRunDaily.status,
        WorkflowRunDaily.run_count,
        WorkflowRunDaily.total_duration_ms,
        WorkflowRunDaily.total_cpu_seconds,
        WorkflowRunDaily.max_peak_cpu_cores,
        WorkflowRunDaily.max_peak_process_rss_bytes,
        WorkflowRunDaily.max_peak_memory_bytes,
        day_start.label("last_started_at"),
        WorkflowRunDaily.total_ai_cost,
        WorkflowRunDaily.total_ai_calls,
        WorkflowRunDaily.min_cpu_seconds,
        WorkflowRunDaily.max_cpu_seconds,
        WorkflowRunDaily.min_duration_ms,
        WorkflowRunDaily.max_duration_ms,
        WorkflowRunDaily.min_peak_memory_bytes,
        WorkflowRunDaily.measured_cpu,
        WorkflowRunDaily.measured_memory,
        WorkflowRunDaily.measured_duration,
        false().label("kept"),
    ).where(day_start >= start, day_start < end, *_filters(WorkflowRunDaily, *filters))

    return union_all(kept, rolled_up).subquery("workflow_runs")


async def all_time_run_totals(db: AsyncSession) -> dict[str, int]:
    """All-time run counts: every kept execution plus every rolled-up run.

    ``failed`` counts the ``Failed`` status only, as the dashboard always has.
    """
    kept = (
        await db.execute(
            select(
                func.count(),
                func.count().filter(Execution.status == ExecutionStatus.SUCCESS),
                func.count().filter(Execution.status == ExecutionStatus.FAILED),
            ).select_from(Execution)
        )
    ).one()
    rolled_up = (
        await db.execute(
            select(
                func.coalesce(func.sum(WorkflowRunDaily.run_count), 0),
                func.coalesce(
                    func.sum(case((WorkflowRunDaily.status == ExecutionStatus.SUCCESS, WorkflowRunDaily.run_count))), 0
                ),
                func.coalesce(
                    func.sum(case((WorkflowRunDaily.status == ExecutionStatus.FAILED, WorkflowRunDaily.run_count))), 0
                ),
            )
        )
    ).one()
    return {
        key: int(kept_value) + int(rolled_value)
        for key, kept_value, rolled_value in zip(("total", "success", "failed"), kept, rolled_up, strict=True)
    }
