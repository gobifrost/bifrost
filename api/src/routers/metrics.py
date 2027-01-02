"""
Metrics Router

Dashboard metrics and statistics.
Provides overview of platform usage and system health.

Endpoint Structure:
- GET /api/metrics - Main dashboard metrics (uses pre-computed snapshot for instant loads)
- GET /api/metrics/executions/timeseries - Dashboard execution chart
- GET /api/metrics/workflows - Workflow breakdown (platform admin only)
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import ColumnElement, Subquery, select, func, case, desc

from src.models import (
    DashboardMetricsResponse,
    ExecutionStats,
    ExecutionTimeSeriesBucket,
    ExecutionTimeSeriesResponse,
    RecentFailure,
    ROISnapshot,
    WorkflowMetricsSummary,
    WorkflowMetricsResponse,
)
from src.core.auth import Context, CurrentActiveUser
from src.models import Execution as ExecutionModel
from src.models.orm import PlatformMetricsSnapshot as PlatformMetricsSnapshotORM
from src.models.enums import ExecutionStatus
from src.services.roi_settings_service import ROISettingsService
from src.services.run_retention.source import all_time_run_totals, workflow_run_source
from src.services.authorization.enforce import (
    load_caller,
    permitted_organizations,
    require_permission,
    authorize_operation,
)
from src.services.authorization.evaluator import GLOBAL
from src.services.authorization.execution_access import execution_read_access
from shared.execution_timeseries import get_execution_time_series
from shared.scope_resolver import ScopeNotAllowed

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/metrics", tags=["Metrics"])


# =============================================================================
# HTTP Endpoints
# =============================================================================


@router.get(
    "",
    response_model=DashboardMetricsResponse,
    summary="Get dashboard metrics",
    description="Get platform metrics for the dashboard. Uses pre-computed snapshot for instant loads.",
)
async def get_metrics(
    ctx: Context,
    user: CurrentActiveUser,
) -> DashboardMetricsResponse:
    """
    Get dashboard metrics.

    Uses the pre-computed platform_metrics_snapshot table for instant response.
    Falls back to direct queries if snapshot is not available.

    Authorization note: this is the universal landing dashboard and is
    deliberately available to any active user (CurrentActiveUser), unlike the
    admin-only workflow breakdown below. The exposed aggregates are
    intentionally non-sensitive platform-wide counts.

    Returns:
        Dashboard metrics including workflow/form counts, execution stats, etc.
    """
    caller = await load_caller(ctx.db, user)
    require_permission(caller, "metrics.read", ctx.org_id)
    failure_reach = permitted_organizations(caller, "metrics.read")
    try:
        # Try to use pre-computed snapshot first (instant)
        snapshot_query = select(PlatformMetricsSnapshotORM).where(
            PlatformMetricsSnapshotORM.id == 1
        )
        snapshot_result = await ctx.db.execute(snapshot_query)
        snapshot = snapshot_result.scalar_one_or_none()

        if snapshot:
            # Use snapshot data
            execution_stats = ExecutionStats(
                total_executions=snapshot.total_executions,
                success_count=snapshot.total_success,
                failed_count=snapshot.total_failed,
                running_count=snapshot.running_count,
                pending_count=snapshot.pending_count,
                success_rate=snapshot.success_rate_all_time,
                avg_duration_seconds=float(snapshot.avg_duration_ms_24h) / 1000.0,
            )

            # Still need to fetch recent failures (they change frequently).
            recent_failures = await _get_recent_failures(
                ctx, reach=failure_reach, caller=caller
            )

            roi_24h = None
            if permitted_organizations(caller, "metrics.read").covers(None):
                roi_service = ROISettingsService(ctx.db)
                roi_settings = await roi_service.get_settings()
                roi_24h = ROISnapshot(
                    total_time_saved=snapshot.time_saved_24h,
                    total_value=float(snapshot.value_24h),
                    time_saved_unit=roi_settings.time_saved_unit,
                    value_unit=roi_settings.value_unit,
                )

            response = DashboardMetricsResponse(
                workflow_count=snapshot.workflow_count,
                form_count=snapshot.form_count,
                data_provider_count=snapshot.data_provider_count,
                execution_stats=execution_stats,
                recent_failures=recent_failures,
                roi_24h=roi_24h,
            )

            logger.debug(
                f"Dashboard metrics from snapshot (refreshed {snapshot.refreshed_at})"
            )
            return response

        # Fallback: compute metrics directly (slower, for when snapshot doesn't exist)
        logger.warning("Snapshot not available, computing metrics directly")
        return await _compute_metrics_directly(ctx, failure_reach, caller)

    except Exception as e:
        logger.exception(f"Error getting metrics: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get metrics",
        )


@router.get(
    "/executions/timeseries",
    response_model=ExecutionTimeSeriesResponse,
    summary="Get dashboard execution time series",
    description=(
        "Get zero-filled hourly or daily execution outcomes for a dashboard "
        "chart window."
    ),
)
async def get_dashboard_execution_time_series(
    ctx: Context,
    window: Literal["24h", "7d", "30d"] = Query(
        default="7d",
        description="Dashboard chart window",
    ),
    timezone_name: str = Query(
        default="UTC",
        alias="timezone",
        min_length=1,
        max_length=64,
        description="IANA timezone used for hour and day boundaries",
    ),
    scope: str | None = Query(
        default=None,
        description=(
            "Filter scope: omit for reachable execution history, 'global' for global only, "
            "or an organization UUID."
        ),
    ),
) -> ExecutionTimeSeriesResponse:
    """Return the dashboard chart aggregate with execution-list visibility."""

    try:
        series = await get_execution_time_series(
            ctx.db,
            ctx.user,
            window,
            timezone_name,
            scope,
        )
    except ScopeNotAllowed as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    return ExecutionTimeSeriesResponse(
        window=series.window,
        timezone=series.timezone,
        buckets=[
            ExecutionTimeSeriesBucket(
                start=bucket.start,
                success_count=bucket.success_count,
                failed_count=bucket.failed_count,
            )
            for bucket in series.buckets
        ],
        success_count=series.success_count,
        failed_count=series.failed_count,
        total_count=series.total_count,
        success_rate=series.success_rate,
    )


@router.get(
    "/workflows",
    response_model=WorkflowMetricsResponse,
    summary="Get workflow-level metrics",
    description="Get aggregated execution metrics grouped by workflow. Platform admin only.",
)
async def get_workflow_metrics(
    ctx: Context,
    user: CurrentActiveUser,
    days: int = Query(default=30, ge=1, le=365, description="Number of days to include"),
    sort_by: str = Query(
        default="executions",
        description="Sort by: executions, memory, duration, cpu",
    ),
    limit: int = Query(default=20, ge=1, le=100, description="Max workflows to return"),
) -> WorkflowMetricsResponse:
    """
    Get workflow-level execution metrics.

    Platform admin only. Reads the run history source (kept runs plus the
    daily rollup of runs retention deleted). Rolled-up days contribute their
    daily peak memory to the memory average and their daily mean duration to
    the maximum duration, since individual runs are no longer stored.

    Args:
        days: Number of days to aggregate (default 30)
        sort_by: Sort field (executions, memory, duration, cpu)
        limit: Max workflows to return (default 20)

    Returns:
        Workflow metrics sorted by the specified field (descending)
    """
    await authorize_operation(ctx.db, user, "GET /api/metrics/workflows", GLOBAL)
    try:
        now = datetime.now(timezone.utc)
        runs = workflow_run_source(start=now - timedelta(days=days), end=now)

        # Define aggregation columns
        total_executions = func.sum(runs.c.run_count).label("total_executions")
        success_count = func.sum(
            case((runs.c.status == ExecutionStatus.SUCCESS, runs.c.run_count), else_=0)
        ).label("success_count")
        failed_count = func.sum(
            case((runs.c.status == ExecutionStatus.FAILED, runs.c.run_count), else_=0)
        ).label("failed_count")
        avg_memory = func.avg(runs.c.max_peak_memory_bytes).label("avg_memory")
        # Average over the runs that report the value, as avg() did: a kept
        # run without a duration (still in flight) does not drag it down.
        avg_duration = (
            func.sum(runs.c.total_duration_ms) / func.nullif(_runs_with(runs.c.total_duration_ms, runs), 0)
        ).label("avg_duration")
        avg_cpu = (
            func.sum(runs.c.total_cpu_seconds) / func.nullif(_runs_with(runs.c.total_cpu_seconds, runs), 0)
        ).label("avg_cpu")
        peak_memory = func.max(runs.c.max_peak_memory_bytes).label("peak_memory")
        max_duration = func.max(runs.c.total_duration_ms / runs.c.run_count).label("max_duration")

        # Map sort_by to columns
        sort_columns = {
            "executions": total_executions,
            "memory": avg_memory,
            "duration": avg_duration,
            "cpu": avg_cpu,
        }
        order_col = sort_columns.get(sort_by, total_executions)

        query = (
            select(
                runs.c.workflow_name,
                total_executions,
                success_count,
                failed_count,
                avg_memory,
                avg_duration,
                avg_cpu,
                peak_memory,
                max_duration,
            )
            .group_by(runs.c.workflow_name)
            .order_by(desc(order_col))
            .limit(limit)
        )

        result = await ctx.db.execute(query)
        rows = result.all()

        workflows = []
        for row in rows:
            total = row.total_executions or 0
            success = row.success_count or 0
            success_rate = (success / total * 100) if total > 0 else 0.0

            workflows.append(
                WorkflowMetricsSummary(
                    workflow_name=row.workflow_name,
                    total_executions=total,
                    success_count=success,
                    failed_count=row.failed_count or 0,
                    success_rate=round(success_rate, 2),
                    avg_memory_bytes=int(row.avg_memory or 0),
                    avg_duration_ms=int(row.avg_duration or 0),
                    avg_cpu_seconds=round(float(row.avg_cpu or 0), 3),
                    peak_memory_bytes=int(row.peak_memory or 0),
                    max_duration_ms=int(row.max_duration or 0),
                )
            )

        return WorkflowMetricsResponse(
            workflows=workflows,
            total_workflows=len(workflows),
            sort_by=sort_by,
            days=days,
        )

    except Exception as e:
        logger.exception(f"Error getting workflow metrics: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get workflow metrics",
        )


# =============================================================================
# Helper Functions
# =============================================================================


def _runs_with(column: ColumnElement, runs: Subquery) -> ColumnElement:
    """Runs in the source that carry ``column``; rolled-up rows always do."""
    return func.sum(case((column.isnot(None), runs.c.run_count), else_=0))


async def _get_recent_failures(
    ctx: Context,
    limit: int = 5,
    *,
    reach,
    caller,
) -> list[RecentFailure]:
    """Get recent failed executions.

    Rows are filtered to the original caller's metrics permission reach.
    """
    failures_query = (
        select(
            ExecutionModel.id,
            ExecutionModel.workflow_name,
            ExecutionModel.error_message,
            ExecutionModel.started_at,
            ExecutionModel.organization_id,
            ExecutionModel.executed_by,
            ExecutionModel.started_by_user_id,
            ExecutionModel.root_execution_id,
        )
        .where(ExecutionModel.status == ExecutionStatus.FAILED.value)
        .order_by(ExecutionModel.started_at.desc())
        .limit(limit)
    )
    predicate = reach.where(ExecutionModel.organization_id)
    if predicate is not None:
        failures_query = failures_query.where(predicate)
    failures_result = await ctx.db.execute(failures_query)
    failures_rows = failures_result.all()

    return [
        RecentFailure(
            execution_id=str(f.id),
            workflow_name=f.workflow_name or "Unknown",
            error_message=f.error_message if execution_read_access(caller, f).diagnostics else None,
            started_at=f.started_at.isoformat() if f.started_at else None,
        )
        for f in failures_rows
    ]


async def _compute_metrics_directly(
    ctx: Context, failure_reach, caller
) -> DashboardMetricsResponse:
    """
    Compute metrics directly from tables.

    Fallback when snapshot is not available.
    """
    from sqlalchemy import literal_column
    from src.models import Workflow, Form

    # Single query for all entity counts using subqueries
    # Note: Data providers are now in the workflows table with type='data_provider'
    counts_query = select(
        select(func.count(Workflow.id))
        .where(Workflow.is_active.is_(True))
        .where(Workflow.type.not_in(["data_provider", "service"]))  # Exclude providers and services from workflow count
        .correlate(None)
        .scalar_subquery()
        .label("workflow_count"),
        select(func.count(Form.id))
        .where(Form.is_active.is_(True))
        .correlate(None)
        .scalar_subquery()
        .label("form_count"),
        select(func.count(Workflow.id))
        .where(Workflow.is_active.is_(True))
        .where(Workflow.type == "data_provider")  # Count only data providers
        .correlate(None)
        .scalar_subquery()
        .label("provider_count"),
    )
    counts_result = await ctx.db.execute(counts_query)
    counts_row = counts_result.one()
    workflow_count = counts_row.workflow_count or 0
    form_count = counts_row.form_count or 0
    provider_count = counts_row.provider_count or 0

    # All-time run counts: kept executions plus runs retention rolled up.
    all_time = await all_time_run_totals(ctx.db)
    total_executions = all_time["total"]
    success_count = all_time["success"]
    failed_count = all_time["failed"]

    # Current state and duration come from kept executions.
    exec_stats_query = select(
        func.sum(
            case(
                (ExecutionModel.status == ExecutionStatus.RUNNING.value, 1),
                else_=0,
            )
        ).label("running_count"),
        func.sum(
            case(
                (ExecutionModel.status == ExecutionStatus.PENDING.value, 1),
                else_=0,
            )
        ).label("pending_count"),
        func.avg(
            case(
                (ExecutionModel.status == ExecutionStatus.SUCCESS.value, ExecutionModel.duration_ms),
                else_=literal_column("NULL"),
            )
        ).label("avg_duration_ms"),
    )
    exec_result = await ctx.db.execute(exec_stats_query)
    exec_row = exec_result.one()

    running_count = exec_row.running_count or 0
    pending_count = exec_row.pending_count or 0
    avg_duration_ms = exec_row.avg_duration_ms or 0

    success_rate = (success_count / total_executions * 100) if total_executions > 0 else 0.0
    avg_duration_seconds = float(avg_duration_ms) / 1000.0 if avg_duration_ms else 0.0

    recent_failures = await _get_recent_failures(
        ctx, reach=failure_reach, caller=caller
    )

    # Execution statistics
    execution_stats = ExecutionStats(
        total_executions=total_executions,
        success_count=success_count,
        failed_count=failed_count,
        running_count=running_count,
        pending_count=pending_count,
        success_rate=success_rate,
        avg_duration_seconds=avg_duration_seconds,
    )

    # ROI aggregates require metric visibility at the Global target.
    roi_24h = None
    if failure_reach.covers(None):
        roi_service = ROISettingsService(ctx.db)
        roi_settings = await roi_service.get_settings()
        roi_24h = ROISnapshot(
            total_time_saved=0,
            total_value=0.0,
            time_saved_unit=roi_settings.time_saved_unit,
            value_unit=roi_settings.value_unit,
        )

    return DashboardMetricsResponse(
        workflow_count=workflow_count,
        form_count=form_count,
        data_provider_count=provider_count,
        execution_stats=execution_stats,
        recent_failures=recent_failures,
        roi_24h=roi_24h,
    )
