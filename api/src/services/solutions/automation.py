"""Automatic delivery triggers for Git-connected Solution installs.

The scheduler and GitHub webhook endpoint only decide whether to enqueue the
existing ``solution.git_sync`` PlatformJob.  The job remains the sole writer,
so manual and automatic delivery share one durable dedupe key and Solution
resource lock.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.solution_git_sources import (
    github_client_for_repository,
    load_source,
    repository_name,
    resolve_tracking_ref,
)
from src.core.database import get_db_context
from src.jobs.platform.solution_git_sync import (
    SOLUTION_GIT_SYNC_DEFINITION,
    SolutionGitSyncPayload,
)
from src.models.orm.platform_jobs import PlatformJob
from src.models.orm.solutions import Solution
from src.services.authorization.callers import CallerUnavailable, load_human_caller
from src.services.platform_job_memory_profiles import build_resource_memory_profile_key
from src.services.platform_jobs import (
    enqueue_platform_job,
    ensure_platform_job_notification,
    publish_platform_job_update,
)
from src.services.solutions.authorization import authorize_scope, original_user_id

logger = logging.getLogger(__name__)

_RECONCILIATION_INTERVALS = {
    "webhook": timedelta(hours=6),
    "15m": timedelta(minutes=15),
    "hourly": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "daily": timedelta(days=1),
}
_SHA = re.compile(r"[0-9a-fA-F]{40,64}")


def is_due_for_reconciliation(solution: Solution, *, now: datetime) -> bool:
    """Whether a polling pass must cover this automatic delivery setting."""
    interval = _RECONCILIATION_INTERVALS.get(solution.git_auto_deploy)
    if interval is None:
        return False
    checked_at = solution.git_last_checked_at
    return checked_at is None or checked_at <= now - interval


async def automatic_delivery_caller(db: AsyncSession, solution: Solution):
    """Re-check the consenting actor before it can cause a later deployment."""
    if solution.git_auto_deploy_user_id is None:
        return None
    try:
        caller = await load_human_caller(db, solution.git_auto_deploy_user_id)
        # `load_human_caller` refreshes role membership; this second check
        # applies the deployment permission and current organization reach.
        await authorize_scope(
            db,
            caller.principal,
            solution.organization_id,
            "solutions.deploy",
        )
    except (CallerUnavailable, HTTPException):
        logger.warning(
            "Skipping automatic Solution delivery because its consenting actor no longer has deploy access",
            extra={"solution_id": str(solution.id)},
        )
        return None
    return caller


async def delivery_source_generation(db: AsyncSession, solution: Solution) -> str | None:
    """Read the connection generation that fences credential changes."""
    if solution.git_source_id is None:
        return None
    _, payload = await load_source(
        db,
        solution.git_source_id,
        solution.organization_id,
    )
    generation = payload.get("generation")
    return generation if isinstance(generation, str) else None


async def enqueue_automatic_delivery(
    db: AsyncSession,
    solution: Solution,
    *,
    target_sha: str | None = None,
) -> tuple[PlatformJob, bool] | None:
    """Queue a commit-aware sync without competing with a manual sync."""
    caller = await automatic_delivery_caller(db, solution)
    if caller is None:
        return None
    try:
        source_generation = await delivery_source_generation(db, solution)
    except HTTPException:
        logger.warning(
            "Skipping automatic Solution delivery because its Git source is no longer usable",
            extra={"solution_id": str(solution.id)},
        )
        return None

    job, reused = await enqueue_platform_job(
        db,
        SOLUTION_GIT_SYNC_DEFINITION,
        SolutionGitSyncPayload(
            solution_id=solution.id,
            target_sha=target_sha,
            automatic=True,
            git_source_id=solution.git_source_id,
            git_source_generation=source_generation,
            git_repo_url=solution.git_repo_url,
            git_tracking=solution.git_tracking,
            git_ref=solution.git_ref,
            repo_subpath=solution.repo_subpath,
            organization_id=solution.organization_id,
            git_auto_deploy_user_id=solution.git_auto_deploy_user_id,
            git_auto_deploy=solution.git_auto_deploy,
        ),
        # Deliberately identical to the manual sync key: an active manual job
        # remains intact, while a webhook/schedule cannot create another writer.
        dedupe_key=str(solution.id),
        resource_lock_key=f"solution:{solution.id}",
        priority=100,
        organization_id=solution.organization_id,
        requested_by_user_id=original_user_id(caller),
        requested_by_email=caller.principal.email,
        requested_by_name=caller.principal.name or caller.principal.email or "Unknown",
        resource_type="solution",
        resource_id=str(solution.id),
        title=f"Automatically update {solution.name} from Git",
        action_url=f"/solutions/{solution.id}",
        memory_profile_key=build_resource_memory_profile_key(
            SOLUTION_GIT_SYNC_DEFINITION.job_type, solution.id
        ),
    )
    if reused:
        # A running job may already have cloned a different commit. Recheck
        # at the next scheduler tick even for webhook and daily connections.
        solution.git_last_checked_at = None
    if job.notification_id is None:
        await ensure_platform_job_notification(db, job)
    return job, reused


async def _checkout_sha(db: AsyncSession, solution: Solution) -> str:
    """Resolve the exact branch/release commit through its authorized source."""
    assert solution.git_repo_url is not None
    resolved_ref = await resolve_tracking_ref(
        db,
        solution.git_source_id,
        solution.organization_id,
        solution.git_repo_url,
        solution.git_tracking,
        solution.git_ref,
    )
    client = await github_client_for_repository(
        db,
        solution.git_source_id,
        solution.organization_id,
        solution.git_repo_url,
    )
    return (
        await client.get_checkout_sha(
            repository_name(solution.git_repo_url),
            solution.git_tracking,
            resolved_ref,
        )
    ).lower()


async def _enqueue_if_changed(
    db: AsyncSession,
    solution: Solution,
    *,
    now: datetime,
) -> tuple[PlatformJob, bool] | None:
    """Check a ref before consuming a build slot for a Git sync."""
    try:
        target_sha = await _checkout_sha(db, solution)
    except Exception:  # noqa: BLE001 - an unreachable source must not abort all installs
        logger.exception(
            "Automatic Solution delivery check failed",
            extra={"solution_id": str(solution.id)},
        )
        return None
    solution.git_last_checked_at = now
    if target_sha == (solution.git_deployed_sha or "").lower():
        return None
    return await enqueue_automatic_delivery(db, solution, target_sha=target_sha)


async def reconcile_automatic_solution_deployments() -> dict[str, int]:
    """Poll due automatic installs, including six-hour webhook recovery."""
    now = datetime.now(timezone.utc)
    published = []
    checked = queued = 0
    async with get_db_context() as db:
        rows = (
            await db.execute(
                select(Solution).where(
                    Solution.git_connected.is_(True),
                    Solution.git_repo_url.is_not(None),
                    Solution.git_auto_deploy.in_(tuple(_RECONCILIATION_INTERVALS)),
                    Solution.git_tracking.in_(("branch", "latest_release")),
                )
            )
        ).scalars().all()
        for solution in rows:
            if not is_due_for_reconciliation(solution, now=now):
                continue
            checked += 1
            if solution.status != "active":
                continue
            delivery = await _enqueue_if_changed(db, solution, now=now)
            if delivery is not None:
                job, reused = delivery
                if not reused:
                    published.append(job)
                    queued += 1
        await db.commit()
    for job in published:
        await publish_platform_job_update(job)
    return {"checked": checked, "queued": queued}


def _webhook_matches(solution: Solution, event: str, payload: dict) -> bool:
    """Return whether a delivery can affect this install's configured ref."""
    if event == "push" and solution.git_tracking == "branch":
        ref = payload.get("ref")
        repository = payload.get("repository")
        default_branch = repository.get("default_branch") if isinstance(repository, dict) else None
        branch = solution.git_ref or default_branch
        if ref != f"refs/heads/{branch}" or payload.get("deleted") is True:
            return False
        sha = payload.get("after")
        return isinstance(sha, str) and bool(_SHA.fullmatch(sha)) and set(sha) != {"0"}
    if (
        event == "release"
        and solution.git_tracking == "latest_release"
        and payload.get("action") in {"published", "released"}
    ):
        release = payload.get("release")
        return isinstance(release, dict) and release.get("draft") is False and release.get("prerelease") is False
    return False


