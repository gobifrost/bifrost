"""
Metrics Helper Functions

Functions for updating execution metrics on completion.
Called by the workflow execution consumer.
"""

import logging
from datetime import datetime, date, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import BindParameter, Integer, bindparam, exists, func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_session_factory
from src.models import ExecutionMetricsDaily, WorkflowROIDaily, Workflow
from src.models.enums import ExecutionStatus

logger = logging.getLogger(__name__)

# The upserts below run for every completed run, so each is built once and
# takes its sample as parameters: building one costs the API several times
# what sending it does.
_daily = ExecutionMetricsDaily.__table__
_roi = WorkflowROIDaily.__table__


def _sample(table: Any, column: str) -> BindParameter[Any]:
    """This run's value for ``column``."""
    return bindparam(f"run_{column}", type_=table.c[column].type)


def _daily_upsert(*, per_organization: bool, memory_known: bool, cpu_known: bool):  # type: ignore[no-untyped-def]
    """Add one run to a daily row, creating the row for its first run."""
    added = (
        "execution_count", "success_count", "failed_count", "timeout_count", "cancelled_count",
        "total_duration_ms", "total_memory_bytes", "total_cpu_seconds", "total_time_saved", "total_value",
    )
    total = {column: _daily.c[column] + _sample(_daily, column) for column in added}
    # Unknown memory/CPU samples add 0 to totals but never move the
    # peak columns: a missing sample must not read as "no usage", and
    # GREATEST(existing, 0) would drag a real peak down to 0 on rows whose
    # first sample is unknown.
    peaks = ["max_duration_ms"]
    if memory_known:
        peaks.append("peak_memory_bytes")
    if cpu_known:
        peaks.append("peak_cpu_seconds")
    update_set = {
        **total,
        # Derived atomically in the conflict update. Keeping this to one
        # statement minimizes the time the shared daily row is locked when
        # many executions finish together.
        "avg_duration_ms": func.floor(total["total_duration_ms"] / total["execution_count"]).cast(Integer),
        **{column: func.greatest(_daily.c[column], _sample(_daily, column)) for column in peaks},
        "updated_at": bindparam("run_updated_at", type_=_daily.c.updated_at.type),
    }
    stmt = insert(_daily).values(
        date=_sample(_daily, "date"),
        organization_id=_sample(_daily, "organization_id"),
        avg_duration_ms=_sample(_daily, "total_duration_ms"),
        max_duration_ms=_sample(_daily, "max_duration_ms"),
        peak_memory_bytes=_sample(_daily, "peak_memory_bytes"),
        peak_cpu_seconds=_sample(_daily, "peak_cpu_seconds"),
        **{column: _sample(_daily, column) for column in added},
    )
    # Use different conflict target based on whether this is org-specific or global:
    # - org_id is not None: use named constraint "uq_metrics_daily_date_org"
    # - org_id is None (global): use index_elements with index_where for partial unique index
    #   (PostgreSQL's ON CONFLICT ON CONSTRAINT only works with constraints, not indexes)
    if per_organization:
        return stmt.on_conflict_do_update(constraint="uq_metrics_daily_date_org", set_=update_set)
    return stmt.on_conflict_do_update(
        index_elements=["date"], index_where=text("organization_id IS NULL"), set_=update_set
    )


_DAILY_UPSERTS = {
    (per_organization, memory_known, cpu_known): _daily_upsert(
        per_organization=per_organization, memory_known=memory_known, cpu_known=cpu_known
    )
    for per_organization in (False, True)
    for memory_known in (False, True)
    for cpu_known in (False, True)
}


def _roi_upsert(*, per_organization: bool):  # type: ignore[no-untyped-def]
    added = ("execution_count", "success_count", "total_time_saved", "total_value")
    update_set = {
        **{column: _roi.c[column] + _sample(_roi, column) for column in added},
        "updated_at": bindparam("run_updated_at", type_=_roi.c.updated_at.type),
    }
    stmt = insert(_roi).values(
        **{column: _sample(_roi, column) for column in ("date", "workflow_id", "organization_id", *added)}
    )
    if per_organization:
        # For org-scoped metrics, use the 3-column constraint
        return stmt.on_conflict_do_update(constraint="uq_workflow_roi_daily", set_=update_set)
    # For global metrics (org_id IS NULL), use the partial unique index
    return stmt.on_conflict_do_update(
        index_elements=["date", "workflow_id"],
        index_where=text("organization_id IS NULL"),
        set_=update_set,
    )


_ROI_UPSERTS = {per_organization: _roi_upsert(per_organization=per_organization) for per_organization in (False, True)}
_WORKFLOW_EXISTS = select(
    exists().where(Workflow.__table__.c.id == bindparam("workflow", type_=Workflow.__table__.c.id.type))
)


def _parse_org_uuid(org_id: str | None) -> UUID | None:
    """Parse an organization ID in either accepted wire format.

    Callers pass either a bare UUID (workflow execution consumer) or the
    legacy ``"ORG:<uuid>"`` form. Anything else (including garbage) maps to
    ``None`` so the sample lands only on the global row instead of being
    double-counted there.
    """
    if not org_id:
        return None
    candidate = org_id.replace("ORG:", "") if org_id.startswith("ORG:") else org_id
    try:
        return UUID(candidate)
    except (ValueError, AttributeError):
        logger.warning("Unparseable organization id for metrics; using global row")
        return None


