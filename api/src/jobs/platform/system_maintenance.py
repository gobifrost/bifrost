"""Durable handlers for network-bound recurring platform maintenance."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db_context
from src.core.principal import UserPrincipal
from src.jobs.platform.base import (
    PlatformJobContext,
    PlatformJobDefinition,
    PlatformJobFailure,
    define_platform_job,
)
from src.models.orm.platform_jobs import PlatformJob
from src.scheduler.registry import ScheduledTaskOutcome
from src.services.platform_jobs import enqueue_platform_job, publish_platform_job_update


# A sweep refreshes every token that would expire before the next one, plus a buffer.
OAUTH_REFRESH_INTERVAL_MINUTES = 15
REFRESH_BUFFER_MINUTES = 5


class OAuthRefreshPayload(BaseModel):
    trigger_type: str = "automatic"
    refresh_threshold_minutes: int | None = OAUTH_REFRESH_INTERVAL_MINUTES + REFRESH_BUFFER_MINUTES
    token_id: UUID | None = None


class EmptyMaintenancePayload(BaseModel):
    pass


async def run_oauth_refresh(
    context: PlatformJobContext, payload: OAuthRefreshPayload
) -> dict:
    from src.jobs.schedulers.oauth_token_refresh import run_refresh_job

    await context.report("Finding tokens that need refresh", percent=5)
    await context.log("info", "oauth_refresh_started", "OAuth token refresh sweep started")
    result = await run_refresh_job(
        trigger_type=payload.trigger_type,
        trigger_user=context.requested_by_email,
        refresh_threshold_minutes=payload.refresh_threshold_minutes,
        token_id=payload.token_id,
    )
    if payload.trigger_type == "automatic" and payload.token_id is None:
        from src.services.oauth_certificates import renew_certificates

        failures = await renew_certificates()
        if failures:
            await context.log("warning", "certificate_renewal_failed", f"{failures} certificate renewals failed")
            result["certificate_renewal_failed"] = failures
    await context.report("OAuth refresh sweep complete", percent=100)
    await context.log(
        "warning" if result.get("refresh_failed") else "info",
        "oauth_refresh_completed",
        (
            f"OAuth refresh completed: {result.get('refreshed_successfully', 0)} "
            f"succeeded, {result.get('refresh_failed', 0)} failed"
        ),
    )
    return result


async def run_webhook_renewal(
    context: PlatformJobContext, payload: EmptyMaintenancePayload
) -> dict:
    from src.jobs.schedulers.webhook_renewal import renew_expiring_webhooks

    await context.report("Finding webhook subscriptions to renew", percent=5)
    result = await renew_expiring_webhooks()
    await context.report("Webhook renewal sweep complete", percent=100)
    await context.log(
        "warning" if result.get("renewal_failed") else "info",
        "webhook_renewal_completed",
        (
            f"Webhook renewal completed: {result.get('renewed_successfully', 0)} "
            f"succeeded, {result.get('renewal_failed', 0)} failed"
        ),
    )
    return result


async def run_solution_update_check(
    context: PlatformJobContext, payload: EmptyMaintenancePayload
) -> dict:
    from src.jobs.schedulers.solution_update_check import check_solution_updates

    await context.report("Checking connected Solution repositories", percent=5)
    result = await check_solution_updates()
    await context.report("Solution update check complete", percent=100)
    await context.log(
        "info",
        "solution_update_check_completed",
        (
            f"Solution update check completed: {result.get('checked', 0)} checked, "
            f"{result.get('updates_found', 0)} updates found"
        ),
    )
    return result


async def run_file_index_reconciliation(
    context: PlatformJobContext, payload: EmptyMaintenancePayload
) -> dict:
    from src.services.file_index_reconciler import reconcile_file_index

    await context.report("Reconciling the workspace and Solution source index", percent=5)
    async with get_db_context() as db:
        result = await reconcile_file_index(db)
    await context.report("Source search index reconciled", percent=100)
    await context.log(
        "info",
        "file_index_reconciliation_completed",
        "File index reconciliation completed: "
        + "; ".join(
            f"{scope} +{stats['added']} ~{stats['updated']} -{stats['removed']}"
            + (f" failed={stats['failed']}" if stats.get("failed") else "")
            for scope, stats in result.items()
        ),
    )
    return result


async def run_artifact_retention_cleanup(
    context: PlatformJobContext, payload: EmptyMaintenancePayload
) -> dict:
    from src.services.artifact_retention import (
        ArtifactRetentionSettingsService,
        cleanup_expired_chat_artifacts,
    )

    from shared.knowledge_images import cleanup_detached_knowledge_images

    await context.report("Finding expired artifacts", percent=5)
    async with get_db_context() as db:
        settings = await ArtifactRetentionSettingsService(db).get_settings()
        deleted, failed = await cleanup_expired_chat_artifacts(db)
        await db.commit()
        deleted_images, failed_images = await cleanup_detached_knowledge_images(db)
        await db.commit()

    await context.report("Artifact retention cleanup complete", percent=100)
    await context.log(
        "warning" if failed or failed_images else "info",
        "artifact_retention_cleanup_completed",
        f"Artifact retention cleanup deleted {deleted} files with {failed} failures and "
        f"{deleted_images} detached knowledge images with {failed_images} failures",
    )
    return {
        "enabled": settings.enabled,
        "retention_days": settings.retention_days,
        "deleted_count": deleted,
        "failed_count": failed,
    }


async def run_model_catalog_refresh(
    context: PlatformJobContext, payload: EmptyMaintenancePayload
) -> dict:
    import httpx

    from src.services.model_catalog import (
        CatalogRefreshRejected,
        refresh_model_catalog,
    )

    await context.report("Checking models.dev for catalog changes", percent=5)
    try:
        async with get_db_context() as db:
            result = await refresh_model_catalog(db)
            await db.commit()
    except CatalogRefreshRejected as exc:
        raise PlatformJobFailure("catalog_rejected", str(exc)) from exc
    except httpx.HTTPError as exc:
        raise PlatformJobFailure(
            "catalog_unreachable",
            f"models.dev could not be reached ({exc}); keeping the last good catalog.",
            retryable=True,
        ) from exc
    await context.report("Model catalog refresh complete", percent=100)
    await context.log(
        "info",
        "model_catalog_refresh_completed",
        (
            f"Model catalog {'updated' if result.changed else 'unchanged'}: "
            f"{result.provider_count} providers, {result.model_count} models"
        ),
    )
    return {
        "changed": result.changed,
        "provider_count": result.provider_count,
        "model_count": result.model_count,
        "fetched_at": result.fetched_at.isoformat(),
    }


OAUTH_REFRESH_DEFINITION = define_platform_job(
    "oauth.refresh", OAuthRefreshPayload, run_oauth_refresh
)

WEBHOOK_RENEWAL_DEFINITION = define_platform_job(
    "webhook.renew", EmptyMaintenancePayload, run_webhook_renewal
)

SOLUTION_UPDATE_CHECK_DEFINITION = define_platform_job(
    "solution.update_check", EmptyMaintenancePayload, run_solution_update_check,
    historical_payload_models={1: EmptyMaintenancePayload},
)

FILE_INDEX_RECONCILIATION_DEFINITION = define_platform_job(
    "workspace.file_index_reconcile",
    EmptyMaintenancePayload,
    run_file_index_reconciliation,
)

ARTIFACT_RETENTION_CLEANUP_DEFINITION = define_platform_job(
    "artifact.retention_cleanup",
    EmptyMaintenancePayload,
    run_artifact_retention_cleanup,
)

MODEL_CATALOG_REFRESH_DEFINITION = define_platform_job(
    "model_catalog.refresh", EmptyMaintenancePayload, run_model_catalog_refresh
)


async def enqueue_system_maintenance(
    definition: PlatformJobDefinition,
    payload: BaseModel,
    *,
    title: str,
) -> ScheduledTaskOutcome:
    async with get_db_context() as db:
        job, reused = await enqueue_platform_job(
            db,
            definition,
            payload,
            dedupe_key="automatic",
            resource_lock_key=definition.job_type,
            priority=1000,
            organization_id=None,
            requested_by_user_id="system",
            requested_by_email="system@gobifrost.local",
            requested_by_name="Bifrost Scheduler",
            resource_type="system",
            resource_id=definition.job_type,
            title=title,
            action_url="/diagnostics",
        )
        await db.commit()
    await publish_platform_job_update(job)
    return ScheduledTaskOutcome(
        summary="Reused active job" if reused else "Durable job enqueued",
        platform_job_id=job.id,
    )


async def enqueue_automatic_oauth_refresh() -> ScheduledTaskOutcome:
    return await enqueue_system_maintenance(
        OAUTH_REFRESH_DEFINITION,
        OAuthRefreshPayload(),
        title="Refresh expiring OAuth tokens",
    )


async def enqueue_automatic_webhook_renewal() -> ScheduledTaskOutcome:
    return await enqueue_system_maintenance(
        WEBHOOK_RENEWAL_DEFINITION,
        EmptyMaintenancePayload(),
        title="Renew webhook subscriptions",
    )


async def enqueue_automatic_solution_update_check() -> ScheduledTaskOutcome:
    return await enqueue_system_maintenance(
        SOLUTION_UPDATE_CHECK_DEFINITION,
        EmptyMaintenancePayload(),
        title="Check Solution updates",
    )


async def enqueue_automatic_file_index_reconciliation() -> ScheduledTaskOutcome:
    return await enqueue_system_maintenance(
        FILE_INDEX_RECONCILIATION_DEFINITION,
        EmptyMaintenancePayload(),
        title="Reconcile workspace file index",
    )


async def enqueue_automatic_artifact_retention_cleanup() -> ScheduledTaskOutcome:
    return await enqueue_system_maintenance(
        ARTIFACT_RETENTION_CLEANUP_DEFINITION,
        EmptyMaintenancePayload(),
        title="Clean up expired artifacts",
    )


async def enqueue_automatic_model_catalog_refresh() -> ScheduledTaskOutcome:
    return await enqueue_system_maintenance(
        MODEL_CATALOG_REFRESH_DEFINITION,
        EmptyMaintenancePayload(),
        title="Refresh the model catalog",
    )


async def enqueue_manual_model_catalog_refresh(
    db: AsyncSession, user: UserPrincipal
) -> tuple[PlatformJob, bool]:
    """Queue an administrator-requested catalog refresh (deduplicated)."""
    from src.services.platform_jobs import ensure_platform_job_notification

    job, reused = await enqueue_platform_job(
        db,
        MODEL_CATALOG_REFRESH_DEFINITION,
        EmptyMaintenancePayload(),
        dedupe_key="manual",
        resource_lock_key=MODEL_CATALOG_REFRESH_DEFINITION.job_type,
        priority=500,
        organization_id=None,
        requested_by_user_id=user.user_id,
        requested_by_email=user.email,
        requested_by_name=user.name or user.email or "Unknown",
        resource_type="system",
        resource_id=MODEL_CATALOG_REFRESH_DEFINITION.job_type,
        title="Refresh the model catalog",
        action_url="/settings/ai",
    )
    if job.notification_id is None:
        await ensure_platform_job_notification(db, job)
    await db.commit()
    await db.refresh(job)
    await publish_platform_job_update(job)
    return job, reused
