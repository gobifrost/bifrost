"""
Maintenance Router

API endpoints for workspace maintenance operations.
Platform admin resource - no org scoping.
"""

import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, Request, HTTPException, Query, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.app_sdk_upgrade_settings import AppSdkUpgradeSettingsService
from shared.models import AppSdkUpgradeSettings, AppSdkUpgradeSettingsUpdate
from src.core.auth import Context, CurrentActiveUser
from src.services.authorization.enforce import authorize_operation
from src.services.authorization.evaluator import GLOBAL
from src.core.database import get_db
from src.jobs.platform.audit_archive import enqueue_manual_audit_archive
from src.jobs.platform.run_retention import enqueue_manual_run_retention
from src.jobs.platform.system_maintenance import (
    ARTIFACT_RETENTION_CLEANUP_DEFINITION,
    EmptyMaintenancePayload,
)
from src.models import (
    CleanupOrphanedResponse,
    DocsIndexResponse,
    MaintenanceStatus,
    OrphanedEntity,
    PreflightIssueResponse,
    PreflightResponse,
    ReimportJobResponse,
)
from src.models.contracts.artifact_retention import (
    ArtifactRetentionSettings,
    ArtifactRetentionSettingsUpdate,
)
from src.models.contracts.authz import LegacyCredentialStatus
from src.models.contracts.audit_retention import (
    AuditArchiveRunRequest,
    AuditExpiryPreview,
    AuditRetentionInfo,
    AuditRetentionSettings,
    AuditRetentionSettingsUpdate,
    AuditRetentionStatus,
)
from src.models.contracts.notifications import (
    NotificationCategory,
    NotificationCreate,
    NotificationStatus,
)
from src.models.contracts.platform_jobs import PlatformJobAccepted, PlatformJobPublic
from src.models.contracts.run_retention import (
    RunPayloadExportRequest,
    RunRetentionInfo,
    RunRetentionPreview,
    RunRetentionRunRequest,
    RunRetentionSettings,
    RunRetentionSettingsUpdate,
    RunRetentionStatus,
)
from src.models.orm import (
    Application,
    Workflow,
)
from src.models.orm.file_index import FileIndex
from src.services.app_dependencies import parse_dependencies
from src.services.artifact_retention import ArtifactRetentionSettingsService
from src.services.audit import emit_audit
from src.services.authorization.legacy_status import legacy_credential_status
from src.services.audit_retention.archiver import (
    latest_audit_archive_job,
    plan_expiry,
    retention_info,
)
from src.services.audit_retention.settings import AuditRetentionSettingsService
from src.services.notification_service import get_notification_service
from src.services.run_retention.deleter import (
    latest_run_retention_job,
    plan_run_retention,
    run_retention_info,
)
from src.services.run_retention.settings import RunRetentionSettingsService
from src.services.platform_jobs import (
    ensure_platform_job_notification,
    enqueue_platform_job,
    platform_job_to_public,
    publish_platform_job_update,
)

logger = logging.getLogger(__name__)

async def _authorize_global_route(
    request: Request, user: CurrentActiveUser, db: AsyncSession = Depends(get_db, scope="function")
) -> None:
    await authorize_operation(
        db, user, f"{request.method} {request.scope['route'].path}", GLOBAL
    )

router = APIRouter(prefix="/api/maintenance", tags=["Maintenance"], dependencies=[Depends(_authorize_global_route)])