async def update_daily_metrics(
    org_id: str | None,
    status: str,
    duration_ms: int | None = None,
    peak_memory_bytes: int | None = None,
    cpu_total_seconds: float | None = None,
    time_saved: int = 0,
    value: float = 0.0,
    workflow_id: str | None = None,
    db: AsyncSession | None = None,
) -> None:
    """
    Update daily execution metrics.

    Called on each execution completion to update the daily aggregates.
    Uses upsert to create row if not exists, then increment counters.

    Args:
        org_id: Organization ID (None for global/platform executions)
        status: Final execution status
        duration_ms: Execution duration in milliseconds
        peak_memory_bytes: Peak memory usage
        cpu_total_seconds: Total CPU time
        time_saved: Minutes saved (only counted for SUCCESS)
        value: Value generated (only counted for SUCCESS)
        workflow_id: Workflow ID for per-workflow tracking
    """
    today = date.today()
    org_uuid = _parse_org_uuid(org_id)

    try:
        # Use provided session if given; otherwise open a new one
        if db is None:
            session_factory = get_session_factory()
            async with session_factory() as session:
                if org_uuid is not None:
                    await _upsert_daily_metrics(
                        session,
                        today,
                        org_uuid,
                        status,
                        duration_ms,
                        peak_memory_bytes,
                        cpu_total_seconds,
                        time_saved,
                        value,
                    )

                await _upsert_daily_metrics(
                    session,
                    today,
                    None,
                    status,
                    duration_ms,
                    peak_memory_bytes,
                    cpu_total_seconds,
                    time_saved,
                    value,
                )

                await session.commit()
        else:
            # Use provided session - caller manages commit
            if org_uuid is not None:
                await _upsert_daily_metrics(
                    db,
                    today,
                    org_uuid,
                    status,
                    duration_ms,
                    peak_memory_bytes,
                    cpu_total_seconds,
                    time_saved,
                    value,
                )

            await _upsert_daily_metrics(
                db,
                today,
                None,
                status,
                duration_ms,
                peak_memory_bytes,
                cpu_total_seconds,
                time_saved,
                value,
            )

    except Exception as e:
        logger.exception(f"Error updating daily metrics: {e}", exc_info=True)
        # Don't raise - metrics update failure shouldn't fail the execution


async def _upsert_daily_metrics(
    db,
    today: date,
    org_id: UUID | None,
    status: str,
    duration_ms: int | None,
    peak_memory_bytes: int | None,
    cpu_total_seconds: float | None,
    time_saved: int,
    value: float,
) -> None:
    """
    Upsert a single daily metrics row.

    Uses PostgreSQL INSERT ... ON CONFLICT to atomically update.
    """
    # Determine which counter to increment based on status
    is_success = status == ExecutionStatus.SUCCESS.value
    is_failed = status == ExecutionStatus.FAILED.value
    is_timeout = status == ExecutionStatus.TIMEOUT.value
    is_cancelled = status == ExecutionStatus.CANCELLED.value

    # Only count ROI for successful executions
    add_time_saved = time_saved if is_success else 0
    add_value = value if is_success else 0.0

    statement = _DAILY_UPSERTS[
        org_id is not None, peak_memory_bytes is not None, cpu_total_seconds is not None
    ]
    await db.execute(
        statement,
        {
            "run_date": today,
            "run_organization_id": org_id,
            "run_execution_count": 1,
            "run_success_count": 1 if is_success else 0,
            "run_failed_count": 1 if is_failed else 0,
            "run_timeout_count": 1 if is_timeout else 0,
            "run_cancelled_count": 1 if is_cancelled else 0,
            "run_total_duration_ms": duration_ms or 0,
            "run_max_duration_ms": duration_ms or 0,
            "run_total_memory_bytes": peak_memory_bytes or 0,
            "run_peak_memory_bytes": peak_memory_bytes or 0,
            "run_total_cpu_seconds": cpu_total_seconds or 0.0,
            "run_peak_cpu_seconds": cpu_total_seconds or 0.0,
            "run_total_time_saved": add_time_saved,
            "run_total_value": add_value,
            "run_updated_at": datetime.now(timezone.utc),
        },
    )


