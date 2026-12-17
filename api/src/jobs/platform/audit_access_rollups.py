"""Build complete Recommended Access hours in small, independently committed units."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import text

from src.core.database import get_db_context
from src.jobs.platform.base import PlatformJobContext, define_platform_job
from src.jobs.platform.system_maintenance import EmptyMaintenancePayload, enqueue_system_maintenance
from src.scheduler.registry import ScheduledTaskOutcome
from src.services.audit_access_rollups import build_hour, missing_hours, prune_expired_hours
from src.services.audit_retention.settings import AuditRetentionSettingsService

_HOUR = timedelta(hours=1)
_BATCH_HOURS = 96


async def run_audit_access_rollups(context: PlatformJobContext, payload: EmptyMaintenancePayload) -> dict:
    current_hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    async with get_db_context() as db:
        settings = await AuditRetentionSettingsService(db).get_settings()
        first_hour = current_hour - timedelta(days=settings.hot_days)
        await prune_expired_hours(db, first_hour, limit=_BATCH_HOURS)
        hours = await missing_hours(
            db,
            first_hour,
            current_hour - _HOUR,
            limit=_BATCH_HOURS,
        )

    built = 0
    for processed, hour in enumerate(hours, start=1):
        async with get_db_context() as db:
            await db.execute(text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED"))
            if await build_hour(db, hour):
                built += 1
        await context.report(f"Summarized {built} audit hours", current=processed, total=len(hours))
    return {"hours_built": built}


AUDIT_ACCESS_ROLLUPS_DEFINITION = define_platform_job(
    "audit.access_rollups", EmptyMaintenancePayload, run_audit_access_rollups
)


async def enqueue_automatic_audit_access_rollups() -> ScheduledTaskOutcome:
    return await enqueue_system_maintenance(
        AUDIT_ACCESS_ROLLUPS_DEFINITION,
        EmptyMaintenancePayload(),
        title="Summarize access checks",
    )