@router.get(
    "/app-sdk-upgrades/settings",
    response_model=AppSdkUpgradeSettings,
    summary="Get automatic App SDK upgrade settings",
)
async def get_app_sdk_upgrade_settings(
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> AppSdkUpgradeSettings:
    return await AppSdkUpgradeSettingsService(db).get_settings()


@router.put(
    "/app-sdk-upgrades/settings",
    response_model=AppSdkUpgradeSettings,
    summary="Update automatic App SDK upgrade settings",
)
async def update_app_sdk_upgrade_settings(
    body: AppSdkUpgradeSettingsUpdate,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> AppSdkUpgradeSettings:
    service = AppSdkUpgradeSettingsService(db)
    before = await service.get_settings()
    after = await service.update_settings(
        AppSdkUpgradeSettings(enabled=body.enabled), updated_by=user.email
    )
    await emit_audit(
        db,
        "settings.app_sdk_upgrades.update",
        resource_type="system_config",
        details={"before": before.model_dump(), "after": after.model_dump()},
    )
    await db.commit()
    return after


@router.get(
    "/artifact-retention/settings",
    response_model=ArtifactRetentionSettings,
    summary="Get artifact retention settings",
)
async def get_artifact_retention_settings(
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> ArtifactRetentionSettings:
    return await ArtifactRetentionSettingsService(db).get_settings()


@router.put(
    "/artifact-retention/settings",
    response_model=ArtifactRetentionSettings,
    summary="Update artifact retention settings",
)
async def update_artifact_retention_settings(
    request: ArtifactRetentionSettingsUpdate,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> ArtifactRetentionSettings:
    service = ArtifactRetentionSettingsService(db)
    settings = await service.update_settings(
        ArtifactRetentionSettings.model_validate(request.model_dump()),
        updated_by=user.email,
    )
    await db.commit()
    return settings


@router.post(
    "/artifact-retention/cleanup",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Clean up expired artifacts",
)
async def cleanup_artifact_retention(
    response: Response,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PlatformJobAccepted:
    job, reused = await enqueue_platform_job(
        db,
        ARTIFACT_RETENTION_CLEANUP_DEFINITION,
        EmptyMaintenancePayload(),
        dedupe_key="manual",
        resource_lock_key=ARTIFACT_RETENTION_CLEANUP_DEFINITION.job_type,
        priority=500,
        organization_id=None,
        requested_by_user_id=user.user_id,
        requested_by_email=user.email,
        requested_by_name=user.name or user.email or "Unknown",
        resource_type="system",
        resource_id=ARTIFACT_RETENTION_CLEANUP_DEFINITION.job_type,
        title="Clean up expired artifacts",
        action_url="/settings/maintenance",
    )
    if job.notification_id is None:
        try:
            await ensure_platform_job_notification(db, job)
        except Exception:
            logger.warning(
                "Artifact retention cleanup queued without a progress notification",
                extra={"platform_job_id": str(job.id)},
                exc_info=True,
            )
    await db.commit()
    await db.refresh(job)
    await publish_platform_job_update(job)
    response.headers["Location"] = f"/api/platform-jobs/{job.id}"
    return PlatformJobAccepted(
        job_id=job.id,
        notification_id=job.notification_id,
        status=job.status,
        reused=reused,
    )


async def _audit_retention_status(
    db: AsyncSession, settings: AuditRetentionSettings
) -> AuditRetentionStatus:
    last_run = await latest_audit_archive_job(db)
    return AuditRetentionStatus(
        settings=settings,
        info=AuditRetentionInfo(**await retention_info(db, settings)),
        last_run=platform_job_to_public(last_run) if last_run else None,
    )


@router.get(
    "/audit-retention/settings",
    response_model=AuditRetentionStatus,
    summary="Get audit retention settings and archive status",
)
async def get_audit_retention_settings(
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> AuditRetentionStatus:
    settings = await AuditRetentionSettingsService(db).get_settings()
    return await _audit_retention_status(db, settings)


@router.put(
    "/audit-retention/settings",
    response_model=AuditRetentionStatus,
    summary="Update audit retention settings",
)
async def update_audit_retention_settings(
    body: AuditRetentionSettingsUpdate,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> AuditRetentionStatus:
    service = AuditRetentionSettingsService(db)
    before = await service.get_settings()
    after = await service.update_settings(
        AuditRetentionSettings(**body.model_dump()), updated_by=user.email
    )
    await emit_audit(
        db,
        "settings.audit_retention.update",
        resource_type="system_config",
        details={"before": before.model_dump(), "after": after.model_dump()},
    )
    await db.commit()
    return await _audit_retention_status(db, after)


@router.post(
    "/audit-retention/run",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Archive aged audit events now, or preview the run",
)
async def start_audit_archive(
    body: AuditArchiveRunRequest,
    response: Response,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PlatformJobAccepted:
    job, reused = await enqueue_manual_audit_archive(db, user, dry_run=body.dry_run)
    response.headers["Location"] = f"/api/platform-jobs/{job.id}"
    return PlatformJobAccepted(
        job_id=job.id,
        notification_id=job.notification_id,
        status=job.status,
        reused=reused,
    )


@router.get(
    "/audit-retention/preview",
    response_model=AuditExpiryPreview,
    summary="Preview which archived audit events an archive window would delete",
)
async def preview_audit_expiry(
    user: CurrentActiveUser,
    archive_days: int | None = Query(
        None, ge=1, description="Archive window in days; omit to keep archives forever."
    ),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> AuditExpiryPreview:
    expiry = (
        datetime.now(timezone.utc) - timedelta(days=archive_days)
        if archive_days is not None
        else None
    )
    return AuditExpiryPreview(**await plan_expiry(db, expiry=expiry))


async def _run_retention_status(
    db: AsyncSession, settings: RunRetentionSettings
) -> RunRetentionStatus:
    last_run = await latest_run_retention_job(db)
    return RunRetentionStatus(
        settings=settings,
        info=RunRetentionInfo(**await run_retention_info(db, settings)),
        last_run=platform_job_to_public(last_run) if last_run else None,
    )


@router.get(
    "/authz/legacy-status",
    response_model=LegacyCredentialStatus,
    summary="List what still depends on legacy runtime credentials",
    description=(
        "Live workflow executions and service attempts whose credentials are in the legacy "
        "format, and connected remote launchers that receive legacy credentials. The release "
        "that removes legacy runtime tokens refuses to install while either list is non-empty. "
        "Read-only."
    ),
)
async def get_legacy_credential_status(
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> LegacyCredentialStatus:
    return await legacy_credential_status(db)


@router.get(
    "/run-retention/settings",
    response_model=RunRetentionStatus,
    summary="Get run retention settings and status",
)
async def get_run_retention_settings(
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> RunRetentionStatus:
    settings = await RunRetentionSettingsService(db).get_settings()
    return await _run_retention_status(db, settings)


@router.put(
    "/run-retention/settings",
    response_model=RunRetentionStatus,
    summary="Update run retention settings",
)
async def update_run_retention_settings(
    body: RunRetentionSettingsUpdate,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> RunRetentionStatus:
    service = RunRetentionSettingsService(db)
    before = await service.get_settings()
    # A days-only update from an older CLI must not silently disable archival.
    try:
        proposed = RunRetentionSettings.model_validate(
            {**before.model_dump(), **body.model_dump(exclude_unset=True)}
        )
    except ValidationError as exc:
        raise HTTPException(422, exc.errors()[0]["msg"]) from exc
    after = await service.update_settings(proposed, updated_by=user.email)
    await emit_audit(
        db,
        "settings.run_retention.update",
        resource_type="system_config",
        details={"before": before.model_dump(), "after": after.model_dump()},
    )
    await db.commit()
    return await _run_retention_status(db, after)


@router.post(
    "/run-retention/run",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Delete expired runs and events now, or preview the run",
)
async def start_run_retention(
    body: RunRetentionRunRequest,
    response: Response,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PlatformJobAccepted:
    job, reused = await enqueue_manual_run_retention(db, user, dry_run=body.dry_run)
    response.headers["Location"] = f"/api/platform-jobs/{job.id}"
    return PlatformJobAccepted(
        job_id=job.id,
        notification_id=job.notification_id,
        status=job.status,
        reused=reused,
    )


@router.get(
    "/run-retention/preview",
    response_model=RunRetentionPreview,
    summary="Preview how many runs and events a retention window would delete",
)
async def preview_run_retention(
    user: CurrentActiveUser,
    days: int | None = Query(
        None, ge=30, le=3650, description="Retention window in days; omit to keep forever."
    ),
    payload_days: int | None = Query(None, ge=1, le=3650),
    archive_days: int | None = Query(None, ge=30, le=3650),
    archive_follow_retention: bool = True,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> RunRetentionPreview:
    from src.services.run_retention.archive import plan_payload_archive

    try:
        policy = RunRetentionSettings(
            days=days, payload_days=payload_days, archive_days=archive_days,
            archive_follow_retention=archive_follow_retention,
        )
    except ValidationError as exc:
        raise HTTPException(422, exc.errors()[0]["msg"]) from exc
    archive = await plan_payload_archive(db, policy)
    if days is None:
        return RunRetentionPreview(days=None, cutoff=None, workflow_runs=0, agent_runs=0, events=0, **archive)
    plan = await plan_run_retention(db, cutoff=datetime.now(timezone.utc) - timedelta(days=days))
    return RunRetentionPreview(
        days=days,
        cutoff=plan["cutoff"],
        workflow_runs=plan["workflow_runs"],
        agent_runs=plan["agent_runs"],
        events=plan["events"],
        **archive,
    )


@router.post("/run-retention/export", response_model=PlatformJobPublic, status_code=202)
async def export_run_payloads(
    body: RunPayloadExportRequest,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PlatformJobPublic:
    """Export archived runs completed within an inclusive UTC date range."""
    from src.jobs.platform.run_payload_export import enqueue_export
    return platform_job_to_public(await enqueue_export(db, user, body))


@router.get("/run-retention/export/{job_id}", response_class=StreamingResponse)
async def download_run_payloads(
    job_id: UUID,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> StreamingResponse:
    """Download the requesting administrator's completed archive export."""
    from src.jobs.platform.run_payload_export import open_export
    chunks = await open_export(db, user, job_id)
    return StreamingResponse(
        chunks, media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="run-payloads-{job_id}.jsonl.gz"',
                 "Cache-Control": "private, no-store"},
    )


@router.get(
    "/status",
    response_model=MaintenanceStatus,
    summary="Get maintenance status",
    description="Get current workspace maintenance status (Platform admin only)",
)
async def get_maintenance_status(
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> MaintenanceStatus:
    """
    Get the current maintenance status of the workspace.

    Returns:
        - total_files: Total number of Python files in file_index
        - last_reindex: Timestamp of last reindex (not tracked currently)
    """
    try:
        result = await db.execute(
            select(func.count()).select_from(FileIndex).where(
                FileIndex.path.endswith(".py"),
                ~FileIndex.path.endswith("/"),
            )
        )
        total_files = result.scalar() or 0

        return MaintenanceStatus(
            total_files=total_files,
            last_reindex=None,
        )

    except Exception as e:
        logger.exception(f"Error getting maintenance status: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get maintenance status",
        )


@router.post(
    "/index-docs",
    response_model=DocsIndexResponse,
    summary="Index platform documentation",
    description="Manually trigger indexing of Bifrost platform documentation into the knowledge store (Platform admin only)",
)
async def index_documentation(
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> DocsIndexResponse:
    """
    Manually index platform documentation into the knowledge store.

    This indexes all .txt files from the bundled documentation into embeddings
    for use by the Coding Assistant. Uses content hashing to avoid re-indexing
    unchanged files.

    Requires:
        - Platform admin access
        - Embeddings to be configured (OpenAI API key)

    Returns:
        DocsIndexResponse with indexing statistics
    """
    import time

    from src.services.docs_indexer import index_platform_docs

    start_time = time.time()

    try:
        result = await index_platform_docs()
        duration_ms = int((time.time() - start_time) * 1000)

        if result["status"] == "skipped":
            return DocsIndexResponse(
                status="skipped",
                files_indexed=0,
                files_unchanged=0,
                files_deleted=0,
                duration_ms=duration_ms,
                message=result.get("reason", "Indexing skipped"),
            )

        if result["status"] == "complete":
            indexed = result.get("indexed", 0)
            skipped = result.get("skipped", 0)
            deleted = result.get("deleted", 0)

            parts = [f"Indexed {indexed} files"]
            if skipped > 0:
                parts.append(f"{skipped} unchanged")
            if deleted > 0:
                parts.append(f"{deleted} orphaned removed")
            message = ", ".join(parts)

            return DocsIndexResponse(
                status="complete",
                files_indexed=indexed,
                files_unchanged=skipped,
                files_deleted=deleted,
                duration_ms=duration_ms,
                message=message,
            )

        return DocsIndexResponse(
            status="failed",
            duration_ms=duration_ms,
            message=f"Unexpected result: {result}",
        )

    except Exception as e:
        logger.exception(f"Error indexing documentation: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to index documentation: {str(e)}",
        )


@router.post(
    "/reimport",
    response_model=ReimportJobResponse,
    summary="Reimport from repository",
    description="Queue a reimport of all entities from S3. Poll GET /api/jobs/{job_id} for result.",
)
async def reimport_from_repo(
    ctx: Context,
    user: CurrentActiveUser,
) -> ReimportJobResponse:
    """
    Queue a reimport of all entities from the S3 repo.

    Returns a job_id immediately. Poll GET /api/jobs/{job_id} for completion.
    Platform admin only.
    """
    from src.jobs.platform.reimport import (
        WORKSPACE_REIMPORT_DEFINITION,
        WorkspaceReimportPayload,
    )
    from src.services.platform_jobs import enqueue_platform_job, publish_platform_job_update

    job, _ = await enqueue_platform_job(
        ctx.db,
        WORKSPACE_REIMPORT_DEFINITION,
        WorkspaceReimportPayload(),
        dedupe_key="workspace",
        resource_lock_key="workspace",
        priority=500,
        organization_id=None,
        requested_by_user_id=user.user_id,
        requested_by_email=user.email,
        requested_by_name=user.name or user.email or "Unknown",
        resource_type="workspace",
        resource_id="_repo",
        title="Reimport workspace",
        action_url="/diagnostics",
    )
    await ctx.db.commit()
    await publish_platform_job_update(job)
    return ReimportJobResponse(status=job.status, job_id=str(job.id))


@router.post(
    "/cleanup-orphaned",
    response_model=CleanupOrphanedResponse,
    summary="Clean up orphaned entity references",
    description="Deactivate workflows, forms, and agents whose files no longer exist in the workspace",
)
async def cleanup_orphaned(
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> CleanupOrphanedResponse:
    """
    Find and deactivate workflows that reference files no longer in FileIndex.

    Forms and agents are managed via the manifest (``.bifrost/forms.yaml`` /
    ``.bifrost/agents.yaml``); stale entries are cleaned up by the manifest
    import pipeline, not here.

    This is a synchronous DB-only operation (no S3/checkout needed).
    """
    try:
        # Get all existing file paths from FileIndex
        fi_result = await db.execute(select(FileIndex.path))
        existing_paths: set[str] = {row[0] for row in fi_result.all()}

        cleaned: list[OrphanedEntity] = []

        # Workflows — have a direct `path` column
        wf_result = await db.execute(
            select(Workflow).where(Workflow.is_active.is_(True))
        )
        for wf in wf_result.scalars().all():
            if wf.path and wf.path not in existing_paths:
                wf.is_active = False
                wf.is_orphaned = True
                cleaned.append(OrphanedEntity(
                    entity_type="workflow",
                    entity_id=str(wf.id),
                    entity_name=wf.display_name or wf.name,
                    path=wf.path,
                ))

        # Park service definitions for orphaned rows so live attempts stop
        # promptly (the claim join on type/is_active is the ultimate guard).
        from src.services.service_lifecycle import park_definitions_for_workflows

        await park_definitions_for_workflows(
            db,
            [UUID(w.entity_id) for w in cleaned if w.entity_type == "workflow"],
            reason="source file missing (orphan cleanup)",
        )

        await db.commit()

        if cleaned:
            logger.info(
                f"Cleaned up {len(cleaned)} orphaned entities: "
                f"{', '.join(f'{e.entity_type}:{e.entity_name}' for e in cleaned)}"
            )

        return CleanupOrphanedResponse(
            success=True,
            cleaned=cleaned,
            count=len(cleaned),
        )

    except Exception as e:
        logger.exception(f"Error cleaning up orphaned entities: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to clean up orphaned entities: {str(e)}",
        )


class AppDependencyIssue(BaseModel):
    """A missing dependency issue in an app."""

    app_id: str
    app_name: str
    app_slug: str
    file_path: str
    dependency_type: str
    dependency_id: str


class AppDependencyScanResponse(BaseModel):
    """Response from app dependency scan."""

    apps_scanned: int
    files_scanned: int
    dependencies_rebuilt: int
    issues_found: int
    issues: list[AppDependencyIssue]
    notification_created: bool


@router.post(
    "/scan-app-dependencies",
    response_model=AppDependencyScanResponse,
    summary="Scan app dependencies",
    description="Scan all app source files for workflow references and report issues (Platform admin only)",
)
async def scan_app_dependencies(
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> AppDependencyScanResponse:
    """
    Scan app file dependencies from source code in file_index.

    This endpoint:
    1. Reads all app source files from file_index (apps/{slug}/* paths)
    2. Parses source code for useWorkflow(), useWorkflowQuery(), useWorkflowMutation() calls
    3. Resolves references against active workflows
    4. Reports any dependencies that reference non-existent workflows

    Creates a platform admin notification if issues are found.
    """
    try:
        # Step 1: Get all apps
        apps_result = await db.execute(select(Application))
        apps = apps_result.scalars().all()

        # Build workflow lookup (all active workflows, all ref formats)
        wf_result = await db.execute(
            select(Workflow.id, Workflow.name, Workflow.path, Workflow.function_name)
            .where(Workflow.is_active.is_(True))
        )
        wf_lookup: set[str] = set()  # all valid ref formats
        for wf_id, wf_name, wf_path, wf_fn_name in wf_result.all():
            wf_lookup.add(str(wf_id))
            wf_lookup.add(wf_name)
            if wf_path and wf_fn_name:
                wf_lookup.add(f"{wf_path}::{wf_fn_name}")

        all_issues: list[AppDependencyIssue] = []
        total_deps_found = 0
        files_scanned = 0
        apps_seen: set[str] = set()

        for app in apps:
            prefix = app.repo_prefix
            fi_result = await db.execute(
                select(FileIndex.path, FileIndex.content).where(
                    FileIndex.path.startswith(prefix),
                )
            )

            app_files = fi_result.all()
            if not app_files:
                continue

            apps_seen.add(str(app.id))

            for fi_path, content in app_files:
                files_scanned += 1
                if not content:
                    continue

                refs = parse_dependencies(content)
                if not refs:
                    continue

                relative_path = fi_path[len(prefix):]

                for ref in refs:
                    total_deps_found += 1
                    # Check if ref resolves to an active workflow
                    resolved = ref in wf_lookup
                    if not resolved:
                        all_issues.append(
                            AppDependencyIssue(
                                app_id=str(app.id),
                                app_name=app.name,
                                app_slug=app.slug,
                                file_path=relative_path,
                                dependency_type="workflow",
                                dependency_id=ref,
                            )
                        )

        # Create notification if issues found
        notification_created = False
        if all_issues:
            notification_service = get_notification_service()

            apps_with_issues = len({i.app_slug for i in all_issues})
            title = f"Missing App Dependencies: {apps_with_issues} app(s)"

            # Check for existing notification to avoid duplicates
            existing = await notification_service.find_admin_notification_by_title(
                title=title,
                category=NotificationCategory.SYSTEM,
            )

            if not existing:
                # Build description with first few issues
                app_names = list({i.app_name for i in all_issues})[:3]
                description = f"{len(all_issues)} missing: {', '.join(app_names)}"
                if len(all_issues) > 3:
                    description += "..."

                await notification_service.create_notification(
                    user_id="system",
                    request=NotificationCreate(
                        category=NotificationCategory.SYSTEM,
                        title=title,
                        description=description,
                        metadata={
                            "action": "view_apps",
                            "issues": [
                                {
                                    "app_id": i.app_id,
                                    "app_name": i.app_name,
                                    "app_slug": i.app_slug,
                                    "file_path": i.file_path,
                                    "dependency_type": i.dependency_type,
                                    "dependency_id": i.dependency_id,
                                }
                                for i in all_issues
                            ],
                        },
                    ),
                    for_admins=True,
                    initial_status=NotificationStatus.AWAITING_ACTION,
                )
                notification_created = True

        logger.info(
            f"App dependency rebuild completed: scanned {len(apps_seen)} apps, "
            f"{files_scanned} files, rebuilt {total_deps_found} dependencies, "
            f"found {len(all_issues)} issues"
        )

        return AppDependencyScanResponse(
            apps_scanned=len(apps_seen),
            files_scanned=files_scanned,
            dependencies_rebuilt=total_deps_found,
            issues_found=len(all_issues),
            issues=all_issues,
            notification_created=notification_created,
        )

    except Exception as e:
        logger.exception(f"Error rebuilding app dependencies: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to rebuild app dependencies: {str(e)}",
        )


@router.post(
    "/preflight",
    response_model=PreflightResponse,
    summary="Run preflight validation",
    description="Run validation checks including unregistered function detection (Platform admin only)",
)
async def run_preflight(
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PreflightResponse:
    """Run preflight validation on the current workspace state."""
    import ast

    from src.services.file_storage import FileStorageService

    issues: list[PreflightIssueResponse] = []
    warnings: list[PreflightIssueResponse] = []

    service = FileStorageService(db)

    # List all files
    try:
        all_files = await service.list_files("", recursive=True)
    except Exception as e:
        logger.exception(f"Preflight: failed to list files: {e}")
        return PreflightResponse(
            valid=False,
            issues=[
                PreflightIssueResponse(
                    level="error",
                    category="system",
                    detail=f"Failed to list files: {e}",
                )
            ],
            warnings=[],
        )

    # Detect unregistered decorated functions.
    #
    # Memory note: on a workspace with hundreds of .py files the naive shape
    # (read all files, ast.parse each, hold every tree until the walk
    # finishes) retained 300+ MB per call in an e2e memory trace. AST objects
    # run ~10-50x the source byte size and they're cyclic, so Python's
    # generational GC doesn't reclaim them promptly. Fix: process one file
    # at a time and `del` the tree + strings before the next iteration so
    # peak RSS is bounded to a single file's AST, not the whole workspace.
    py_files = [f for f in all_files if f.path.endswith(".py")]
    decorator_names = {"workflow", "tool", "data_provider", "service"}
    for py_file in py_files:
        # Parse → collect candidate function names → release AST. All of
        # this is synchronous so when the block exits the AST and content
        # are released before we hit any `await`. Previous shape held the
        # tree across the inner `await db.execute(...)` which kept it alive
        # for the full DB round trip per decorator.
        try:
            content_result = await service.read_file(py_file.path)
            content = content_result[0] if isinstance(content_result, tuple) else content_result
            content_str = content.decode("utf-8", errors="replace")
            tree = ast.parse(content_str, filename=py_file.path)
        except Exception:
            continue

        candidates: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                dec_name = None
                if isinstance(dec, ast.Name):
                    dec_name = dec.id
                elif isinstance(dec, ast.Call) and isinstance(
                    dec.func, ast.Name
                ):
                    dec_name = dec.func.id
                if dec_name in decorator_names:
                    candidates.append(node.name)
                    break

        # Explicitly drop the big objects before the DB awaits. Without
        # this, async suspension during db.execute would keep them alive.
        del tree, content_str, content

        for fn_name in candidates:
            result = await db.execute(
                select(Workflow).where(
                    Workflow.path == py_file.path,
                    Workflow.function_name == fn_name,
                    Workflow.is_active.is_(True),
                )
            )
            if not result.scalar_one_or_none():
                warnings.append(
                    PreflightIssueResponse(
                        level="warning",
                        category="unregistered_function",
                        detail=(
                            f"Decorated function '{fn_name}' in"
                            f" {py_file.path} is not registered."
                            " Use POST /api/workflows/register to"
                            " register it."
                        ),
                        path=py_file.path,
                    )
                )

    valid = len(issues) == 0
    return PreflightResponse(valid=valid, issues=issues, warnings=warnings)