async def update_workflow_roi_daily(
    workflow_id: str,
    org_id: str | None,
    status: str,
    time_saved: int = 0,
    value: float = 0.0,
    db: AsyncSession | None = None,
) -> None:
    """
    Update daily workflow ROI metrics.

    Called on each execution completion to track per-workflow ROI.
    Uses upsert pattern to create row if not exists, then increment counters.

    Args:
        workflow_id: Workflow ID
        org_id: Organization ID (None for global/platform executions)
        status: Final execution status
        time_saved: Minutes saved (only counted for SUCCESS)
        value: Value generated (only counted for SUCCESS)
        db: Optional database session
    """
    logger.debug(f"ROI update called: workflow_id={workflow_id}, org_id={org_id}, status={status}, db_provided={db is not None}")
    today = date.today()
    workflow_uuid = UUID(workflow_id)
    org_uuid = _parse_org_uuid(org_id)

    def _is_missing_workflow_fk_violation(exc: IntegrityError) -> bool:
        orig = getattr(exc, "orig", None)
        orig_name = getattr(getattr(orig, "__class__", None), "__name__", "")
        if orig_name != "ForeignKeyViolationError":
            return False
        constraint_name = getattr(orig, "constraint_name", None)
        if constraint_name in {
            # Legacy name from before workflow_economics_daily -> workflow_roi_daily rename
            "workflow_economics_daily_workflow_id_fkey",
            "workflow_roi_daily_workflow_id_fkey",
        }:
            return True
        message = str(orig) if orig is not None else str(exc)
        return (
            "violates foreign key constraint" in message
            and "workflow" in message
            and ("workflows" in message or "workflow_id" in message)
        )

    # Check if workflow still exists (may have been deleted by test cleanup or user)
    async def _workflow_exists(session: AsyncSession) -> bool:
        result = await session.execute(_WORKFLOW_EXISTS, {"workflow": workflow_uuid})
        exists_result = result.scalar() or False
        logger.debug(f"ROI workflow exists check: workflow_id={workflow_id}, exists={exists_result}")
        return exists_result

    try:
        # Verify workflow exists before attempting ROI upsert
        if db is None:
            session_factory = get_session_factory()
            async with session_factory() as session:
                workflow_exists = await _workflow_exists(session)
                logger.debug(f"ROI existence check (new session): workflow_id={workflow_id}, exists={workflow_exists}")
                if not workflow_exists:
                    logger.debug(
                        f"Skipping ROI update - workflow {workflow_id} no longer exists"
                    )
                    return
        else:
            workflow_exists = await _workflow_exists(db)
            logger.debug(f"ROI existence check (provided session): workflow_id={workflow_id}, exists={workflow_exists}")
            if not workflow_exists:
                logger.debug(
                    f"Skipping ROI update - workflow {workflow_id} no longer exists"
                )
                return
    except Exception as e:
        logger.warning(f"Skipping ROI update - failed to check workflow existence: {e}")
        return

    logger.debug(f"ROI proceeding with upsert: workflow_id={workflow_id}")

    # Only count ROI for successful executions
    is_success = status == ExecutionStatus.SUCCESS.value
    add_time_saved = time_saved if is_success else 0
    add_value = value if is_success else 0.0

    try:
        # Use provided session if given; otherwise open a new one
        if db is None:
            session_factory = get_session_factory()
            async with session_factory() as session:
                await _upsert_workflow_roi(
                    session,
                    today,
                    workflow_uuid,
                    org_uuid,
                    is_success,
                    add_time_saved,
                    add_value,
                )
                await session.commit()
        else:
            # Use provided session - caller manages commit
            await _upsert_workflow_roi(
                db,
                today,
                workflow_uuid,
                org_uuid,
                is_success,
                add_time_saved,
                add_value,
            )

    except IntegrityError as e:
        orig = getattr(e, "orig", None)
        orig_class = getattr(getattr(orig, "__class__", None), "__name__", "unknown")
        constraint_name = getattr(orig, "constraint_name", "unknown")
        logger.warning(f"ROI IntegrityError caught: workflow_id={workflow_id}, orig_class={orig_class}, constraint={constraint_name}")
        if _is_missing_workflow_fk_violation(e):
            logger.warning(
                f"Skipping ROI update - workflow {workflow_id} not found (likely deleted during execution cleanup)"
            )
            if db is not None:
                await db.rollback()
            return
        logger.exception(
            f"Integrity error updating workflow ROI (not FK violation): {e}",
            exc_info=True,
        )
        if db is not None:
            await db.rollback()
    except Exception as e:
        logger.exception(
            f"Error updating workflow ROI: {e}",
            exc_info=True,
        )
        if db is not None:
            await db.rollback()
        # Don't raise - metrics update failure shouldn't fail the execution


async def _upsert_workflow_roi(
    db,
    today: date,
    workflow_id: UUID,
    org_id: UUID | None,
    is_success: bool,
    time_saved: int,
    value: float,
) -> None:
    """
    Upsert a single workflow ROI row.

    Uses PostgreSQL INSERT ... ON CONFLICT to atomically update.

    There are two unique constraints:
    - uq_workflow_roi_daily: (date, workflow_id, organization_id) for org-scoped rows
    - uq_workflow_roi_daily_date_workflow_global: partial index on (date, workflow_id)
      WHERE organization_id IS NULL for global rows
    """
    await db.execute(
        _ROI_UPSERTS[org_id is not None],
        {
            "run_date": today,
            "run_workflow_id": workflow_id,
            "run_organization_id": org_id,
            "run_execution_count": 1,
            "run_success_count": 1 if is_success else 0,
            "run_total_time_saved": time_saved,
            "run_total_value": value,
            "run_updated_at": datetime.now(timezone.utc),
        },
    )