async def handle_github_event(
    db: AsyncSession,
    app_id: int,
    installation_id: int,
    repository_id: int,
    event: str,
    payload: dict,
    *,
    allowed_source_ids: set[UUID],
) -> dict[str, int]:
    """Queue matching webhook-mode installs after connection authorization.

    ``allowed_source_ids`` is computed from the verified GitHub App delivery;
    this function never trusts app/installation/repository values from payload
    alone.  The repository name check narrows a multi-repository connection.
    """
    del app_id, installation_id, repository_id  # authorization is represented by allowed_source_ids
    repository = payload.get("repository")
    full_name = repository.get("full_name") if isinstance(repository, dict) else None
    if not allowed_source_ids or not isinstance(full_name, str):
        return {"matched": 0, "queued": 0}

    rows = (
        await db.execute(
            select(Solution).where(
                Solution.git_connected.is_(True),
                Solution.git_auto_deploy == "webhook",
                Solution.git_tracking.in_(("branch", "latest_release")),
                Solution.git_source_id.in_(allowed_source_ids),
            )
        )
    ).scalars().all()
    now = datetime.now(timezone.utc)
    published = []
    matched = queued = 0
    for solution in rows:
        if not solution.git_repo_url:
            continue
        try:
            matches_repository = repository_name(solution.git_repo_url).casefold() == full_name.casefold()
        except HTTPException:
            logger.warning("Skipping automatic Solution delivery with an invalid repository URL", extra={"solution_id": str(solution.id)})
            continue
        if not matches_repository:
            continue
        if solution.status != "active" or not _webhook_matches(solution, event, payload):
            continue
        matched += 1
        delivery = await _enqueue_if_changed(db, solution, now=now)
        if delivery is not None:
            job, reused = delivery
            if not reused:
                published.append(job)
                queued += 1
    await db.commit()
    for job in published:
        await publish_platform_job_update(job)
    return {"matched": matched, "queued": queued}
