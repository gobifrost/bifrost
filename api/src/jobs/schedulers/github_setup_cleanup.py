"""Scheduled cleanup for expired GitHub App setup attempts."""

from src.core.database import get_db_context
from src.scheduler.registry import ScheduledTaskOutcome


async def cleanup_expired_github_setups() -> ScheduledTaskOutcome:
    from shared.github_git_app import scrub_expired_setups

    async with get_db_context() as db:
        result = await scrub_expired_setups(db)
    return ScheduledTaskOutcome(
        summary=(
            f"Scrubbed {result['scrubbed']} expired GitHub App setups and "
            f"removed {result['deleted']}"
        )
    )
