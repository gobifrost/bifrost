"""REST endpoints for Solutions — installable surfaces (success-criteria §3).

An install is created here, then deployed via ``POST /{id}/deploy`` (the single
writer for a disconnected install). Deploy is a full replace by contract and is
non-interactive — it always applies the whole bundle.

Solution-management itself is an admin operation; the deployed *entities* are
what end users see (the Solution is invisible to them — criterion 16).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import zipfile
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Body, File, HTTPException, Response, UploadFile, status
from fastapi import Form as FastapiForm
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, noload
from starlette.background import BackgroundTask

from bifrost.solution_jobs import (
    DEPLOY_JOB_TIMEOUT_ERROR,
    DEPLOY_JOB_TIMEOUT_SECONDS,
)
from shared.app_build_errors import AppBuildMemoryError
from shared.logo_processing import is_logo_thumbnail_version
from shared.role_membership import effective_role_holders
from shared.solution_git_sources import (
    clone_solution_repository,
    list_repository_references,
    resolve_tracking_ref,
    validate_delivery,
    verify_checkout,
    list_sources,
    resolve_credentials,
)
from src.core.auth import Context, CurrentActiveUser
from src.core.principal import UserPrincipal
from shared.models import (
    SolutionDevContextRequest, SolutionDevContextResponse,
    SolutionAppBuildLookup, SolutionAppBuildMatches,
    SolutionGitReferences, SolutionGitSources,
)
from src.models.contracts.applications import (
    ApplicationSdkUpdateSkipped,
)
from src.models.contracts.solutions import (
    Solution as SolutionDTO,
    SolutionAccessUserSummary,
    SolutionCaptureCandidates,
    SolutionCaptureRequest,
    SolutionCaptureResponse,
    SolutionConfigStatus,
    SolutionCreate,
    SolutionDeleteSummary,
    SolutionDeletionSummary,
    SolutionEntityCounts,
    SolutionDependencyPreview,
    SolutionDependencyPreviewRequest,
    SolutionDeployEnqueued,
    SolutionDeployJobStatus,
    SolutionEntities,
    SolutionEntitySummary,
    SolutionFileSummary,
    SolutionExistingInstall,
    SolutionExportJobCreate,
    SolutionExportJobPublic,
    SolutionExportJobsList,
    SolutionExportDownloadLink,
    SolutionInstallPreview,
    PullAckRequest,
    PullAckResponse,
    SolutionReadme,
    SolutionReadmeUpdate,
    SolutionRepoPreviewRequest,
    SolutionSetupStatus,
    SolutionSdkUpdateBatchRequest,
    SolutionSdkUpdateBatchResponse,
    SolutionSdkUpdateAccepted,
    SolutionSdkStatus,
    SolutionSdkUpdateResponse,
    SolutionAppSdkStatus,
    SolutionsList,
    SolutionUpdate,
    SolutionUpgradeDiff,
    WorkspaceBundleImportRequest,
    WorkspaceBundlePreview,
    WorkspaceBundleRepoPreviewRequest,
)
from src.models.orm.agents import Agent, AgentRole
from src.models.orm.app_roles import AppRole
from src.models.orm.applications import Application
from src.models.orm.config import Config
from src.models.orm.custom_claims import CustomClaim
from src.models.orm.file_metadata import FileMetadata
from src.models.orm.forms import Form, FormRole
from src.models.orm.solution_config_schema import SolutionConfigSchema
from src.models.orm.solution_deploy_jobs import SolutionDeployJob
from src.models.orm.solution_export_jobs import SolutionExportJob
from src.models.orm.solutions import Solution as SolutionORM
from src.models.orm.platform_jobs import PlatformJob
from src.models.orm.tables import Table
from src.models.orm.users import Role, User
from src.models.orm.workflow_roles import WorkflowRole
from src.models.orm.workflows import Workflow
from src.jobs.platform.solution_export import (
    SOLUTION_EXPORT_DEFINITION,
    SolutionExportPayload,
)
from src.jobs.platform.solution_deploy import (
    SOLUTION_DEPLOY_DEFINITION,
    SolutionDeployPayload,
)
from src.jobs.platform.solution_git_sync import (
    SOLUTION_GIT_SYNC_DEFINITION,
    SolutionGitSyncPayload,
)
from src.services.platform_jobs import enqueue_platform_job, publish_platform_job_update
from src.services.platform_jobs import ensure_platform_job_notification
from src.models.contracts.platform_jobs import PlatformJobAccepted, PlatformJobStatus
from src.jobs.platform.workspace_bundle_import import (
    WORKSPACE_BUNDLE_IMPORT_DEFINITION,
    WorkspaceBundleImportPayload,
)
from src.jobs.platform.git_operation import WORKSPACE_MUTATION_RESOURCE_LOCK_KEY
from src.services.solutions.workspace_bundle_plan import (
    SolutionPackageWorkspaceProjection,
    WorkspaceBundlePlanner,
)
from src.services.solutions.workspace_bundle_storage import WorkspaceBundleStorage
from src.services.solutions.workspace_bundle_import import (
    WorkspaceBundleDecisionError,
    require_workspace_config_values,
)
from src.services.solutions.zip_install import (
    MAX_SOLUTION_ARCHIVE_BYTES,
    MAX_SOLUTION_BACKUP_ARCHIVE_BYTES,
)
from src.services.platform_jobs import ACTIVE_PLATFORM_JOB_STATUSES
from src.services.application_sdk_status import (
    CurrentApplicationSdkMetadata,
    application_sdk_status,
    load_current_sdk_metadata,
    sdk_source_available,
)
from src.services.platform_job_memory_profiles import (
    build_resource_memory_profile_key,
    build_solution_memory_profile_key,
)
from src.services.solutions.deploy_job_storage import SolutionDeployJobStorage
from shared.solution_deploy_status import project_solution_deploy_job_status
from src.services.solutions.deploy import (
    SolutionDeployConflict,
    SolutionDeployInstrumentation,
    SolutionDowngradeBlocked,
    SolutionFinalizeIncomplete,
    SolutionWorkflowNameMismatch,
    solution_deploy_instrumentation,
)
from src.services.solutions.export_jobs import (
    create_export_job,
    list_export_jobs,
    public_job,
)
from src.services.operation_catalog import operation_route
from src.services.authorization.enforce import Caller, load_caller, permitted_organizations, require_permission, user_reach
from src.services.solutions.deploy_authorization import (
    SolutionPermissionPrecheckFailed,
    require_solution_permissions,
    solution_missing_permissions,
)
from src.services.solutions.authorization import (
    authorize_backup_archive, authorize_scope, authorize_solution, original_organization, original_user_id,
)

if TYPE_CHECKING:
    from src.services.solutions.zip_install import PreviewResult

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/solutions", tags=["Solutions"])

UPLOAD_CHUNK_SIZE = 8 * 1024 * 1024
_ZIP_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


@router.post(
    "/{solution_id}/dev-context",
    response_model=SolutionDevContextResponse,
    summary="Create a local Solution development context",
)
async def create_solution_dev_context(
    solution_id: UUID,
    body: SolutionDevContextRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> SolutionDevContextResponse:
    """Issue a ten-minute, app-bound context for ``bifrost solution start``.

    The shared service deliberately checks current canonical Platform Admin
    authority rather than the access-token's legacy ``is_superuser`` claim.
    """
    from shared.solution_dev import issue_solution_dev_context

    return await issue_solution_dev_context(ctx.db, user, solution_id, body.app_id)


def _cleanup_file(path: str | Path) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 - best-effort response cleanup
        logger.warning("Failed to remove temporary file %s", path)


def _safe_zip_filename(filename: str) -> str:
    stem = filename.removesuffix(".zip")
    safe_stem = _ZIP_FILENAME_SAFE_RE.sub("-", stem).strip(".-_")
    return f"{safe_stem or 'solution-export'}.zip"


_WORKSPACE_PREVIEW_TTL = timedelta(minutes=30)


async def _resolve_workspace_scope_org(
    db: AsyncSession, raw: str | UUID | None,
) -> UUID | None:
    """Resolve the workspace-import target scope (None = global content).

    Returns the validated organization UUID, or None for global scope. Fails
    before any preview token is issued: malformed UUIDs are 422 and unknown
    organizations are 404, so the durable job can never stamp a dangling scope.
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        org_id = raw if isinstance(raw, UUID) else UUID(str(raw).strip())
    except (ValueError, AttributeError, TypeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid organization_id: {raw}",
        ) from exc
    from src.models.orm.organizations import Organization

    exists = await db.scalar(select(Organization.id).where(Organization.id == org_id))
    if exists is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Organization {org_id} not found",
        )
    return org_id


async def _load_workspace_preview_metadata(
    preview_token: str, *, requested_by: UUID
) -> tuple[UUID, WorkspaceBundleStorage, dict]:
    try:
        preview_id = UUID(preview_token)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace import preview not found") from exc
    storage = WorkspaceBundleStorage(preview_id)
    try:
        metadata = await storage.load_metadata()
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace import preview not found") from exc
    if metadata.get("requested_by") != str(requested_by):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workspace import preview not found")
    try:
        expires_at = datetime.fromisoformat(metadata["expires_at"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Workspace import preview is invalid") from exc
    if expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Workspace import preview has expired")
    return preview_id, storage, metadata


@router.post(
    "/import-workspace/preview", response_model=WorkspaceBundlePreview,
    summary="Preview a Solution archive as workspace content",
)
async def preview_workspace_import(
    file: Annotated[UploadFile, File()], ctx: Context, user: CurrentActiveUser,
    organization_id: Annotated[str | None, FastapiForm()] = None,
) -> WorkspaceBundlePreview:
    """Stage a requester-bound immutable archive and return its collision plan.

    ``organization_id`` selects the target scope for scoped definitions
    (absent = global workspace content). Files, integrations, and roles are
    always global.
    """
    scope_org_id = await _resolve_workspace_scope_org(ctx.db, organization_id)
    caller = await authorize_scope(ctx.db, user, scope_org_id, "solutions.readwrite")
    # Workspace imports also write global files, integrations, and roles.
    require_permission(caller, "solutions.readwrite", None)
    path = await _spool_upload_to_temp(file, prefix="bifrost-workspace-preview-")
    preview_id = uuid4()
    storage = WorkspaceBundleStorage(preview_id)
    try:
        digest, _size = await storage.stage_package(path)
        with tempfile.TemporaryDirectory(prefix="bifrost-workspace-preview-") as tmp:
            from src.services.solutions.zip_install import _parse_workspace, _safe_extract_path

            workspace = Path(tmp) / "workspace"
            workspace.mkdir()
            _safe_extract_path(path, str(workspace))
            projection = SolutionPackageWorkspaceProjection.from_preview(
                _parse_workspace(workspace), preview_id=preview_id, work_dir=workspace,
                organization_id=scope_org_id,
            )
            planned = await WorkspaceBundlePlanner(
                ctx.db, preview_id=preview_id, organization_id=scope_org_id,
            ).plan(projection)
            from src.services.solutions.connection_requirements import (
                inspect_connection_requirements,
            )

            requirements = await inspect_connection_requirements(
                ctx.db, list(projection.connection_schemas), scope_org_id
            )
            preview = planned.preview.model_copy(update={
                "preview_token": str(preview_id), "package_sha256": digest,
                "connection_requirements": requirements,
            })
            await storage.stage_metadata({
                "requested_by": str(original_user_id(caller)),
                "expires_at": (datetime.now(timezone.utc) + _WORKSPACE_PREVIEW_TTL).isoformat(),
                "package_sha256": digest,
                "organization_id": str(scope_org_id) if scope_org_id is not None else None,
                "preview": preview.model_dump(mode="json"),
                "manifest": planned.manifest.model_dump(mode="json"),
                "id_map": {str(source): str(target) for source, target in planned.id_map.items()},
                "file_hashes": planned.file_hashes,
                "destination_file_hashes": planned.destination_file_hashes,
            })
            return preview
    except (ValueError, zipfile.BadZipFile) as exc:
        await storage.delete()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    finally:
        _cleanup_file(path)


@router.post(
    "/import-workspace", response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a reviewed workspace bundle import",
)
async def enqueue_workspace_import(
    body: WorkspaceBundleImportRequest, response: Response, ctx: Context, user: CurrentActiveUser,
) -> PlatformJobAccepted:
    caller = await load_caller(ctx.db, user)
    preview_id, storage, metadata = await _load_workspace_preview_metadata(
        body.preview_token, requested_by=original_user_id(caller)
    )
    scope_org_id = UUID(metadata["organization_id"]) if metadata.get("organization_id") else None
    caller = await authorize_scope(ctx.db, user, scope_org_id, "solutions.readwrite")
    require_permission(caller, "solutions.readwrite", None)
    preview = WorkspaceBundlePreview.model_validate(metadata["preview"])
    conflicts = {item.id for item in preview.items if item.classification == "conflict"}
    if {decision.item_id for decision in body.decisions} != conflicts:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="every workspace import conflict requires exactly one decision",
        )
    declared_config_keys = {str(schema["key"]) for schema in preview.config_schemas}
    if set(body.config_values) - declared_config_keys:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="workspace import config values must match declared keys",
        )
    try:
        require_workspace_config_values(preview, body.decisions, body.config_values)
    except WorkspaceBundleDecisionError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc),
        ) from exc
    payload = WorkspaceBundleImportPayload(
        preview_id=preview_id, package_sha256=preview.package_sha256,
        decisions=body.decisions, config_values=body.config_values,
    )
    job, reused = await enqueue_platform_job(
        ctx.db,
        WORKSPACE_BUNDLE_IMPORT_DEFINITION,
        payload,
        # A preview is requester-bound state, even when two archives have the
        # same bytes. Never let a caller reuse another preview's active job.
        dedupe_key=f"{original_user_id(caller)}:{preview_id}",
        resource_lock_key=WORKSPACE_MUTATION_RESOURCE_LOCK_KEY,
        priority=500,
        organization_id=scope_org_id,
        requested_by_user_id=original_user_id(caller),
        requested_by_email=user.email,
        requested_by_name=user.name or user.email or "Unknown",
        resource_type="workspace",
        resource_id="bundle-import",
        title=f"Import workspace bundle {preview.package_name}",
        action_url="/solutions",
    )
    if reused and not _same_workspace_bundle_decisions(job, payload):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A workspace import with different decisions is already active for this preview.",
        )
    if job.notification_id is None:
        await ensure_platform_job_notification(ctx.db, job)
    if not reused:
        metadata["platform_job_id"] = str(job.id)
        await storage.stage_metadata(metadata)
    await ctx.db.commit()
    await publish_platform_job_update(job)
    response.headers["Location"] = f"/api/platform-jobs/{job.id}"
    return PlatformJobAccepted(
        job_id=job.id, status=PlatformJobStatus(job.status), reused=reused,
        notification_id=job.notification_id,
    )


async def _stage_workspace_preview(
    ctx: Context,
    user: CurrentActiveUser,
    *,
    work_dir: Path,
    staging_zip: Path,
    source_kind: str,
    organization_id: UUID | None = None,
    repo_url: str | None = None,
    git_ref: str | None = None,
    repo_subpath: str | None = None,
    resolved_commit: str | None = None,
) -> WorkspaceBundlePreview:
    """Plan a workspace bundle from an already-validated tree and stage it.

    ZIP and repository inputs converge here: both supply a validated Solution
    package directory plus the exact bytes the durable job will re-parse.
    """
    from src.services.solutions.zip_install import _parse_workspace

    caller = await authorize_scope(ctx.db, user, organization_id, "solutions.readwrite")
    require_permission(caller, "solutions.readwrite", None)
    preview_id = uuid4()
    storage = WorkspaceBundleStorage(preview_id)
    try:
        digest, _size = await storage.stage_package(staging_zip)
        projection = SolutionPackageWorkspaceProjection.from_preview(
            _parse_workspace(work_dir), preview_id=preview_id, work_dir=work_dir,
            organization_id=organization_id,
        )
        planned = await WorkspaceBundlePlanner(
            ctx.db, preview_id=preview_id, organization_id=organization_id,
        ).plan(projection)
        from src.services.solutions.connection_requirements import (
            inspect_connection_requirements,
        )

        requirements = await inspect_connection_requirements(
            ctx.db, list(projection.connection_schemas), organization_id
        )
        preview = planned.preview.model_copy(update={
            "preview_token": str(preview_id),
            "package_sha256": digest,
            "source_kind": source_kind,
            "repo_url": repo_url,
            "git_ref": git_ref,
            "repo_subpath": repo_subpath,
            "resolved_commit": resolved_commit,
            "connection_requirements": requirements,
        })
        await storage.stage_metadata({
            "requested_by": str(original_user_id(caller)),
            "expires_at": (datetime.now(timezone.utc) + _WORKSPACE_PREVIEW_TTL).isoformat(),
            "package_sha256": digest,
            "organization_id": str(organization_id) if organization_id is not None else None,
            "preview": preview.model_dump(mode="json"),
            "manifest": planned.manifest.model_dump(mode="json"),
            "id_map": {str(source): str(target) for source, target in planned.id_map.items()},
            "file_hashes": planned.file_hashes,
            "destination_file_hashes": planned.destination_file_hashes,
            "source_kind": source_kind,
            "repo_url": repo_url,
            "git_ref": git_ref,
            "repo_subpath": repo_subpath,
            "resolved_commit": resolved_commit,
        })
        return preview
    except (ValueError, zipfile.BadZipFile) as exc:
        await storage.delete()
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.post(
    "/import-workspace/preview-repo", response_model=WorkspaceBundlePreview,
    summary="Preview a Solution repository snapshot as workspace content",
)
async def preview_workspace_import_repo(
    body: WorkspaceBundleRepoPreviewRequest, ctx: Context, user: CurrentActiveUser,
) -> WorkspaceBundlePreview:
    """Clone, validate, and plan a one-time repository snapshot.

    Snapshot semantics: coordinates and the resolved commit are bound into the
    staged preview for audit/retry, but no Solution record, install ID, or
    ongoing package-repository connection is created. Checkout, ref, subfolder,
    or descriptor failures return 422 before any preview token is issued.
    ``organization_id`` selects the target scope (absent = global).
    """
    scope_org_id = await _resolve_workspace_scope_org(ctx.db, body.organization_id)
    caller = await authorize_scope(ctx.db, user, scope_org_id, "solutions.readwrite")
    require_permission(caller, "solutions.readwrite", None)
    import shutil

    from src.services.solutions.git_sync import (
        NotASolutionWorkspace,
        resolve_repo_subpath,
    )

    tmp = Path(tempfile.mkdtemp(prefix="bifrost-workspace-repo-preview-"))
    try:
        checkout = tmp / "checkout"
        try:
            await clone_solution_repository(ctx.db, body.git_source_id, scope_org_id, body.repo_url, checkout, body.git_ref)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Could not clone {body.repo_url}: {exc}",
            ) from exc
        try:
            root = resolve_repo_subpath(checkout, body.repo_subpath)
        except NotASolutionWorkspace as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        marker = Path(os.path.realpath(os.path.join(os.path.realpath(root), "bifrost.solution.yaml")))
        if not marker.is_file() or not str(marker).startswith(os.path.realpath(root) + os.sep):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"No bifrost.solution.yaml at {body.repo_subpath or '<repo root>'} in {body.repo_url}",
            )
        symlink = next((path for path in root.rglob("*") if path.is_symlink()), None)
        if symlink is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Solution repo workspaces may not contain symlinks (found {symlink.relative_to(root).as_posix()}).",
            )
        try:
            proc = await asyncio.create_subprocess_exec(
                "git", "rev-parse", "HEAD", cwd=str(checkout),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            stdout, _stderr = await proc.communicate()
            resolved_commit = stdout.decode().strip() if proc.returncode == 0 else None
        except Exception:
            resolved_commit = None
        if not resolved_commit:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Could not resolve commit for {body.repo_url} at ref {body.git_ref or 'default'}.",
            )
        from bifrost.commands.solution import _build_deploy_zip

        staging_zip = tmp / "package.zip"
        staging_zip.write_bytes(_build_deploy_zip(root, extra_text_files={}))
        return await _stage_workspace_preview(
            ctx, user,
            work_dir=root, staging_zip=staging_zip, source_kind="repo",
            organization_id=scope_org_id,
            repo_url=body.repo_url, git_ref=body.git_ref,
            repo_subpath=body.repo_subpath, resolved_commit=resolved_commit,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _same_workspace_bundle_decisions(
    job: PlatformJob, requested: WorkspaceBundleImportPayload,
) -> bool:
    if job.encrypted_payload is None:
        return False
    from src.core.security import decrypt_secret

    active = WorkspaceBundleImportPayload.model_validate_json(decrypt_secret(job.encrypted_payload))
    return (
        active.preview_id == requested.preview_id
        and active.package_sha256 == requested.package_sha256
        and sorted((decision.item_id, decision.action) for decision in active.decisions)
        == sorted((decision.item_id, decision.action) for decision in requested.decisions)
        and active.config_values == requested.config_values
    )


async def _spool_upload_to_temp(
    file: UploadFile, *, prefix: str, max_bytes: int | None = None,
) -> Path:
    limit = MAX_SOLUTION_ARCHIVE_BYTES if max_bytes is None else max_bytes
    tmp = tempfile.NamedTemporaryFile(prefix=prefix, suffix=".zip", delete=False)
    path = Path(tmp.name)
    try:
        with tmp:
            compressed_size = 0
            while chunk := await file.read(UPLOAD_CHUNK_SIZE):
                compressed_size += len(chunk)
                if compressed_size > limit:
                    raise HTTPException(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail="Solution archive exceeds the compressed upload limit.",
                    )
                tmp.write(chunk)
    except Exception:
        _cleanup_file(path)
        raise
    return path


async def _lock_solution_operation(db: AsyncSession, solution_id: UUID) -> None:
    """Serialize Solution mutations with SDK-update enqueue decisions."""
    await db.execute(
        text(
            "SELECT pg_advisory_xact_lock("
            "hashtext('bifrost:solution-operation:' || :solution_id))"
        ),
        {"solution_id": str(solution_id)},
    )


async def _active_solution_sdk_update_exists(
    db: AsyncSession, solution_id: UUID
) -> bool:
    """Return whether an owned App has a queued or running SDK rebuild."""
    app_ids = [
        str(app_id)
        for app_id in (
            await db.execute(
                select(Application.id).where(Application.solution_id == solution_id)
            )
        ).scalars().all()
    ]
    if not app_ids:
        return False
    return (
        await db.execute(
            select(PlatformJob.id)
            .where(
                PlatformJob.job_type == "application.sdk_update",
                PlatformJob.resource_id.in_(app_ids),
                PlatformJob.status.in_(ACTIVE_PLATFORM_JOB_STATUSES),
            )
            .limit(1)
        )
    ).scalar_one_or_none() is not None


async def _enqueue_solution_deploy_job(
    db: AsyncSession,
    *,
    kind: str,
    install_id: UUID | None,
    organization_id: UUID | None,
    options: dict,
    requested_by_user_id: UUID,
    requested_by_email: str,
    requested_by_name: str,
    input_path: Path | None = None,
    input_bytes: bytes | None = None,
    memory_profile_key: str,
) -> SolutionDeployJob:
    """Stage one validated input and atomically expose its central job row."""
    if (input_path is None) == (input_bytes is None):
        raise ValueError("exactly one staged input is required")
    if install_id is not None:
        await _lock_solution_operation(db, install_id)
        if await _active_solution_sdk_update_exists(db, install_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An App SDK update is already in progress for this Solution.",
            )
    job_id = uuid4()
    storage = SolutionDeployJobStorage(job_id)
    if input_path is not None:
        digest, _ = await storage.write_path(input_path)
    else:
        assert input_bytes is not None
        digest, _ = await storage.write_bytes(input_bytes)

    projection = SolutionDeployJob(
        id=job_id,
        install_id=install_id,
        status="queued",
    )
    db.add(projection)
    try:
        platform_job, _ = await enqueue_platform_job(
            db,
            SOLUTION_DEPLOY_DEFINITION,
            SolutionDeployPayload(
                deploy_job_id=job_id,
                kind=kind,
                install_id=install_id,
                input_sha256=digest,
                options=options,
            ),
            dedupe_key=str(job_id),
            resource_lock_key=f"solution:{install_id}" if install_id else None,
            priority=500,
            organization_id=organization_id,
            requested_by_user_id=requested_by_user_id,
            requested_by_email=requested_by_email,
            requested_by_name=requested_by_name,
            resource_type="solution_deploy",
            resource_id=str(job_id),
            title=f"Solution {kind.replace('_', ' ')}",
            action_url=(f"/solutions/{install_id}" if install_id else "/solutions"),
            job_id=job_id,
            memory_profile_key=memory_profile_key,
        )
        await db.commit()
        await db.refresh(projection)
    except Exception:
        await db.rollback()
        await storage.delete()
        raise
    await publish_platform_job_update(platform_job)
    return projection


@router.post("", response_model=SolutionDTO, status_code=status.HTTP_201_CREATED, summary="Create a Solution install (admin only)", **operation_route("solutions.create"))
async def create_solution(body: SolutionCreate, ctx: Context, user: CurrentActiveUser) -> SolutionDTO:
    # Install kind is DERIVED from organization_id (unified --org standard) —
    # there is no `scope` input. HOME (organization_id absent) => the caller's
    # own org; explicit null => global (org NULL); a UUID => that org.
    caller = await load_caller(ctx.db, user)
    if "organization_id" in body.model_fields_set:
        org_id: UUID | None = body.organization_id  # explicit (null == global)
    else:
        org_id = original_organization(caller)
        if org_id is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="install requires an organization (caller has no org; "
                "pass organization_id, or null for a global install)",
            )

    caller = await authorize_scope(ctx.db, user, org_id, "solutions.readwrite")
    await validate_delivery(ctx.db, body.git_source_id, org_id, body.git_repo_url, body.git_tracking,
                            body.git_ref, body.git_auto_deploy, body.git_connected)
    if body.git_source_id:
        if not body.git_repo_url:
            raise HTTPException(422, "Select a repository for this connection.")
        await resolve_credentials(ctx.db, body.git_source_id, org_id, body.git_repo_url)
    if body.git_auto_deploy != "off":
        await authorize_scope(ctx.db, user, org_id, "solutions.deploy")
    row = SolutionORM(
        slug=body.slug,
        name=body.name,
        organization_id=org_id,
        allow_outbound_access=body.allow_outbound_access,
        allow_inbound_access=body.allow_inbound_access,
        allow_sdk_access=body.allow_sdk_access,
        git_connected=body.git_connected,
        git_repo_url=body.git_repo_url,
        git_source_id=body.git_source_id,
        git_tracking=body.git_tracking,
        git_auto_deploy=body.git_auto_deploy,
        git_auto_deploy_user_id=original_user_id(caller) if body.git_auto_deploy != "off" else None,
        repo_subpath=body.repo_subpath,
        git_ref=body.git_ref,
    )
    ctx.db.add(row)
    try:
        await ctx.db.flush()
    except IntegrityError as exc:
        await ctx.db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    await ctx.db.commit()
    await ctx.db.refresh(row)
    return SolutionDTO.model_validate(row)


async def _count_by_solution(ctx: Context, model: type, solution_ids: list[UUID]) -> dict[UUID, int]:
    if not solution_ids:
        return {}
    rows = await ctx.db.execute(
        select(model.solution_id, func.count())  # type: ignore[attr-defined]
        .where(model.solution_id.in_(solution_ids))  # type: ignore[attr-defined]
        .group_by(model.solution_id)  # type: ignore[attr-defined]
    )
    return {solution_id: int(count) for solution_id, count in rows.all() if solution_id is not None}


async def _solution_entity_counts(
    ctx: Context, solution_ids: list[UUID]
) -> dict[UUID, SolutionEntityCounts]:
    counts = {
        solution_id: SolutionEntityCounts()
        for solution_id in solution_ids
    }
    for attr, model in (
        ("workflows", Workflow),
        ("apps", Application),
        ("forms", Form),
        ("agents", Agent),
        ("tables", Table),
        ("claims", CustomClaim),
        ("files", FileMetadata),
    ):
        by_solution = await _count_by_solution(ctx, model, solution_ids)
        for solution_id, count in by_solution.items():
            setattr(counts[solution_id], attr, count)
    return counts


def _solution_sdk_status_from_apps(
    *,
    solution_id: UUID,
    solution_status: str,
    apps: list[Application],
    current_sdk: CurrentApplicationSdkMetadata,
) -> tuple[SolutionSdkStatus, list[Application]]:
    summaries: list[SolutionAppSdkStatus] = []
    actionable_apps: list[Application] = []
    solution_is_active = solution_status == "active"
    for app in apps:
        status_value = application_sdk_status(app, current_sdk)
        source_available = sdk_source_available(app)
        actionable = (
            solution_is_active
            and app.app_model == "standalone_v2"
            and source_available
            and status_value in ("unknown", "update_available", "update_required")
        )
        if actionable:
            actionable_apps.append(app)
        summaries.append(
            SolutionAppSdkStatus(
                application_id=app.id,
                slug=app.slug,
                sdk_status=status_value,
                sdk_source_available=source_available,
                actionable=actionable,
            )
        )
    if not solution_is_active:
        aggregate = "not_applicable"
    elif any(item.sdk_status == "update_required" for item in summaries):
        aggregate = "update_required"
    elif any(item.sdk_status == "update_available" for item in summaries):
        aggregate = "update_available"
    elif any(item.sdk_status == "unknown" for item in summaries):
        aggregate = "unknown"
    elif any(item.sdk_status == "current" for item in summaries):
        aggregate = "current"
    else:
        aggregate = "not_applicable"
    return (
        SolutionSdkStatus(
            solution_id=solution_id,
            sdk_status=aggregate,
            actionable_count=len(actionable_apps),
            apps=summaries,
        ),
        actionable_apps,
    )


def _default_solution_sdk_status(solution_id: UUID) -> SolutionSdkStatus:
    return SolutionSdkStatus(
        solution_id=solution_id,
        sdk_status="not_applicable",
        actionable_count=0,
        apps=[],
    )


async def _solution_sdk_statuses_for_rows(
    ctx: Context, rows: list[SolutionORM]
) -> dict[UUID, SolutionSdkStatus]:
    if not rows:
        return {}
    solution_ids = [row.id for row in rows]
    apps = (
        (
            await ctx.db.execute(
                select(Application).where(Application.solution_id.in_(solution_ids))
            )
        )
        .scalars()
        .all()
    )
    apps_by_solution: dict[UUID, list[Application]] = {
        solution_id: [] for solution_id in solution_ids
    }
    for app in apps:
        if app.solution_id is not None:
            apps_by_solution.setdefault(app.solution_id, []).append(app)
    current_sdk = await load_current_sdk_metadata()
    return {
        row.id: _solution_sdk_status_from_apps(
            solution_id=row.id,
            solution_status=row.status,
            apps=apps_by_solution.get(row.id, []),
            current_sdk=current_sdk,
        )[0]
        for row in rows
    }


@router.get("/git-sources", response_model=SolutionGitSources)
async def available_git_sources(ctx: Context, user: CurrentActiveUser, organization_id: str | None = None) -> SolutionGitSources:
    caller = await load_caller(ctx.db, user)
    scope = original_organization(caller) if organization_id is None else await _resolve_workspace_scope_org(ctx.db, organization_id)
    await authorize_scope(ctx.db, user, scope, "solutions.readwrite")
    return SolutionGitSources(sources=await list_sources(ctx.db, scope))


@router.get("/git-references", response_model=SolutionGitReferences)
async def available_git_references(
    repository_url: str,
    ctx: Context,
    user: CurrentActiveUser,
    source_id: UUID | None = None,
    organization_id: str | None = None,
) -> SolutionGitReferences:
    """List public or explicitly allowlisted Solution checkout references."""
    scope = original_organization(await load_caller(ctx.db, user)) if organization_id is None else await _resolve_workspace_scope_org(ctx.db, organization_id)
    await authorize_scope(ctx.db, user, scope, "solutions.readwrite")
    return await list_repository_references(ctx.db, source_id, scope, repository_url)


@router.get("", response_model=SolutionsList, summary="List Solution installs (admin only)", **operation_route("solutions.list"))
async def list_solutions(ctx: Context, user: CurrentActiveUser) -> SolutionsList:
    caller = await load_caller(ctx.db, user)
    predicates = [
        condition for condition in (
            user_reach(caller).where(SolutionORM.organization_id),
            permitted_organizations(caller, "solutions.read").where(SolutionORM.organization_id),
        ) if condition is not None
    ]
    rows = (
        (
            await ctx.db.execute(
                select(SolutionORM)
                .where(*predicates)
                .options(
                    defer(SolutionORM.logo_data),
                    defer(SolutionORM.logo_thumbnail_data),
                )
                .order_by(SolutionORM.slug)
            )
        )
        .scalars()
        .all()
    )
    ids = [row.id for row in rows]
    counts = await _solution_entity_counts(ctx, ids)
    sdk_statuses = await _solution_sdk_statuses_for_rows(ctx, rows)
    return SolutionsList(
        solutions=[
            _solution_to_public(
                row,
                entity_counts=counts.get(row.id, SolutionEntityCounts()),
                sdk_status=sdk_statuses.get(row.id),
            )
            for row in rows
        ]
    )


def _solution_to_public(
    row: SolutionORM,
    *,
    entity_counts: SolutionEntityCounts | None = None,
    sdk_status: SolutionSdkStatus | None = None,
) -> SolutionDTO:
    sdk_status = sdk_status or _default_solution_sdk_status(row.id)
    update_payload: dict[str, object] = {
        "sdk_status": sdk_status.sdk_status,
        "sdk_actionable_count": sdk_status.actionable_count,
        "logo_url": _entity_logo_url("solutions", row.id, row.logo_thumbnail_version),
        "logo_version": _entity_logo_version(row.logo_thumbnail_version),
    }
    if entity_counts is not None:
        update_payload["entity_counts"] = entity_counts
    return SolutionDTO.model_validate(row).model_copy(update=update_payload)


async def _solution_deploy_in_progress(ctx: Context, solution_id: UUID) -> bool:
    return (
        await ctx.db.execute(
            select(PlatformJob.id)
            .where(
                PlatformJob.resource_lock_key == f"solution:{solution_id}",
                PlatformJob.status.in_(ACTIVE_PLATFORM_JOB_STATUSES),
            )
            .limit(1)
        )
    ).scalar_one_or_none() is not None


async def _any_solution_deploy_in_progress(
    ctx: Context, solution_ids: list[UUID]
) -> bool:
    if not solution_ids:
        return False
    return (
        await ctx.db.execute(
            select(PlatformJob.id)
            .where(
                PlatformJob.resource_lock_key.in_(
                    [f"solution:{solution_id}" for solution_id in solution_ids]
                ),
                PlatformJob.status.in_(ACTIVE_PLATFORM_JOB_STATUSES),
            )
            .limit(1)
        )
    ).scalar_one_or_none() is not None


async def _solution_sdk_status(
    ctx: Context, solution_id: UUID
) -> tuple[SolutionSdkStatus, list[Application]]:
    row = await ctx.db.get(SolutionORM, solution_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found"
        )
    apps = (
        await ctx.db.execute(
            select(Application).where(Application.solution_id == solution_id)
        )
    ).scalars().all()
    current_sdk = await load_current_sdk_metadata()
    return _solution_sdk_status_from_apps(
        solution_id=solution_id,
        solution_status=row.status,
        apps=list(apps),
        current_sdk=current_sdk,
    )


@router.get(
    "/{solution_id}/sdk/status",
    response_model=SolutionSdkStatus,
    summary="Get Solution App SDK status",
)
async def get_solution_sdk_status(
    solution_id: UUID, ctx: Context, user: CurrentActiveUser
) -> SolutionSdkStatus:
    await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    status_response, _ = await _solution_sdk_status(ctx, solution_id)
    return status_response


@router.post(
    "/sdk/update",
    response_model=SolutionSdkUpdateBatchResponse,
    summary="Enqueue SDK updates for Apps in selected Solutions",
)
async def batch_update_solution_app_sdks(
    data: SolutionSdkUpdateBatchRequest, ctx: Context, user: CurrentActiveUser
) -> SolutionSdkUpdateBatchResponse:
    solution_ids = data.solution_ids
    for solution_id in solution_ids:
        await authorize_solution(ctx.db, user, solution_id, "solutions.readwrite")
    rows = (
        (
            await ctx.db.execute(
                select(SolutionORM).where(SolutionORM.id.in_(solution_ids))
            )
        )
        .scalars()
        .all()
    )
    found_ids = {row.id for row in rows}
    missing_ids = [
        solution_id for solution_id in solution_ids if solution_id not in found_ids
    ]
    if missing_ids:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Solution not found: {missing_ids[0]}",
        )
    if await _any_solution_deploy_in_progress(ctx, solution_ids):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A Solution deployment is already in progress.",
        )

    apps = (
        (
            await ctx.db.execute(
                select(Application).where(Application.solution_id.in_(solution_ids))
            )
        )
        .scalars()
        .all()
    )
    solutions_by_id = {row.id: row for row in rows}
    current_sdk = await load_current_sdk_metadata()
    from src.routers.applications import (
        _accepted_item,
        _enqueue_sdk_update_for_application,
        _sdk_update_action_skip_reason,
    )

    accepted: list[SolutionSdkUpdateAccepted] = []
    skipped: list[ApplicationSdkUpdateSkipped] = []
    jobs = []
    for app in apps:
        solution = solutions_by_id.get(app.solution_id) if app.solution_id else None
        assert solution is not None
        reason = (
            "not_applicable"
            if solution.status != "active"
            else _sdk_update_action_skip_reason(app, current_sdk=current_sdk)
        )
        if reason is not None:
            skipped.append(
                ApplicationSdkUpdateSkipped(
                    application_id=app.id,
                    reason=reason,
                )
            )
            continue
        job_accepted, job = await _enqueue_sdk_update_for_application(
            ctx=ctx,
            user=user,
            application=app,
        )
        accepted.append(
            SolutionSdkUpdateAccepted(
                **_accepted_item(app.id, job_accepted).model_dump(),
                solution_id=solution.id,
            )
        )
        jobs.append(job)

    await ctx.db.commit()
    for job in jobs:
        await ctx.db.refresh(job)
        await publish_platform_job_update(job)
    return SolutionSdkUpdateBatchResponse(accepted=accepted, skipped=skipped)


@router.post(
    "/{solution_id}/sdk/update",
    response_model=SolutionSdkUpdateResponse,
    summary="Enqueue SDK updates for Solution Apps",
)
async def update_solution_app_sdks(
    solution_id: UUID, ctx: Context, user: CurrentActiveUser
) -> SolutionSdkUpdateResponse:
    await authorize_solution(ctx.db, user, solution_id, "solutions.readwrite")
    if await _solution_deploy_in_progress(ctx, solution_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A Solution deployment is already in progress.",
        )
    _status_response, actionable_apps = await _solution_sdk_status(ctx, solution_id)
    from src.routers.applications import (
        _accepted_item,
        _enqueue_sdk_update_for_application,
    )

    accepted = []
    jobs = []
    for app in actionable_apps:
        job_accepted, job = await _enqueue_sdk_update_for_application(
            ctx=ctx,
            user=user,
            application=app,
        )
        accepted.append(_accepted_item(app.id, job_accepted))
        jobs.append(job)
    await ctx.db.commit()
    for job in jobs:
        await ctx.db.refresh(job)
        await publish_platform_job_update(job)
    return SolutionSdkUpdateResponse(
        solution_id=solution_id,
        accepted=accepted,
        skipped=[],
    )


@router.get("/{solution_id}", response_model=SolutionDTO, summary="Get a Solution install (admin only)", **operation_route("solutions.get"))
async def get_solution(solution_id: UUID, ctx: Context, user: CurrentActiveUser) -> SolutionDTO:
    await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    row = await ctx.db.get(SolutionORM, solution_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")
    entity_counts = await _solution_entity_counts(ctx, [row.id])
    sdk_statuses = await _solution_sdk_statuses_for_rows(ctx, [row])
    sdk_status = sdk_statuses.get(row.id)
    return _solution_to_public(
        row,
        entity_counts=entity_counts.get(row.id, SolutionEntityCounts()),
        sdk_status=sdk_status,
    )


@router.get(
    "/{solution_id}/logo",
    summary="Get Solution icon",
    responses={
        200: {
            "content": {
                "image/webp": {},
                "image/png": {},
                "image/jpeg": {},
                "image/svg+xml": {},
            }
        },
        404: {"description": "No icon set"},
    },
)
async def get_solution_logo(
    solution_id: UUID, ctx: Context, user: CurrentActiveUser
) -> Response:
    """The solution-level icon (bifrost.solution.yaml ``logo:``), shown on the
    /solutions catalog cards. Bytes only — mirrors the application logo
    endpoint."""
    await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    row = await ctx.db.get(SolutionORM, solution_id)
    if row is None or not row.logo_data:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Icon not set")
    thumbnail_ready = bool(row.logo_thumbnail_data and row.logo_thumbnail_version)
    headers = (
        {
            "Cache-Control": "private, max-age=31536000, immutable",
            "ETag": f'"{row.logo_thumbnail_version}"',
        }
        if thumbnail_ready
        else {"Cache-Control": "no-store"}
    )
    return Response(
        content=row.logo_thumbnail_data or row.logo_data,
        media_type=(
            row.logo_thumbnail_content_type
            or row.logo_content_type
            or "application/octet-stream"
        ),
        headers=headers,
    )


@router.get(
    "/{solution_id}/readme",
    response_model=SolutionReadme,
    summary="Get an install's README markdown (admin only)",
)
async def get_solution_readme(
    solution_id: UUID, ctx: Context, user: CurrentActiveUser
) -> SolutionReadme:
    """The install's long-form README markdown (repo-sourced on deploy, or
    edited directly via PUT). ``null`` when none is set."""
    await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    row = await ctx.db.get(SolutionORM, solution_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")
    return SolutionReadme(readme=row.readme)


@router.put(
    "/{solution_id}/readme",
    response_model=SolutionReadme,
    summary="Set an install's README markdown (admin only)",
)
async def put_solution_readme(
    solution_id: UUID,
    body: SolutionReadmeUpdate,
    ctx: Context,
    user: CurrentActiveUser,
) -> SolutionReadme:
    """Full-replace the install's README markdown (``readme=null`` clears it).

    Normally README is repo-sourced (deploy reads README.md), but the UI can
    edit it directly here on a **disconnected** install. For a git-connected
    install the next auto-pull would clobber any hand edit, so editing the
    README here is refused (409) — the repo owns it. The UI hides the edit
    affordance for connected installs to match."""
    await authorize_solution(ctx.db, user, solution_id, "solutions.readwrite")
    row = await ctx.db.get(SolutionORM, solution_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")
    if row.git_connected:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This install is git-connected — its README is owned by the "
                "repository and is refreshed on every pull. Edit README.md in "
                "the repo, or disconnect the install to annotate it here."
            ),
        )
    row.readme = body.readme
    await ctx.db.commit()
    return SolutionReadme(readme=row.readme)


@router.get(
    "/{solution_id}/setup",
    response_model=SolutionSetupStatus,
    summary="Required-config setup status (admin only)",
)
async def solution_setup(
    solution_id: UUID, ctx: Context, user: CurrentActiveUser
) -> SolutionSetupStatus:
    """Return all config declarations for the install paired with whether each
    has a matching Config value in the install's org scope.  ``setup_complete``
    is True only when every required declaration is satisfied."""
    await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    from src.services.solutions.setup_status import compute_setup_status

    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")
    return await compute_setup_status(ctx.db, sol)


@router.post(
    "/{solution_id}/export",
    summary="Download the install's workspace zip (admin only)",
    responses={
        200: {"content": {"application/zip": {}}},
        404: {"description": "Install not found, or it predates export support"},
    },
**operation_route("solutions.export"))
async def export_solution(
    solution_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    mode: str = "shareable",
    include_values: bool | None = None,
    include_files: bool | None = None,
    include_data: bool = False,
    password: Annotated[str | None, Body(embed=True)] = None,
) -> Response:
    """Rebuild the install's workspace bundle LIVE from the entities it
    currently owns, so the export always reflects present ownership (not the
    last capture/deploy). Directly re-installable via the zip-install path.

    This is a POST (not GET) specifically so the full-backup ``password`` rides
    in the request BODY rather than the URL query string — a query-string secret
    leaks into access logs, proxies, and browser history. ``mode`` and the
    backup-content flags stay in the query (they are not sensitive).

    ``mode=shareable`` (default): portable export, no runtime values.
    ``mode=full``: backup export. ``include_values`` controls config/secret
    values, ``include_files`` controls Solution-owned file payloads, and
    ``include_data`` controls table row data. A password is required whenever a
    backup payload is requested.
    """
    caller = await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    if mode not in ("shareable", "full"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="mode must be 'shareable' or 'full'",
        )

    include_values_flag = mode == "full" if include_values is None else include_values
    # Back-compat: old callers only had include_data; keep that as "include
    # all large runtime data" unless include_files is sent explicitly.
    include_files_flag = include_data if include_files is None else include_files
    wants_backup_payload = include_values_flag or include_files_flag or include_data
    if include_values_flag:
        sol = await ctx.db.get(SolutionORM, solution_id)
        assert sol is not None
        require_permission(caller, "secrets.read", sol.organization_id)

    if mode == "shareable" and wants_backup_payload:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="backup content options require mode=full",
        )
    if mode == "full" and wants_backup_payload and not password:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="backup export requires a password",
        )

    from src.services.solutions.capture import SolutionCaptureService
    from src.services.solutions.export import (
        add_live_content_to_workspace_zip_file,
        build_workspace_zip_for_export,
        copy_workspace_zip_with_readme,
    )
    from src.services.solutions.source_artifact import SolutionSourceArtifactStorage

    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    artifact = SolutionSourceArtifactStorage(solution_id)
    filename = _safe_zip_filename(f"{sol.slug}-{sol.version or 'unversioned'}.zip")
    tmp = tempfile.NamedTemporaryFile(
        prefix="bifrost-solution-export-",
        suffix=".zip",
        delete=False,
    )
    out_path = Path(tmp.name)
    tmp.close()
    source_path: Path | None = None
    try:
        stored_source_path = tempfile.NamedTemporaryFile(
            prefix="bifrost-solution-source-",
            suffix=".zip",
            delete=False,
        )
        source_path = Path(stored_source_path.name)
        stored_source_path.close()
        has_stored_source = await artifact.copy_to_path(source_path)
        if has_stored_source and mode == "shareable":
            await asyncio.to_thread(copy_workspace_zip_with_readme, source_path, out_path, sol.readme)
        else:
            bundle = await SolutionCaptureService(ctx.db).bundle_for(
                sol,
                include_imports=True,
                include_values=include_values_flag,
                include_data=include_data,
                include_files=include_files_flag,
            )
            if has_stored_source:
                await add_live_content_to_workspace_zip_file(
                    source_path,
                    bundle,
                    ctx.db,
                    out_path,
                    password=password or "",
                )
            else:
                await build_workspace_zip_for_export(
                    bundle,
                    ctx.db,
                    out_path,
                    password=password if wants_backup_payload else None,
                )
        _cleanup_file(source_path)
        # Commit the SolutionConnectionSchema rows that _connection_entries
        # upserts as a side-effect of a fresh _repo/ scan, so a commit failure
        # surfaces here (and the export temp files are cleaned up) rather
        # than after the archive has been built. Every other mutating
        # endpoint in this router commits explicitly; match that.
        await ctx.db.commit()
    except Exception:
        _cleanup_file(out_path)
        if source_path is not None:
            _cleanup_file(source_path)
        raise
    return FileResponse(
        out_path,
        media_type="application/zip",
        filename=filename,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        background=BackgroundTask(_cleanup_file, out_path),
    )


@router.post(
    "/{solution_id}/export-jobs",
    response_model=SolutionExportJobPublic,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a durable Solution backup export job (admin only)",
)
async def create_solution_export_job(
    solution_id: UUID,
    body: SolutionExportJobCreate,
    ctx: Context,
    user: CurrentActiveUser,
) -> SolutionExportJobPublic:
    """Create a scheduler-owned backup export job without building the zip."""
    caller = await authorize_solution(ctx.db, user, solution_id, "solutions.readwrite")
    from src.models.contracts.notifications import (
        NotificationCategory,
        NotificationCreate,
    )
    from src.services.notification_service import get_notification_service

    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    try:
        if body.options.include_secrets:
            require_permission(caller, "secrets.read", sol.organization_id)
        created = await create_export_job(ctx.db, sol, original_user_id(caller), body.options)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    try:
        notification = await get_notification_service().create_notification(
            str(original_user_id(caller)),
            NotificationCreate(
                category=NotificationCategory.SYSTEM,
                title="Backup queued",
                description="Solution backup export is queued.",
                percent=0,
                metadata={
                    "solution_id": str(solution_id),
                    "job_id": str(created.id),
                    "action": "download_solution_export",
                    "action_label": "Download",
                },
            ),
        )
    except Exception as exc:  # noqa: BLE001 - Redis/notification outage
        await ctx.db.rollback()
        logger.exception("Failed to create Solution export notification")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Failed to create export notification",
        ) from exc

    row = await ctx.db.get(SolutionExportJob, created.id)
    if row is None:
        await ctx.db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Export job was not persisted",
        )
    row.notification_id = UUID(notification.id)
    platform_job, _ = await enqueue_platform_job(
        ctx.db,
        SOLUTION_EXPORT_DEFINITION,
        SolutionExportPayload(export_job_id=row.id),
        dedupe_key=str(row.id),
        resource_lock_key=f"solution:{solution_id}",
        priority=100,
        organization_id=sol.organization_id,
        requested_by_user_id=original_user_id(caller),
        requested_by_email=user.email,
        requested_by_name=user.name or user.email or "Unknown",
        resource_type="solution_export",
        resource_id=str(row.id),
        title=f"Exporting {sol.name}",
        action_url=f"/solutions/{solution_id}",
        memory_profile_key=build_resource_memory_profile_key(
            SOLUTION_EXPORT_DEFINITION.job_type, solution_id
        ),
    )
    await ctx.db.commit()
    await ctx.db.refresh(row)
    await publish_platform_job_update(platform_job)
    return public_job(row)


@router.get(
    "/{solution_id}/export-jobs",
    response_model=SolutionExportJobsList,
    summary="List durable Solution backup export jobs (admin only)",
)
async def get_solution_export_jobs(
    solution_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
) -> SolutionExportJobsList:
    caller = await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")
    return SolutionExportJobsList(jobs=await list_export_jobs(ctx.db, solution_id, caller=caller))


@router.get(
    "/export-jobs/{job_id}",
    response_model=SolutionExportJobPublic,
    summary="Get a durable Solution backup export job (admin only)",
)
async def get_solution_export_job(
    job_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
) -> SolutionExportJobPublic:
    row = await ctx.db.get(SolutionExportJob, job_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export job not found")
    await _authorize_export_job(ctx.db, user, row)
    await authorize_scope(ctx.db, user, row.organization_id, "solutions.read")
    return public_job(row)


async def _authorize_export_job(db: AsyncSession, user: UserPrincipal, row: SolutionExportJob) -> None:
    from src.services.platform_job_access import PlatformJobAccessDenied, require_platform_job_access

    caller = await load_caller(db, user)
    canonical = await db.scalar(select(PlatformJob).where(
        PlatformJob.job_type == "solution.export",
        PlatformJob.resource_type == "solution_export",
        PlatformJob.resource_id == str(row.id),
    ))
    if canonical is None:
        raise HTTPException(404, "Export job not found")
    try:
        require_platform_job_access(caller, canonical)
    except PlatformJobAccessDenied as exc:
        raise HTTPException(404, "Export job not found") from exc


async def _downloadable_export_job(db: AsyncSession, job_id: UUID, user: UserPrincipal) -> SolutionExportJob:
    row = await db.get(SolutionExportJob, job_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Export job not found")
    await _authorize_export_job(db, user, row)
    caller = await authorize_scope(db, user, row.organization_id, "solutions.read")
    if row.contains_secrets:
        require_permission(caller, "secrets.read", row.organization_id)
    if (
        row.status != "completed"
        or not row.artifact_storage_key
        or public_job(row).download_url is None
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Export job is not downloadable",
        )
    return row


@router.post(
    "/export-jobs/{job_id}/download-link",
    response_model=SolutionExportDownloadLink,
    summary="Create a direct backup download link (admin only)",
)
async def create_solution_export_download_link(
    job_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    response: Response,
) -> SolutionExportDownloadLink:
    from src.services.file_storage import FileStorageService

    row = await _downloadable_export_job(ctx.db, job_id, user)
    # The shared guard requires a storage key and a future artifact expiry.
    assert row.artifact_storage_key is not None
    assert row.expires_at is not None
    expiry = row.expires_at
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    expires_in = min(600, int((expiry - datetime.now(timezone.utc)).total_seconds()))
    if expires_in < 1:
        raise HTTPException(status_code=409, detail="Export job is not downloadable")
    filename = _safe_zip_filename(row.artifact_filename or f"solution-export-{row.id}.zip")
    url = await FileStorageService(ctx.db).generate_presigned_download_url(
        row.artifact_storage_key,
        expires_in=expires_in,
        response_content_type="application/zip",
        response_content_disposition=f'attachment; filename="{filename}"',
    )
    response.headers["Cache-Control"] = "no-store"
    return SolutionExportDownloadLink(url=url, filename=filename, expires_in=expires_in)


@router.get(
    "/export-jobs/{job_id}/download",
    summary="Download a completed durable Solution backup export artifact (admin only)",
    responses={
        200: {"content": {"application/zip": {}}},
        404: {"description": "Export job not found"},
        409: {"description": "Export job is not downloadable"},
    },
)
async def download_solution_export_job(
    job_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
) -> StreamingResponse:
    from src.services.file_storage import FileStorageService

    row = await _downloadable_export_job(ctx.db, job_id, user)
    assert row.artifact_storage_key is not None
    filename = _safe_zip_filename(row.artifact_filename or f"solution-export-{row.id}.zip")
    return StreamingResponse(
        FileStorageService(ctx.db).iter_raw_s3_chunks(row.artifact_storage_key),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/{solution_id}/entities",
    response_model=SolutionEntities,
    summary="Get an install + everything it owns (admin only)",
)
async def get_solution_entities(
    solution_id: UUID, ctx: Context, user: CurrentActiveUser
) -> SolutionEntities:
    """One call for the detail UI: the install, all owned entities, and each
    config declaration paired with whether a value is set in the install's scope
    (plus the derived required-but-unset key list)."""
    await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    from src.services.solution_files import enumerate_solution_files

    workflows = await _workflow_summaries(ctx, Workflow.solution_id == solution_id)
    apps = await _app_summaries(ctx, Application.solution_id == solution_id)
    forms = await _form_summaries(ctx, Form.solution_id == solution_id)
    agents = await _agent_summaries(ctx, Agent.solution_id == solution_id)
    claims = await _claim_summaries(ctx, CustomClaim.solution_id == solution_id)
    tables = await _table_summaries(ctx, Table.solution_id == solution_id)
    file_entries = await enumerate_solution_files(ctx.db, solution_id)
    files = [
        SolutionFileSummary(location=f.location, path=f.path, size=f.size)
        for f in file_entries
    ]

    decls = (
        await ctx.db.execute(
            select(SolutionConfigSchema)
            .where(SolutionConfigSchema.solution_id == solution_id)
            .order_by(SolutionConfigSchema.position)
        )
    ).scalars().all()

    # A declaration is "satisfied" when an instance Config row exists for the
    # install's org scope (NULL org for a global install) with the same key.
    if sol.organization_id is not None:
        set_keys_q = select(Config.key).where(Config.organization_id == sol.organization_id)
    else:
        set_keys_q = select(Config.key).where(Config.organization_id.is_(None))
    set_keys = set((await ctx.db.execute(set_keys_q)).scalars().all())

    configs = [
        SolutionConfigStatus(
            id=d.id,
            key=d.key,
            type=d.type,
            required=d.required,
            description=d.description,
            value_set=d.key in set_keys,
        )
        for d in decls
    ]
    required_unset = [d.key for d in decls if d.required and d.key not in set_keys]

    entity_counts = await _solution_entity_counts(ctx, [sol.id])

    return SolutionEntities(
        solution=_solution_to_public(
            sol,
            entity_counts=entity_counts.get(sol.id, SolutionEntityCounts()),
        ),
        workflows=workflows,
        apps=apps,
        forms=forms,
        agents=agents,
        claims=claims,
        tables=tables,
        files=files,
        configs=configs,
        required_configs_unset=required_unset,
    )


def _enum_to_str(value: object) -> str | None:
    if value is None:
        return None
    return str(getattr(value, "value", value))


def _entity_logo_url(
    entity_type: str, entity_id: UUID, version: str | None
) -> str | None:
    if not is_logo_thumbnail_version(version):
        return None
    return f"/api/{entity_type}/{entity_id}/logo?v={version}"


def _entity_logo_version(version: str | None) -> str | None:
    return version if is_logo_thumbnail_version(version) else None


async def _access_details_by_entity(
    ctx: Context,
    junction: type,
    fk_col: str,
    entity_ids: list[UUID],
) -> dict[UUID, tuple[list[UUID], list[str], list[SolutionAccessUserSummary]]]:
    """Return role bindings and their direct and inherited holders."""
    if not entity_ids:
        return {}

    entity_col = getattr(junction, fk_col)
    rows = (
        await ctx.db.execute(
            select(
                entity_col,
                Role.id,
                Role.name,
            )
            .join(Role, getattr(junction, "role_id") == Role.id)
            .where(entity_col.in_(entity_ids))
            .order_by(Role.name)
        )
    ).all()

    role_ids_by_entity: dict[UUID, list[UUID]] = {}
    role_names_by_entity: dict[UUID, list[str]] = {}
    all_role_ids: set[UUID] = set()
    for entity_id, role_id, role_name in rows:
        role_ids_by_entity.setdefault(entity_id, [])
        role_names_by_entity.setdefault(entity_id, [])
        if role_id not in role_ids_by_entity[entity_id]:
            role_ids_by_entity[entity_id].append(role_id)
            role_names_by_entity[entity_id].append(role_name)
            all_role_ids.add(role_id)

    holders = await effective_role_holders(ctx.db, all_role_ids)
    holder_ids = set().union(*holders.values())
    user_rows = (
        (await ctx.db.execute(select(User).where(User.id.in_(holder_ids)))).scalars().all()
        if holder_ids
        else []
    )
    users_by_id = {user.id: user for user in user_rows}

    users_by_entity: dict[UUID, list[SolutionAccessUserSummary]] = {}
    for entity_id, role_ids in role_ids_by_entity.items():
        seen: set[UUID] = set()
        users: list[SolutionAccessUserSummary] = []
        for role_id in role_ids:
            for user_id in sorted(
                holders.get(role_id, ()),
                key=lambda holder_id: (users_by_id[holder_id].email, str(holder_id)),
            ):
                if user_id in seen:
                    continue
                seen.add(user_id)
                user = users_by_id[user_id]
                users.append(SolutionAccessUserSummary(
                    id=user.id,
                    name=user.name,
                    email=user.email,
                ))
        users_by_entity[entity_id] = users

    return {
        entity_id: (
            role_ids_by_entity.get(entity_id, []),
            role_names_by_entity.get(entity_id, []),
            users_by_entity.get(entity_id, []),
        )
        for entity_id in entity_ids
    }


async def _workflow_summaries(ctx: Context, *where) -> list[SolutionEntitySummary]:
    rows = (await ctx.db.execute(select(Workflow).where(*where).order_by(Workflow.name))).scalars().all()
    access = await _access_details_by_entity(
        ctx, WorkflowRole, "workflow_id", [row.id for row in rows],
    )
    summaries: list[SolutionEntitySummary] = []
    for row in rows:
        role_ids, role_names, access_users = access.get(row.id, ([], [], []))
        summaries.append(
            SolutionEntitySummary(
                id=row.id,
                name=row.name,
                description=row.description,
                organization_id=row.organization_id,
                path=row.path,
                function_name=row.function_name,
                type=row.type,
                category=row.category,
                access_level=row.access_level,
                is_active=row.is_active,
                created_at=row.created_at,
                role_ids=role_ids,
                role_names=role_names,
                access_users=access_users,
            )
        )
    return summaries


async def _app_summaries(ctx: Context, *where) -> list[SolutionEntitySummary]:
    rows = (
        await ctx.db.execute(
            select(Application)
            .options(
                defer(Application.logo_data),
                defer(Application.logo_thumbnail_data),
            )
            .where(*where)
            .order_by(Application.name)
        )
    ).scalars().all()
    access = await _access_details_by_entity(
        ctx, AppRole, "app_id", [row.id for row in rows],
    )
    summaries: list[SolutionEntitySummary] = []
    for row in rows:
        role_ids, role_names, access_users = access.get(row.id, ([], [], []))
        summaries.append(
            SolutionEntitySummary(
                id=row.id,
                name=row.name,
                description=row.description,
                organization_id=row.organization_id,
                slug=row.slug,
                path=row.repo_path,
                access_level=row.access_level,
                app_model=row.app_model,
                logo=None,
                logo_url=_entity_logo_url(
                    "applications", row.id, row.logo_thumbnail_version
                ),
                logo_version=_entity_logo_version(row.logo_thumbnail_version),
                created_at=row.created_at,
                role_ids=role_ids,
                role_names=role_names,
                access_users=access_users,
            )
        )
    return summaries


async def _form_summaries(ctx: Context, *where) -> list[SolutionEntitySummary]:
    rows = (await ctx.db.execute(select(Form).where(*where).order_by(Form.name))).scalars().all()
    access = await _access_details_by_entity(
        ctx, FormRole, "form_id", [row.id for row in rows],
    )
    summaries: list[SolutionEntitySummary] = []
    for row in rows:
        role_ids, role_names, access_users = access.get(row.id, ([], [], []))
        summaries.append(
            SolutionEntitySummary(
                id=row.id,
                name=row.name,
                description=row.description,
                organization_id=row.organization_id,
                access_level=_enum_to_str(row.access_level),
                is_active=row.is_active,
                path=row.workflow_path,
                function_name=row.workflow_function_name,
                created_at=row.created_at,
                role_ids=role_ids,
                role_names=role_names,
                access_users=access_users,
            )
        )
    return summaries


async def _agent_summaries(ctx: Context, *where) -> list[SolutionEntitySummary]:
    rows = (
        await ctx.db.execute(
            select(Agent)
            .options(
                defer(Agent.logo_data),
                defer(Agent.logo_thumbnail_data),
            )
            .where(*where)
            .order_by(Agent.name)
        )
    ).scalars().all()
    access = await _access_details_by_entity(
        ctx, AgentRole, "agent_id", [row.id for row in rows],
    )
    summaries: list[SolutionEntitySummary] = []
    for row in rows:
        role_ids, role_names, access_users = access.get(row.id, ([], [], []))
        summaries.append(
            SolutionEntitySummary(
                id=row.id,
                name=row.name,
                description=row.description,
                organization_id=row.organization_id,
                access_level=_enum_to_str(row.access_level),
                is_active=row.is_active,
                logo=None,
                logo_url=_entity_logo_url(
                    "agents", row.id, row.logo_thumbnail_version
                ),
                logo_version=_entity_logo_version(row.logo_thumbnail_version),
                created_at=row.created_at,
                role_ids=role_ids,
                role_names=role_names,
                access_users=access_users,
            )
        )
    return summaries


async def _table_summaries(ctx: Context, *where) -> list[SolutionEntitySummary]:
    rows = (await ctx.db.execute(select(Table).where(*where).order_by(Table.name))).scalars().all()
    return [
        SolutionEntitySummary(
            id=row.id,
            name=row.name,
            description=row.description,
            organization_id=row.organization_id,
            created_at=row.created_at,
        )
        for row in rows
    ]


async def _claim_summaries(ctx: Context, *where) -> list[SolutionEntitySummary]:
    rows = (await ctx.db.execute(select(CustomClaim).where(*where).order_by(CustomClaim.name))).scalars().all()
    return [
        SolutionEntitySummary(
            id=row.id,
            name=row.name,
            description=row.description,
            organization_id=row.organization_id,
            type=row.type,
            source_table=row.query.get("table") if isinstance(row.query, dict) else None,
            select=row.query.get("select") if isinstance(row.query, dict) else None,
            created_at=row.created_at,
        )
        for row in rows
    ]


def _same_scope(model: type, org_id: UUID | None):
    if org_id is None:
        return model.organization_id.is_(None)  # type: ignore[attr-defined]
    return model.organization_id == org_id  # type: ignore[attr-defined]


@router.get(
    "/{solution_id}/capture/candidates",
    response_model=SolutionCaptureCandidates,
    summary="List loose same-scope entities capturable by an install (admin only)",
)
async def get_solution_capture_candidates(
    solution_id: UUID, ctx: Context, user: CurrentActiveUser
) -> SolutionCaptureCandidates:
    await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    config_rows = (
        await ctx.db.execute(
            select(Config).where(
                _same_scope(Config, sol.organization_id),
                Config.integration_id.is_(None),
                Config.config_schema_id.is_(None),
            ).order_by(Config.key)
        )
    ).scalars().all()

    existing_config_keys = set(
        (
            await ctx.db.execute(
                select(SolutionConfigSchema.key).where(SolutionConfigSchema.solution_id == solution_id)
            )
        ).scalars().all()
    )

    return SolutionCaptureCandidates(
        workflows=await _workflow_summaries(ctx, Workflow.solution_id.is_(None), _same_scope(Workflow, sol.organization_id)),
        apps=await _app_summaries(ctx, Application.solution_id.is_(None), _same_scope(Application, sol.organization_id)),
        forms=await _form_summaries(ctx, Form.solution_id.is_(None), _same_scope(Form, sol.organization_id)),
        agents=await _agent_summaries(ctx, Agent.solution_id.is_(None), _same_scope(Agent, sol.organization_id)),
        claims=await _claim_summaries(ctx, CustomClaim.solution_id.is_(None), _same_scope(CustomClaim, sol.organization_id)),
        tables=await _table_summaries(ctx, Table.solution_id.is_(None), _same_scope(Table, sol.organization_id)),
        configs=[
            SolutionConfigStatus(
                id=row.id,
                key=row.key,
                type=_enum_to_str(row.config_type) or "string",
                required=False,
                description=row.description,
                value_set=True,
            )
            for row in config_rows
            if row.key not in existing_config_keys
        ],
    )


@router.post(
    "/{solution_id}/capture/preview",
    response_model=SolutionDependencyPreview,
    summary="Preview what a capture selection pulls in + outside references (admin only)",
)
async def preview_solution_capture(
    solution_id: UUID,
    body: SolutionDependencyPreviewRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> SolutionDependencyPreview:
    """Dependency preview for a capture selection (§3.2/§3.3).

    Returns the forward dependency closure the selection drags in (beyond what's
    already selected) and reverse-reference warnings (loose entities outside the
    selection that point at something inside it). The preview is the guard:
    everything is deselectable in the UI; nothing is silently blocked. The scan
    is static, so computed/dynamic refs are invisible — the UI says so.
    """
    await authorize_solution(ctx.db, user, solution_id, "solutions.readwrite")
    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    from src.services.solutions.dependency_walker import SolutionDependencyWalker

    return await SolutionDependencyWalker(ctx.db).preview(
        sol,
        workflows=body.workflows,
        tables=body.tables,
        apps=body.apps,
        forms=body.forms,
        agents=body.agents,
        claims=body.claims,
        configs=body.configs,
        include_imports=body.include_imports,
    )


@router.patch(
    "/{solution_id}",
    response_model=SolutionDTO,
    summary="Update an install's local fields (admin only)",
**operation_route("solutions.update"))
async def update_solution(
    solution_id: UUID, body: SolutionUpdate, ctx: Context, user: CurrentActiveUser
) -> SolutionDTO:
    """Edit INSTALL-LOCAL fields only (name/scope/allow_outbound_access/allow_inbound_access/git fields).

    Portable content (workflows/apps/forms/agents/tables/config declarations) is
    owned by the bundle/git and is never touched here. Changing the install's
    ``organization_id`` (scope) re-stamps every owned entity's org to match —
    owned entities inherit the install's org from the deployer — done under the
    per-install write-lock so it can't race a concurrent deploy.

    DELIBERATELY NOT re-homed on scope change: config VALUES. Config values are
    instance-owned, scope-local data keyed by (org, key) — not FK-tied to the
    install — so a scope change does NOT migrate them to the new org. The
    operator re-enters the values in the new scope. (The 5 entity tables above
    ARE re-homed because they carry ``solution_id`` and are owned by the bundle.)
    """
    await authorize_solution(ctx.db, user, solution_id, "solutions.readwrite")
    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    # PATCH semantics: only fields explicitly present in the request are applied.
    # organization_id=None is a legitimate value (global scope), distinguished
    # from "not provided" via model_fields_set (exclude_unset).
    fields = body.model_dump(exclude_unset=True)
    if "organization_id" in fields:
        await authorize_scope(ctx.db, user, body.organization_id, "solutions.readwrite")
    if not fields:
        return SolutionDTO.model_validate(sol)  # nothing to do

    source_id = fields.get("git_source_id", sol.git_source_id)
    source_scope = fields.get("organization_id", sol.organization_id)
    source_url = fields.get("git_repo_url", sol.git_repo_url)
    if source_id is not None and (
        {"git_source_id", "git_repo_url", "organization_id"}.intersection(fields)
        or fields.get("git_connected") is True
    ):
        if not source_url:
            raise HTTPException(422, "Select a repository for the Solution GitHub source.")
        await resolve_credentials(ctx.db, source_id, source_scope, source_url)

    from src.services.solutions.write_lock import (
        SolutionWriteLockHeld,
        solution_write_lock,
    )

    enabling_git_connection = (
        fields.get("git_connected") is True and not sol.git_connected
    )
    if enabling_git_connection:
        required_coordinates = {"git_repo_url", "repo_subpath", "git_ref"}
        if not required_coordinates.issubset(fields):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "Connecting Git requires git_repo_url, repo_subpath, and "
                    "git_ref coordinates in the same request."
                ),
            )
        repo_url = fields["git_repo_url"]
        if not isinstance(repo_url, str) or not repo_url.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Connecting Git requires a git_repo_url.",
            )
        git_ref = fields["git_ref"]
        if isinstance(git_ref, str) and not git_ref.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="git_ref must be a branch or tag when provided.",
            )

    coordinates = {"git_source_id", "git_repo_url", "repo_subpath", "git_ref", "git_tracking", "organization_id"}
    changed = any(key in fields and fields[key] != getattr(sol, key) for key in coordinates)
    delivery_changed = changed or "git_auto_deploy" in fields or "git_connected" in fields
    connected = fields.get("git_connected", sol.git_connected)
    if not connected and delivery_changed:
        fields.update(git_auto_deploy="off", git_tracking="ref")
    elif sol.git_tracking == "latest_release" and fields.get("git_ref") and "git_tracking" not in fields:
        # Older clients can select a fixed ref but cannot consent to automatic delivery.
        fields.update(git_tracking="ref", git_auto_deploy="off")
    if fields.get("git_tracking") == "latest_release" and "git_ref" not in fields:
        fields["git_ref"] = None
    tracking = fields.get("git_tracking", sol.git_tracking)
    frequency = fields.get("git_auto_deploy", sol.git_auto_deploy)
    if delivery_changed:
        await validate_delivery(ctx.db, source_id, source_scope, source_url, tracking,
                                fields.get("git_ref", sol.git_ref), frequency, connected)
        if frequency != "off":
            caller = await authorize_scope(ctx.db, user, source_scope, "solutions.deploy")
            fields["git_auto_deploy_user_id"] = original_user_id(caller)
        else:
            fields["git_auto_deploy_user_id"] = None
        fields["git_last_checked_at"] = None
        if changed or not connected:
            fields["git_deployed_sha"] = None

    try:
        async with solution_write_lock(solution_id):
            if enabling_git_connection:
                await _lock_solution_operation(ctx.db, solution_id)
                active_deploy = (
                    await ctx.db.execute(
                        select(PlatformJob.id)
                        .where(
                            PlatformJob.job_type == "solution.deploy",
                            PlatformJob.resource_lock_key == f"solution:{solution_id}",
                            PlatformJob.status.in_(ACTIVE_PLATFORM_JOB_STATUSES),
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if active_deploy is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "A Solution deployment is already queued or running; "
                            "wait for it to finish before connecting Git."
                        ),
                    )
                if await _active_solution_sdk_update_exists(ctx.db, solution_id):
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "An App SDK update is already queued or running for this "
                            "Solution; wait for it to finish before connecting Git."
                        ),
                    )
            # Switching automation off must work even if GitHub is unavailable.
            if enabling_git_connection or (connected and delivery_changed and
                                            ((changed and tracking != "ref") or frequency != "off")):
                resolved = await resolve_tracking_ref(ctx.db, source_id, source_scope, source_url,
                                                      tracking, fields.get("git_ref", sol.git_ref))
                await _validate_solution_git_connection_source(
                    sol,
                    db=ctx.db, source_id=source_id, organization_id=source_scope,
                    repo_url=source_url.strip(),
                    repo_subpath=fields.get("repo_subpath", sol.repo_subpath),
                    git_ref=resolved,
                    tracking=tracking,
                )
            scope_changing = (
                "organization_id" in fields
                and fields["organization_id"] != sol.organization_id
            )
            new_org = fields.get("organization_id", sol.organization_id)
            if scope_changing:
                await _require_run_identities_fit(ctx.db, solution_id, new_org)
            for key, value in fields.items():
                setattr(sol, key, value)
            if scope_changing:
                # Owned entities inherit the install's org → re-stamp them all.
                for model in (Workflow, Application, Form, Agent, CustomClaim, Table):
                    await ctx.db.execute(
                        update(model)
                        .where(model.solution_id == solution_id)
                        .values(organization_id=new_org)
                    )
            await ctx.db.commit()
    except SolutionWriteLockHeld as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A write is already in progress for this install; retry shortly.",
        ) from exc
    await ctx.db.refresh(sol)
    return SolutionDTO.model_validate(sol)


async def _require_run_identities_fit(
    db: AsyncSession, solution_id: UUID, organization_id: UUID | None
) -> None:
    """Refuse a scope change that would leave a workflow on an identity that
    can't run workflows of the new organization.

    A run identity is install-local: deploy never sets or clears it, so the
    scope change is the one place it could stop fitting. The operator moves
    those workflows to a fitting identity (or back to the default) first.
    """
    from shared.identities import run_identity_allowed

    rows = (
        await db.execute(
            select(Workflow.name, Workflow.run_identity_id)
            .where(Workflow.solution_id == solution_id)
            .order_by(Workflow.id)
            # Include unbound workflows so an identity cannot be assigned
            # between validating the move and changing the workflow's scope.
            .with_for_update(of=Workflow, key_share=True)
        )
    ).all()
    identity_ids = {identity_id for _, identity_id in rows if identity_id is not None}
    if not identity_ids:
        return
    identities = {
        identity.id: identity
        for identity in await db.scalars(select(User).where(User.id.in_(identity_ids)))
    }
    unfit = [
        name
        for name, identity_id in rows
        if identity_id is not None
        and not run_identity_allowed(
            workflow_organization_id=organization_id, identity=identities[identity_id]
        )
    ]
    if unfit:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Change these workflows' run identity before moving the install: "
                + ", ".join(sorted(unfit))
            ),
        )


async def _validate_solution_git_connection_source(
    solution: SolutionORM,
    *,
    db: AsyncSession,
    source_id: UUID | None,
    organization_id: UUID | None,
    repo_url: str,
    repo_subpath: str | None,
    git_ref: str | None,
    tracking: str = "ref",
) -> None:
    """Clone and verify the Git source before making an install managed by it."""
    from src.services.solutions.git_sync import (
        NotASolutionWorkspace,
        resolve_repo_subpath,
    )
    from src.services.solutions.zip_install import _parse_workspace

    with tempfile.TemporaryDirectory(prefix="bifrost-solution-git-connect-") as tmp:
        checkout = Path(tmp)
        try:
            await clone_solution_repository(db, source_id, organization_id, repo_url, checkout, git_ref)
            verify_checkout(checkout, tracking, git_ref)
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - GitPython has varied errors
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Could not clone the configured Solution Git source.",
            ) from exc
        try:
            root = resolve_repo_subpath(checkout, repo_subpath)
        except NotASolutionWorkspace as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        descriptor = root / "bifrost.solution.yaml"
        if not descriptor.is_file():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "The configured Git source has no bifrost.solution.yaml at "
                    f"{repo_subpath or '<repo root>'}."
                ),
            )
        try:
            preview = _parse_workspace(root)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="The configured Git source is not a valid Solution workspace.",
            ) from exc
        if preview.slug != solution.slug:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    f"The configured Git source declares solution '{preview.slug}', "
                    f"not this install's '{solution.slug}'."
                ),
            )


@router.post(
    "/{solution_id}/uninstall",
    response_model=SolutionDTO,
    summary="Uninstall: flip status to inactive, data frozen in place (admin only)",
)
async def uninstall_solution(
    solution_id: UUID, ctx: Context, user: CurrentActiveUser
) -> SolutionDTO:
    """Flip the install's lifecycle status to ``inactive``.

    This is the NON-DESTRUCTIVE uninstall path. Owned entities (tables/workflows/
    forms/agents/apps) stay exactly where they are, still owned by this install
    (``solution_id`` is NOT cleared). No S3 ops. No data mutation of any kind.

    An already-inactive install returns 200 unchanged (idempotent).

    To permanently destroy an install and all of its owned data, use the hard-delete
    path: ``DELETE /{id}?confirm=<slug>``.
    """
    await authorize_solution(ctx.db, user, solution_id, "solutions.deploy")
    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")
    await ctx.db.execute(
        update(SolutionORM)
        .where(SolutionORM.id == solution_id)
        .values(status="inactive")
    )
    await ctx.db.commit()
    await ctx.db.refresh(sol)
    return SolutionDTO.model_validate(sol)


@router.get(
    "/{solution_id}/deletion-summary",
    response_model=SolutionDeletionSummary,
    summary="Preview counts of what a hard-delete would destroy (admin only)",
)
async def get_solution_deletion_summary(
    solution_id: UUID, ctx: Context, user: CurrentActiveUser
) -> SolutionDeletionSummary:
    """Return per-entity counts of what ``DELETE /{id}?confirm=<slug>`` would destroy.

    Intended for the confirmation modal: the UI fetches this, shows "you are about
    to delete N tables, M workflows, …", then requires the operator to type the
    install slug before issuing the hard-delete.
    """
    await authorize_solution(ctx.db, user, solution_id, "solutions.read")
    from src.models.orm.events import EventSource, EventSubscription
    from src.services.solution_files import enumerate_solution_files

    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    async def _count(model: type) -> int:
        result = await ctx.db.execute(
            select(func.count()).select_from(model).where(model.solution_id == solution_id)  # type: ignore[attr-defined]
        )
        return result.scalar_one()

    file_entries = await enumerate_solution_files(ctx.db, solution_id)

    # Operator-created subscriptions (solution_id IS NULL) are not owned, but
    # the hard-delete still cascades them away through the install's sources,
    # workflows, or agents. Surface them so the confirmation doesn't undercount.
    external_subs = (
        await ctx.db.execute(
            select(func.count())
            .select_from(EventSubscription)
            .where(
                EventSubscription.solution_id.is_(None),
                EventSubscription.event_source_id.in_(
                    select(EventSource.id).where(EventSource.solution_id == solution_id)
                )
                | EventSubscription.workflow_id.in_(
                    select(Workflow.id).where(Workflow.solution_id == solution_id)
                )
                | EventSubscription.agent_id.in_(
                    select(Agent.id).where(Agent.solution_id == solution_id)
                ),
            )
        )
    ).scalar_one()

    return SolutionDeletionSummary(
        solution_id=solution_id,
        files=len(file_entries),
        tables=await _count(Table),
        workflows=await _count(Workflow),
        apps=await _count(Application),
        forms=await _count(Form),
        agents=await _count(Agent),
        claims=await _count(CustomClaim),
        config_declarations=await _count(SolutionConfigSchema),
        events=await _count(EventSource) + await _count(EventSubscription),
        external_event_subscriptions=external_subs,
    )


@router.delete(
    "/{solution_id}",
    response_model=SolutionDeleteSummary,
    summary="Hard-delete an install and ALL owned data — irreversible (admin only)",
**operation_route("solutions.delete"))
async def delete_solution(
    solution_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    confirm: str = "",
) -> SolutionDeleteSummary:
    """Confirmed hard-delete: drops the Solution row and ALL owned entities.

    **This is irreversible.** Every owned row (tables, workflows, forms, agents,
    apps, claims, config declarations, events) is removed via the existing
    ``solution_id ondelete=CASCADE`` FKs when the Solution row is deleted.
    S3 bytes are swept after the DB commit: the install's own
    ``_solutions/{id}/`` manifest prefix, its source artifact, its compiled
    app dists, AND every declared-location file object (each ``file_entries``
    row's ``s3_key``, e.g. ``{location}/{id}/{path}``) — those live outside
    the ``_solutions/{id}/`` prefix and are swept individually.

    Requires ``?confirm=<slug>`` equal to the install's slug. A mismatch returns
    422 immediately — nothing is touched.

    To uninstall non-destructively (freeze data, flip status only), use:
    ``POST /{id}/uninstall``.
    """
    await authorize_solution(ctx.db, user, solution_id, "solutions.deploy")
    # Load WITHOUT eager-loading selectin child relationships.
    # If the children are loaded, the relationship's ``delete-orphan`` cascade marks
    # them in ``session.deleted`` at flush and the Solutions read-only backstop
    # rejects them (drive F3). With ``noload`` the children are never loaded, so the
    # cascade has nothing to orphan and the DB-level ``ondelete=CASCADE`` removes
    # them when the install row goes (exactly like workflows/apps). NOTE: do NOT add
    # ``passive_deletes`` to the relationship to "help" here — it breaks deploy's
    # full-replace stale-removal (``_upsert_connection_declarations`` ORM-deletes a
    # dropped declaration); ``noload`` on this query is the whole fix.
    sol = (
        await ctx.db.execute(
            select(SolutionORM)
            .where(SolutionORM.id == solution_id)
            .options(
                noload(SolutionORM.connection_schema),
                noload(SolutionORM.file_locations),
            )
        )
    ).scalar_one_or_none()
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    # Server-side confirm: the caller must echo the install's slug.
    if confirm != sol.slug:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                f"confirm mismatch: expected '{sol.slug}', got '{confirm}'. "
                "Pass ?confirm=<slug> to confirm the hard-delete."
            ),
        )

    from src.core.module_cache import invalidate_module
    from src.services.file_storage import FileStorageService
    from src.services.solution_files import enumerate_solution_files
    from src.services.solutions.app_build import SolutionAppBuilder
    from src.services.solutions.source_artifact import SolutionSourceArtifactStorage
    from src.services.solutions.storage import SolutionStorage
    from src.services.solutions.write_lock import (
        SolutionWriteLockHeld,
        solution_write_lock,
    )

    try:
        # One writer per install: hold the per-install lock across the DB delete
        # AND the S3 sweep so deletion can't interleave with a concurrent deploy.
        async with solution_write_lock(solution_id):
            # Count + collect app ids BEFORE the cascade delete — for the summary
            # and the S3 app-dist sweep (the rows are gone after the delete).
            async def _count(model: type) -> int:
                result = await ctx.db.execute(
                    select(func.count()).select_from(model).where(model.solution_id == solution_id)  # type: ignore[attr-defined]
                )
                return result.scalar_one()

            app_ids = list(
                (
                    await ctx.db.execute(
                        select(Application.id).where(
                            Application.solution_id == solution_id
                        )
                    )
                ).scalars().all()
            )

            # Enumerate S3 files BEFORE the DB delete (file_metadata rows cascade away).
            file_entries = await enumerate_solution_files(ctx.db, solution_id)

            summary = SolutionDeleteSummary(
                solution_id=solution_id,
                workflows_deleted=await _count(Workflow),
                apps_deleted=len(app_ids),
                forms_deleted=await _count(Form),
                agents_deleted=await _count(Agent),
                claims_deleted=await _count(CustomClaim),
                config_declarations_deleted=await _count(SolutionConfigSchema),
                tables_deleted=await _count(Table),
                files_swept=len(file_entries),
            )

            # Hard-delete: the existing ondelete=CASCADE FKs remove all owned rows.
            # No orphan/detach logic — this is the destructive path.
            await ctx.db.delete(sol)
            await ctx.db.commit()

            # S3 sweep only after the DB is durable (mirrors deploy's DB-then-S3).
            storage = SolutionStorage(solution_id)
            for rel in await storage.list(""):
                await storage.delete(rel)
                if rel.endswith(".py"):
                    await invalidate_module(storage._key(rel))
            await SolutionSourceArtifactStorage(solution_id).delete()
            builder = SolutionAppBuilder()
            for app_id in app_ids:
                await builder.delete_all_app_artifacts(app_id)

            # Declared-location file bytes live outside the _solutions/{id}/
            # prefix (at {location}/{id}/{path}) and are not covered by the
            # storage.list("") sweep above — clear them individually using the
            # keys captured before the DB delete. delete_raw_from_s3 is
            # idempotent, so a missing object is a no-op.
            file_storage = FileStorageService(ctx.db)
            for entry in file_entries:
                if entry.s3_key:
                    await file_storage.delete_raw_from_s3(entry.s3_key)
    except SolutionWriteLockHeld as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A write is already in progress for this install; retry shortly.",
        ) from exc
    return summary


async def _run_deploy_job(
    job_id: UUID,
    solution_id: UUID,
    zip_path: Path,
    *,
    force: bool,
    allow_connected_install: bool = False,
    delete_install_on_failure: bool = False,
    progress_callback: Callable[[str, float], Awaitable[None]] | None = None,
    timing_callback: Callable[[str, int], Awaitable[None]] | None = None,
) -> None:
    """Execute the deploy under a fresh session (background task).

    Flips the job ``running`` → ``succeeded`` / ``failed``. Deploy errors that
    were previously surfaced as HTTP status codes are captured into ``error``
    so the polling caller can inspect them (the HTTP request returned 202 long
    before this ran). The whole deploy — including the per-install write lock,
    the DB commit, and the post-commit S3 finalize — happens here so the (often
    >100s) work no longer blocks the request and times out the CLI (Task 7).

    ``allow_connected_install`` is only for a from-repo install's first deploy:
    the install row is created git-connected by the same request that enqueues
    this job, so the one-writer refusal below would deadlock creation. Manual
    deploys to connected installs stay refused (auto-pull is their only writer).

    ``delete_install_on_failure`` is also from-repo-first-deploy-only: the
    install row is brand new and has no user-visible content yet, so a failed
    first deploy should leave no trace. The delete happens in the SAME
    transaction as the job's ``failed`` status write (below) so the two are
    never observably out of sync — a poller must never see the job reported
    failed while ``GET /api/solutions`` still lists the orphan (it would also
    block an immediate retry with the same slug).
    """
    from src.core.database import get_db_context
    from src.services.solutions.zip_install import (
        UnmetDependency,
        deploy_zip_to_solution_path,
    )
    from src.services.solutions.write_lock import (
        SolutionWriteLockHeld,
        solution_write_lock,
    )

    async def _set_status(
        status_value: str,
        error: str | None = None,
        result: dict | None = None,
    ) -> bool:
        async with get_db_context() as db:
            job = await db.get(SolutionDeployJob, job_id)
            if job is None:
                return False
            if job.status in ("succeeded", "failed"):
                return False
            job.status = status_value
            job.error = error
            job.result = result
            if status_value == "failed" and delete_install_on_failure:
                job.install_id = None
                await db.flush()
                orphan = await db.get(SolutionORM, solution_id)
                if orphan is not None:
                    await db.delete(orphan)
            return True

    async def _set_phase(phase: str) -> None:
        await _set_status("running", result={"phase": phase})

    async def _report(phase: str, percent: float) -> None:
        if progress_callback is not None:
            await progress_callback(phase, percent)

    if not await _set_status("running"):
        _cleanup_file(zip_path)
        return
    deploy_result: dict | None = None

    async def _execute() -> None:
        nonlocal deploy_result
        async with get_db_context() as db:
            async with solution_write_lock(solution_id):
                solution = await db.get(SolutionORM, solution_id)
                if solution is None:
                    raise SolutionDeployConflict("Solution not found")
                if solution.git_connected and not allow_connected_install:
                    raise SolutionDeployConflict(
                        "This install became git-connected before deploy started; "
                        "deploy is disabled (auto-pull is the only writer)."
                    )
                # Unpacking and validating the bundle can outlast a database
                # idle-in-transaction timeout, so do it with no transaction open.
                await db.commit()
                await _set_phase("validating bundle and applying resources")
                await _report("Validating Solution bundle", 12)
                instrumentation = SolutionDeployInstrumentation(
                    progress_callback=progress_callback,
                    timing_callback=timing_callback,
                )
                with solution_deploy_instrumentation(instrumentation):
                    result = await deploy_zip_to_solution_path(
                        db, solution, zip_path, force=force
                    )
                await _report("Committing Solution resources", 65)
                await db.commit()
                # S3 only after the DB is durable — a failed commit changes no running
                # code (P1-c). Still inside the lock so finalize can't race another deploy.
                await _set_phase("storing source artifact and runtime files")
                await result.notify_policy_changes()
                await result.finalize_s3()
                await _report("Persisting Solution source index", 98)
                await db.commit()  # source search index rows written by finalize
                deploy_result = {
                    "solution_id": str(solution_id),
                    "workflows_upserted": result.workflows_upserted,
                    "workflows_deleted": result.workflows_deleted,
                    "tables_upserted": result.tables_upserted,
                    "tables_deleted": result.tables_deleted,
                    "apps_upserted": result.apps_upserted,
                    "apps_deleted": result.apps_deleted,
                    "forms_upserted": result.forms_upserted,
                    "forms_deleted": result.forms_deleted,
                    "agents_upserted": result.agents_upserted,
                    "agents_deleted": result.agents_deleted,
                    "claims_upserted": result.claims_upserted,
                    "claims_deleted": result.claims_deleted,
                    "integrations_shell_created": result.integrations_shell_created,
                    "roles_created": list(result.roles_created),
                }
    try:
        await asyncio.wait_for(
            _execute(),
            timeout=DEPLOY_JOB_TIMEOUT_SECONDS,
        )
    except SolutionPermissionPrecheckFailed as exc:
        await _set_status("failed", str(exc), result={"missing_permissions": exc.missing})
    except TimeoutError:
        await _set_status("failed", DEPLOY_JOB_TIMEOUT_ERROR)
    except SolutionWriteLockHeld:
        await _set_status(
            "failed",
            "A deploy is already in progress for this install; retry shortly.",
        )
    except SolutionFinalizeIncomplete:
        # Storage failed every retry (a real outage). The DB is committed and the
        # deploy is full-replace + idempotent, so re-running heals it.
        await _set_status(
            "failed",
            "Deploy committed but storage was unavailable after retries. "
            "Re-run the deploy to complete it (it is idempotent).",
        )
    except AppBuildMemoryError as exc:
        await _set_status("failed", str(exc))
    except (
        SolutionDowngradeBlocked,
        SolutionDeployConflict,
        SolutionWorkflowNameMismatch,
        UnmetDependency,
        UnicodeDecodeError,
    ) as exc:
        # Caller errors (downgrade without force, invalid bundle, workflow-name
        # mismatch). Surfaced as the job error string for the poller to read.
        await _set_status("failed", str(exc))
    except Exception:  # noqa: BLE001 — capture any deploy failure onto the job
        logger.exception("Solution deploy job %s failed", job_id)
        await _set_status("failed", "Deploy failed unexpectedly; see server logs.")
    else:
        await _set_status("succeeded", result=deploy_result)
    finally:
        _cleanup_file(zip_path)


async def _run_install_job(
    job_id: UUID,
    zip_path: Path,
    *,
    organization_id: UUID | None,
    config_values: dict,
    deployer_email: str,
    force: bool,
    password: str | None,
    replace_secrets: bool,
    replace_data: bool,
    allow_sdk_access: bool,
    reactivate: bool,
    progress_callback: Callable[[str, float], Awaitable[None]] | None = None,
    timing_callback: Callable[[str, int], Awaitable[None]] | None = None,
) -> None:
    """Execute a zip install under a fresh session (background task).

    Mirrors ``_run_deploy_job``: flips the job ``running`` → ``succeeded`` /
    ``failed`` and captures build/deploy errors that were previously surfaced as
    HTTP status codes into ``error`` for the poller. ``install_zip_path`` owns the
    per-install write lock, DB commit, and S3 finalize internally, so the whole
    (often >30s) build no longer blocks the request and times out the CLI (Task
    H1). Fail-fast caller-input validation (config JSON, password decrypt) already
    ran synchronously at the endpoint before this job row existed.
    """
    from src.core.database import get_db_context
    from src.services.solutions.deploy import (
        SolutionDeployConflict,
        SolutionDowngradeBlocked,
        SolutionFinalizeIncomplete,
        SolutionWorkflowNameMismatch,
    )
    from src.services.solutions.write_lock import SolutionWriteLockHeld
    from src.services.solutions.zip_install import (
        BadExportPassword,
        ContentCollision,
        GitConnectedInstallError,
        InactiveInstallExists,
        UnmetDependency,
        install_zip_path,
    )

    async def _set_status(
        status_value: str,
        error: str | None = None,
        result: dict | None = None,
    ) -> bool:
        async with get_db_context() as db:
            job = await db.get(SolutionDeployJob, job_id)
            if job is None:
                return False
            if job.status in ("succeeded", "failed"):
                return False
            job.status = status_value
            job.error = error
            job.result = result
            return True

    if not await _set_status(
        "running", result={"phase": "building and deploying bundle"}
    ):
        _cleanup_file(zip_path)
        return
    install_result: dict | None = None

    async def _report(phase: str, percent: float) -> None:
        if progress_callback is not None:
            await progress_callback(phase, percent)

    async def _execute() -> None:
        nonlocal install_result
        async with get_db_context() as db:
            await _report("Validating Solution install bundle", 12)
            instrumentation = SolutionDeployInstrumentation(
                progress_callback=progress_callback,
                timing_callback=timing_callback,
            )
            with solution_deploy_instrumentation(instrumentation):
                solution = await install_zip_path(
                    db,
                    zip_path,
                    organization_id=organization_id,
                    config_values=config_values,
                    deployer_email=deployer_email,
                    force=force,
                    password=password,
                    replace_secrets=replace_secrets,
                    replace_data=replace_data,
                    allow_sdk_access=allow_sdk_access,
                    reactivate=reactivate,
                )
            await _report("Finalizing Solution installation", 98)
            install_result = {"solution_id": str(solution.id), "slug": solution.slug}
    try:
        await asyncio.wait_for(
            _execute(),
            timeout=DEPLOY_JOB_TIMEOUT_SECONDS,
        )
    except SolutionPermissionPrecheckFailed as exc:
        await _set_status("failed", str(exc), result={"missing_permissions": exc.missing})
    except TimeoutError:
        await _set_status("failed", DEPLOY_JOB_TIMEOUT_ERROR)
    except InactiveInstallExists as exc:
        await _set_status(
            "failed",
            str(exc),
            result={
                "reason": "inactive_install_exists",
                "solution_id": str(exc.solution_id),
                "slug": exc.slug,
            },
        )
    except SolutionWriteLockHeld:
        await _set_status(
            "failed",
            "A deploy is already in progress for this install; retry shortly.",
        )
    except SolutionFinalizeIncomplete:
        await _set_status(
            "failed",
            "Install committed but storage was unavailable after retries. "
            "Re-run the install to complete it (it is idempotent).",
        )
    except (
        UnmetDependency,
        BadExportPassword,
        ContentCollision,
        GitConnectedInstallError,
        SolutionDowngradeBlocked,
        SolutionDeployConflict,
        SolutionWorkflowNameMismatch,
        ValueError,
        zipfile.BadZipFile,
    ) as exc:
        await _set_status("failed", str(exc) or "Install rejected.")
    except Exception:  # noqa: BLE001 — capture any install failure onto the job
        logger.exception("Solution install job %s failed", job_id)
        await _set_status("failed", "Install failed unexpectedly; see server logs.")
    else:
        await _set_status("succeeded", result=install_result)
    finally:
        _cleanup_file(zip_path)


@router.post(
    "/{solution_id}/app-builds/lookup", response_model=SolutionAppBuildMatches,
    **operation_route("solutions.app_builds.lookup"))
async def lookup_solution_app_builds(
    solution_id: UUID, request: SolutionAppBuildLookup, ctx: Context, user: CurrentActiveUser,
) -> SolutionAppBuildMatches:
    from shared.solution_app_build_reuse import lookup_app_builds

    await authorize_solution(ctx.db, user, solution_id, "solutions.deploy")
    return await lookup_app_builds(ctx.db, solution_id, request)


@router.post(
    "/{solution_id}/deploy",
    response_model=SolutionDeployEnqueued,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Enqueue a deploy to an install (async, full replace, admin only)",
**operation_route("solutions.deploy"))
async def deploy_solution(
    solution_id: UUID,
    file: Annotated[UploadFile, File(description="Solution workspace zip")],
    ctx: Context,
    user: CurrentActiveUser,
    force: bool = False,
) -> SolutionDeployEnqueued:
    caller = await authorize_solution(ctx.db, user, solution_id, "solutions.deploy")
    solution = await ctx.db.get(SolutionORM, solution_id)
    if solution is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    # One-writer invariant: a git-connected install is written only by auto-pull
    # (Sub-plan 5); deploy is refused for it.
    if solution.git_connected:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This install is git-connected; deploy is disabled (auto-pull is the only writer).",
        )

    from src.services.solutions.zip_install import preview_zip_path

    zip_path = await _spool_upload_to_temp(file, prefix="bifrost-solution-deploy-")
    try:
        preview = preview_zip_path(zip_path, enqueue=True)
        await require_solution_permissions(
            ctx.db, caller, preview, organization_id=solution.organization_id, existing=solution
        )
    except SolutionPermissionPrecheckFailed as exc:
        _cleanup_file(zip_path)
        raise exc.as_http_error() from exc
    except (ValueError, zipfile.BadZipFile) as exc:
        _cleanup_file(zip_path)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid solution zip: {exc}",
        ) from exc

    # Capture round-trip guard: an entity captured (UI/CLI) into this install but
    # not yet pulled into source has a pending_captures row. If such an entity is
    # absent from the incoming full-replace manifest, the reconcile sweep would
    # silently DELETE it — so we 409-block instead and tell the caller to pull
    # first. An entity absent with NO pending row is a genuine delete (source has
    # demonstrably seen it), and proceeds unchanged. force=True bypasses the block.
    # These are immediate caller-input errors, so they stay synchronous (the
    # caller gets a 409 from the request, not a failed job).
    if not force:
        from src.models.orm.pending_capture import PendingCaptureORM
        from src.services.solutions.pending import unpulled_blockers

        manifest_ids: dict[str, set[str]] = {
            "table": {str(t["id"]) for t in preview.tables if t.get("id")},
            "form": {str(f["id"]) for f in preview.forms if f.get("id")},
            "agent": {str(a["id"]) for a in preview.agents if a.get("id")},
            "config": {str(c["key"]) for c in preview.config_schemas if c.get("key")},
            "event": {str(e["id"]) for e in preview.events if e.get("id")},
            "claim": {str(c["id"]) for c in preview.claims if c.get("id")},
        }
        pending_rows = (
            await ctx.db.execute(
                select(PendingCaptureORM.entity_type, PendingCaptureORM.entity_id).where(
                    PendingCaptureORM.solution_id == solution_id
                )
            )
        ).all()
        blockers = unpulled_blockers([(t, i) for t, i in pending_rows], manifest_ids)
        if blockers:
            _cleanup_file(zip_path)
            detail = ", ".join(f"{t}:{i}" for t, i in blockers)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"{len(blockers)} entity(ies) were captured into this solution but are "
                    f"not in your source manifest: {detail}. Run `bifrost solution pull`, "
                    f"then deploy (or deploy with force to override)."
                ),
            )

    memory_profile_key = build_solution_memory_profile_key(preview)
    try:
        job = await _enqueue_solution_deploy_job(
            ctx.db,
            kind="deploy",
            install_id=solution_id,
            organization_id=solution.organization_id,
            options={"force": force},
            requested_by_user_id=original_user_id(caller),
            requested_by_email=user.email,
            requested_by_name=user.name or user.email or "Unknown",
            input_path=zip_path,
            memory_profile_key=memory_profile_key,
        )
    finally:
        _cleanup_file(zip_path)
    return SolutionDeployEnqueued(deploy_job_id=job.id)


@router.get(
    "/deploy-jobs/{job_id}",
    response_model=SolutionDeployJobStatus,
    summary="Poll the status of an async deploy job (admin only)",
)
async def get_deploy_job(
    job_id: UUID, ctx: Context, user: CurrentActiveUser
) -> SolutionDeployJobStatus:
    projection = await ctx.db.get(SolutionDeployJob, job_id)
    canonical = await ctx.db.get(PlatformJob, job_id)
    if (
        projection is None
        or canonical is None
        or canonical.job_type != "solution.deploy"
        or canonical.resource_type != "solution_deploy"
        or canonical.resource_id != str(job_id)
    ):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Deploy job not found"
        )
    from src.services.platform_job_access import PlatformJobAccessDenied, require_platform_job_access

    caller = await load_caller(ctx.db, user)
    try:
        require_platform_job_access(caller, canonical)
    except PlatformJobAccessDenied as exc:
        raise HTTPException(404, "Deploy job not found") from exc
    await authorize_scope(ctx.db, user, canonical.organization_id, "solutions.read")
    return project_solution_deploy_job_status(projection, canonical)


@router.post(
    "/{solution_id}/capture",
    response_model=SolutionCaptureResponse,
    summary="Capture existing loose entities into an install (admin only)",
**operation_route("solutions.capture"))
async def capture_solution_entities(
    solution_id: UUID, body: SolutionCaptureRequest, ctx: Context, user: CurrentActiveUser
) -> SolutionCaptureResponse:
    """Adopt existing `_repo/` entities into this install in place.

    This is the backend migration primitive for turning legacy app/table/workflow
    clusters into a Solution. It stamps compatible loose entities with
    ``solution_id`` and stores an export zip containing the captured definitions.
    """
    await authorize_solution(ctx.db, user, solution_id, "solutions.readwrite")
    solution = await ctx.db.get(SolutionORM, solution_id)
    if solution is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    from src.services.solutions.capture import (
        SolutionCaptureConflict,
        SolutionCaptureSelectors,
        SolutionCaptureService,
    )
    from src.services.solutions.write_lock import (
        SolutionWriteLockHeld,
        solution_write_lock,
    )

    try:
        async with solution_write_lock(solution_id):
            result = await SolutionCaptureService(ctx.db).capture(
                solution,
                SolutionCaptureSelectors(
                    workflows=body.workflows,
                    tables=body.tables,
                    apps=body.apps,
                    forms=body.forms,
                    agents=body.agents,
                    claims=body.claims,
                    configs=body.configs,
                ),
                include_imports=body.include_imports,
                captured_by=user.user_id,
            )
            await ctx.db.commit()
    except SolutionWriteLockHeld as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A write is already in progress for this install; retry shortly.",
        ) from exc
    except SolutionCaptureConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return SolutionCaptureResponse(
        solution_id=solution_id,
        workflows_captured=result.workflows_captured,
        tables_captured=result.tables_captured,
        apps_captured=result.apps_captured,
        forms_captured=result.forms_captured,
        agents_captured=result.agents_captured,
        claims_captured=result.claims_captured,
        config_declarations_captured=result.config_declarations_captured,
    )


@router.post(
    "/{solution_id}/pull/ack",
    response_model=PullAckResponse,
    summary="Clear pending_captures rows the client pulled into source (admin only)",
)
async def ack_pulled_captures(
    solution_id: UUID, body: PullAckRequest, ctx: Context, user: CurrentActiveUser
) -> PullAckResponse:
    """Server-authoritative clear of pending_captures rows.

    ``bifrost solution pull`` materializes captured entities into the workspace
    ``.bifrost/`` manifest, then POSTs exactly what it wrote here so the server
    deletes those queue rows. A stale client can only clear rows it names, so it
    can't double-clear another client's un-pulled captures.
    """
    await authorize_solution(ctx.db, user, solution_id, "solutions.readwrite")
    from sqlalchemy import and_, delete

    from src.models.orm.pending_capture import PendingCaptureORM

    sol = await ctx.db.get(SolutionORM, solution_id)
    if sol is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")

    cleared = 0
    for ent in body.entities:
        res = await ctx.db.execute(
            delete(PendingCaptureORM).where(
                and_(
                    PendingCaptureORM.solution_id == solution_id,
                    PendingCaptureORM.entity_type == ent.entity_type,
                    PendingCaptureORM.entity_id == ent.entity_id,
                )
            )
        )
        cleared += res.rowcount or 0
    await ctx.db.commit()
    return PullAckResponse(cleared=cleared)


@router.post(
    "/{solution_id}/sync",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue a git-connected install update from its repo (admin only)",
**operation_route("solutions.sync"))
async def sync_solution(
    solution_id: UUID, response: Response, ctx: Context, user: CurrentActiveUser
) -> PlatformJobAccepted:
    """Queue a pull of the connected install's configured Git ref (criterion 13).

    The shared per-Solution resource lock serializes this durable mutation with
    deploys and SDK updates. The git-sync handler retains the service-level
    write lock, which also protects non-platform writers.
    """
    caller = await authorize_solution(ctx.db, user, solution_id, "solutions.deploy")
    solution = await ctx.db.get(SolutionORM, solution_id)
    if solution is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Solution not found")
    if not solution.git_connected:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This install is not git-connected; use deploy instead.",
        )
    if not solution.git_repo_url:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="This git-connected install has no git_repo_url to pull from.",
        )

    await _lock_solution_operation(ctx.db, solution_id)
    if await _active_solution_sdk_update_exists(ctx.db, solution_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An App SDK update is already in progress for this Solution.",
        )

    job, reused = await enqueue_platform_job(
        ctx.db,
        SOLUTION_GIT_SYNC_DEFINITION,
        SolutionGitSyncPayload(solution_id=solution_id),
        dedupe_key=str(solution_id),
        resource_lock_key=f"solution:{solution_id}",
        priority=500,
        organization_id=solution.organization_id,
        requested_by_user_id=original_user_id(caller),
        requested_by_email=user.email,
        requested_by_name=user.name or user.email or "Unknown",
        resource_type="solution",
        resource_id=str(solution_id),
        title=f"Update {solution.name} from Git",
        action_url=f"/solutions/{solution_id}",
        memory_profile_key=build_resource_memory_profile_key(
            SOLUTION_GIT_SYNC_DEFINITION.job_type, solution_id
        ),
    )
    if job.notification_id is None:
        await ensure_platform_job_notification(ctx.db, job)
    await ctx.db.commit()
    await publish_platform_job_update(job)
    response.headers["Location"] = f"/api/platform-jobs/{job.id}"
    return PlatformJobAccepted(
        job_id=job.id,
        status=PlatformJobStatus(job.status),
        reused=reused,
        notification_id=job.notification_id,
    )


async def _preview_to_dto(
    ctx: Context, result: "PreviewResult", org_id: UUID | None, caller: Caller
) -> SolutionInstallPreview:
    """Assemble the install-plan DTO from a parsed workspace: detect an existing
    install for upgrade routing, then return the SolutionInstallPreview. Shared
    by the zip-upload and git-repo preview endpoints (no DB write)."""
    from src.services.solutions.zip_install import compute_upgrade_diff, find_install
    from src.services.solutions.connection_requirements import (
        inspect_connection_requirements,
    )

    existing_install: SolutionExistingInstall | None = None
    diff: SolutionUpgradeDiff | None = None
    existing = (
        await find_install(ctx.db, slug=result.slug, organization_id=org_id)
        if result.slug
        else None
    )
    missing_permissions = await solution_missing_permissions(
        ctx.db, caller, result, organization_id=org_id, existing=existing,
        restores_backup=result.requires_password,
    )
    if existing is not None and not missing_permissions:
        # Read-only lookups of the install's current solution-owned rows — the
        # preview never writes (no flush/commit anywhere on this path).
        installed: dict[str, list[tuple[UUID, str]]] = {}
        for etype, model in (
            ("workflows", Workflow),
            ("tables", Table),
            ("forms", Form),
            ("agents", Agent),
            ("claims", CustomClaim),
            ("apps", Application),
        ):
            rows = (
                await ctx.db.execute(
                    select(model.id, model.name).where(model.solution_id == existing.id)
                )
            ).all()
            installed[etype] = [(row_id, name) for row_id, name in rows]
        decls = (
            await ctx.db.execute(
                select(
                    SolutionConfigSchema.key,
                    SolutionConfigSchema.type,
                    SolutionConfigSchema.required,
                ).where(SolutionConfigSchema.solution_id == existing.id)
            )
        ).all()
        existing_install = SolutionExistingInstall(
            id=existing.id, name=existing.name, version=existing.version
        )
        diff = compute_upgrade_diff(
            result,
            install_id=existing.id,
            installed=installed,
            installed_config_schemas=[(k, t, r) for k, t, r in decls],
        )

    return SolutionInstallPreview(
        slug=result.slug,
        name=result.name,
        scope=result.scope,  # type: ignore[arg-type]
        version=result.version,
        workflows=result.workflows,
        tables=result.tables,
        apps=result.apps,
        forms=result.forms,
        agents=result.agents,
        claims=result.claims,
        config_schemas=result.config_schemas,
        connection_schemas=result.connection_schemas,
        connection_requirements=await inspect_connection_requirements(
            ctx.db, result.connection_schemas, org_id
        ),
        existing_install=existing_install,
        diff=diff,
        requires_password=result.requires_password,
        missing_permissions=missing_permissions,
        readme=result.readme,
    )


@router.post(
    "/install/preview",
    response_model=SolutionInstallPreview,
    summary="Preview a Solution install zip (parse-only, admin only)",
)
async def install_preview(
    file: Annotated[UploadFile, File(description="Solution workspace zip")],
    ctx: Context,
    user: CurrentActiveUser,
    organization_id: Annotated[str | None, FastapiForm()] = None,
) -> SolutionInstallPreview:
    """Unzip + parse a Solution workspace zip and report what it would create.

    Parse-only: no DB write, no S3, no build. The drag-and-drop UI calls this to
    show the install plan + declared configs before committing.

    When an install already exists for the zip's slug at the requested scope
    (``organization_id`` resolved exactly as the install endpoint does:
    empty/absent → global NULL), the response also carries ``existing_install``
    + ``diff`` so the UI routes to UPGRADE instead of a second install (Task 22).
    """
    from src.services.solutions.zip_install import preview_zip_path

    org_id: UUID | None = None
    if organization_id:
        try:
            org_id = UUID(organization_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid organization_id: {organization_id}",
            ) from exc

    caller = await authorize_scope(ctx.db, user, org_id, "solutions.readwrite")
    zip_path = await _spool_upload_to_temp(
        file, prefix="bifrost-solution-preview-", max_bytes=MAX_SOLUTION_BACKUP_ARCHIVE_BYTES,
    )
    try:
        result = preview_zip_path(zip_path)
    except (ValueError, zipfile.BadZipFile) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid solution zip: {exc}",
        ) from exc
    finally:
        _cleanup_file(zip_path)

    return await _preview_to_dto(ctx, result, org_id, caller)


@router.post(
    "/install/preview-repo",
    response_model=SolutionInstallPreview,
    summary="Preview a Solution install from a git repo (parse-only, admin only)",
)
async def install_preview_repo(
    body: SolutionRepoPreviewRequest, ctx: Context, user: CurrentActiveUser
) -> SolutionInstallPreview:
    """Clone the repo (+ optional subpath/ref), parse the workspace, and report
    the install plan — the same plan the zip preview returns. No DB write."""
    caller = await load_caller(ctx.db, user)
    org_id = body.organization_id if "organization_id" in body.model_fields_set else original_organization(caller)
    caller = await authorize_scope(ctx.db, user, org_id, "solutions.readwrite")
    import tempfile
    from pathlib import Path

    from src.services.solutions.git_sync import (
        NotASolutionWorkspace,
        resolve_repo_subpath,
    )
    from src.services.solutions.zip_install import _parse_workspace

    with tempfile.TemporaryDirectory(prefix="bifrost-repo-preview-") as tmp:
        work = Path(tmp)
        try:
            await validate_delivery(ctx.db, body.git_source_id, org_id, body.repo_url, body.git_tracking,
                                    body.git_ref, body.git_auto_deploy, True)
            resolved = await resolve_tracking_ref(ctx.db, body.git_source_id, org_id, body.repo_url,
                                                  body.git_tracking, body.git_ref)
            await clone_solution_repository(ctx.db, body.git_source_id, org_id, body.repo_url, work, resolved)
            verify_checkout(work, body.git_tracking, resolved)
        except HTTPException:
            raise
        except Exception as exc:  # GitPython GitCommandError etc.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Could not clone {body.repo_url}: {exc}",
            ) from exc
        try:
            root = resolve_repo_subpath(work, body.repo_subpath)
        except NotASolutionWorkspace as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        _r = os.path.realpath(root)
        _marker = os.path.realpath(os.path.join(_r, "bifrost.solution.yaml"))
        if not _marker.startswith(_r + os.sep) or not os.path.isfile(_marker):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"No bifrost.solution.yaml at "
                f"{body.repo_subpath or '<repo root>'} in {body.repo_url}",
            )
        result = _parse_workspace(root)
    return await _preview_to_dto(ctx, result, org_id, caller)


@router.post(
    "/install/from-repo",
    response_model=SolutionDeployEnqueued,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Enqueue a Solution install from a git repo (git-connected, admin only)",
)
async def install_from_repo(
    body: SolutionRepoPreviewRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> SolutionDeployEnqueued:
    """Create a git-connected install from a repo (+ optional subpath/ref) and
    enqueue its first deploy as an async job. git-connected from birth: deploy is
    refused, auto-pull is the only writer. 409 if an install of the same
    (slug, scope) already exists.

    Fail-fast synchronous validation runs BEFORE the job row / install row exist:
    the clone (+ subpath/ref/descriptor checks) and the slug+scope 409. The
    install row is then created and the build/deploy/finalize runs as a background
    job under the per-install write lock (closes the from-repo lock race, audit
    M7). Poll ``GET /deploy-jobs/{deploy_job_id}`` for the result; the terminal
    ``result`` carries the installed ``solution_id``. If the first deploy fails,
    the job removes the brand-new install so no empty git_connected orphan remains.
    """
    caller = await load_caller(ctx.db, user)
    org_id = body.organization_id if "organization_id" in body.model_fields_set else original_organization(caller)
    if "organization_id" not in body.model_fields_set and org_id is None:
        raise HTTPException(422, "An organization is required for the install")
    caller = await authorize_scope(ctx.db, user, org_id, "solutions.deploy")
    import tempfile
    from pathlib import Path

    from src.services.solutions.git_sync import (
        NotASolutionWorkspace,
        resolve_repo_subpath,
    )
    from src.services.solutions.zip_install import _parse_workspace, find_install

    # Clone once for fail-fast validation, then stage the exact validated bytes.
    tmp = tempfile.mkdtemp(prefix="bifrost-repo-install-")
    try:
        work = Path(tmp)
        try:
            await validate_delivery(ctx.db, body.git_source_id, org_id, body.repo_url, body.git_tracking,
                                    body.git_ref, body.git_auto_deploy, True)
            resolved = await resolve_tracking_ref(ctx.db, body.git_source_id, org_id, body.repo_url,
                                                  body.git_tracking, body.git_ref)
            await clone_solution_repository(ctx.db, body.git_source_id, org_id, body.repo_url, work, resolved)
            deployed_sha = verify_checkout(work, body.git_tracking, resolved)
        except HTTPException:
            raise
        except Exception as exc:
            # GitPython raises various exc subtypes (GitCommandError,
            # InvalidGitRepositoryError, ...) — catch-all intentional for a
            # user-supplied URL.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Could not clone {body.repo_url}: {exc}",
            ) from exc
        try:
            root = resolve_repo_subpath(work, body.repo_subpath)
        except NotASolutionWorkspace as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
            ) from exc
        _r = os.path.realpath(root)
        _marker = os.path.realpath(os.path.join(_r, "bifrost.solution.yaml"))
        if not _marker.startswith(_r + os.sep) or not os.path.isfile(_marker):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"No bifrost.solution.yaml at "
                f"{body.repo_subpath or '<repo root>'} in {body.repo_url}",
            )
        parsed = _parse_workspace(
            root, validate_python=False, include_workflow_source=False,
        )
        if not parsed.slug:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Repo has no valid bifrost.solution.yaml (missing slug)",
            )
        try:
            await require_solution_permissions(
                ctx.db, caller, parsed, organization_id=org_id, existing=None
            )
        except SolutionPermissionPrecheckFailed as exc:
            raise exc.as_http_error() from exc
        memory_profile_key = build_solution_memory_profile_key(parsed)

        # Fast-path 409 with a clear message for the common sequential case; the
        # flush() catch below covers the concurrent race on the unique index.
        existing = await find_install(ctx.db, slug=parsed.slug, organization_id=org_id)
        if existing is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"An install of '{parsed.slug}' already exists for this scope; "
                f"reconnect or update it instead.",
            )

        solution = SolutionORM(
            slug=parsed.slug,
            name=parsed.name or parsed.slug,
            organization_id=org_id,
            git_connected=True,
            git_repo_url=body.repo_url,
            git_source_id=body.git_source_id,
            git_tracking=body.git_tracking,
            git_auto_deploy=body.git_auto_deploy,
            allow_sdk_access=body.allow_sdk_access,
            git_auto_deploy_user_id=original_user_id(caller) if body.git_auto_deploy != "off" else None,
            git_deployed_sha=deployed_sha,
            repo_subpath=body.repo_subpath,
            git_ref=body.git_ref,
        )
        ctx.db.add(solution)
        try:
            await ctx.db.flush()  # surfaces the unique (slug, org) violation now
        except IntegrityError as exc:
            await ctx.db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"An install of '{parsed.slug}' already exists for this scope.",
            ) from exc

        from bifrost.commands.solution import _build_deploy_zip

        symlink = next((path for path in root.rglob("*") if path.is_symlink()), None)
        if symlink is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "Solution repo workspaces may not contain symlinks "
                    f"(found {symlink.relative_to(root).as_posix()})."
                ),
            )
        archive = _build_deploy_zip(root, extra_text_files={})
        job = await _enqueue_solution_deploy_job(
            ctx.db,
            kind="install_from_repo",
            install_id=solution.id,
            organization_id=solution.organization_id,
            options={"force": True},
            requested_by_user_id=original_user_id(caller),
            requested_by_email=user.email,
            requested_by_name=user.name or user.email or "Unknown",
            input_bytes=archive,
            memory_profile_key=memory_profile_key,
        )
        return SolutionDeployEnqueued(deploy_job_id=job.id)
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


@router.post(
    "/install",
    response_model=SolutionDeployEnqueued,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Enqueue a Solution zip install (async deploy + config values, admin only)",
**operation_route("solutions.install"))
async def install_solution(
    file: Annotated[UploadFile, File(description="Solution workspace zip")],
    ctx: Context,
    user: CurrentActiveUser,
    organization_id: Annotated[str | None, FastapiForm()] = None,
    config_values: Annotated[str, FastapiForm()] = "{}",
    password: Annotated[str | None, FastapiForm()] = None,
    replace_secrets: Annotated[bool, FastapiForm()] = False,
    replace_data: Annotated[bool, FastapiForm()] = False,
    allow_sdk_access: Annotated[bool, FastapiForm()] = True,
    force: bool = False,
    reactivate: bool = False,
) -> SolutionDeployEnqueued:
    """Enqueue an async install of a Solution from a workspace zip.

    Fail-fast, synchronous validation runs BEFORE a job row exists: the
    ``organization_id`` / ``config_values`` shape, the zip being a Solution
    workspace, and — for a full-backup zip carrying ``.bifrost/secrets.enc`` — a
    password decrypt-check (a wrong/missing password is a synchronous 422). The
    heavy build/deploy/finalize then runs as a background job (``SolutionDeployJob``)
    so the often-slow build no longer times out the CLI's HTTP request (Task H1).
    Poll ``GET /deploy-jobs/{deploy_job_id}`` for the result; the terminal
    ``result`` carries the installed ``solution_id``.

    The job resolves-or-creates the install at the chosen scope (empty/absent
    ``organization_id`` → global NULL), runs the proven deploy under the
    per-install write lock, and — in the same locked section after the S3 finalize
    — applies the provided ``config_values``. A missing required config does NOT
    block the install (warn-not-block). Build-time refusals (unmet dependency,
    content collision, git-connected install, downgrade) surface as a ``failed``
    job with the error, mirroring the deploy job.

    The inactive-install conflict is a synchronous 409 (structured
    ``reason=inactive_install_exists`` detail): it is a caller-decision prompt —
    pass ``?reactivate=true`` or delete the install first — so it must refuse on
    the request itself, before a job row exists.
    """
    from src.services.solutions.zip_install import (
        BadExportPassword,
        find_install,
        validate_install_zip,
    )

    org_id: UUID | None = None
    if organization_id:
        try:
            org_id = UUID(organization_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid organization_id: {organization_id}",
            ) from exc

    caller = await authorize_scope(ctx.db, user, org_id, "solutions.deploy")
    try:
        values = json.loads(config_values) if config_values else {}
    except json.JSONDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"config_values must be a JSON object: {exc}",
        ) from exc
    if not isinstance(values, dict):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="config_values must be a JSON object mapping key → value",
        )

    zip_path = await _spool_upload_to_temp(
        file, prefix="bifrost-solution-install-", max_bytes=MAX_SOLUTION_BACKUP_ARCHIVE_BYTES,
    )
    # Fail-fast validation BEFORE the job row exists: corrupt source/metadata,
    # a non-workspace or a wrong/missing password returns a synchronous 4xx.
    # The job scans encrypted payload checksums before any installation writes.
    try:
        authorize_backup_archive(caller, zip_path, org_id)
        preview = validate_install_zip(zip_path, password=password)
        assert preview.slug is not None
        await require_solution_permissions(
            ctx.db, caller, preview, organization_id=org_id,
            existing=await find_install(ctx.db, slug=preview.slug, organization_id=org_id),
            writes_config=bool(values), restores_backup=preview.requires_password,
            backup_changes=preview.backup_changes,
        )
    except SolutionPermissionPrecheckFailed as exc:
        _cleanup_file(zip_path)
        raise exc.as_http_error() from exc
    except HTTPException:
        _cleanup_file(zip_path)
        raise
    except BadExportPassword as exc:
        _cleanup_file(zip_path)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    except (ValueError, zipfile.BadZipFile) as exc:
        _cleanup_file(zip_path)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid solution zip: {exc}",
        ) from exc

    # Inactive-install conflict is a synchronous, structured 409 prompt (the
    # caller must choose: reactivate or delete first) — refuse BEFORE a job row
    # exists. The job re-checks under the write lock (race backstop); this
    # fast-path keeps the interactive contract the UI/CLI prompt on.
    if not reactivate:
        assert preview.slug is not None  # validate_install_zip guarantees it
        existing = await find_install(ctx.db, slug=preview.slug, organization_id=org_id)
        if existing is not None and existing.status == "inactive":
            _cleanup_file(zip_path)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "reason": "inactive_install_exists",
                    "solution_id": str(existing.id),
                    "slug": existing.slug,
                    "message": (
                        f"An inactive install of '{existing.slug}' already exists "
                        f"(id={existing.id}). Pass reactivate=true to reactivate it, "
                        "or delete the existing install first."
                    ),
                },
            )

    memory_profile_key = build_solution_memory_profile_key(preview)
    try:
        job = await _enqueue_solution_deploy_job(
            ctx.db,
            kind="install",
            install_id=None,
            organization_id=org_id,
            options={
                "organization_id": str(org_id) if org_id is not None else None,
                "config_values": values,
                "deployer_email": user.email,
                "force": force,
                "password": password,
                "replace_secrets": replace_secrets,
                "replace_data": replace_data,
                "allow_sdk_access": allow_sdk_access,
                "reactivate": reactivate,
            },
            requested_by_user_id=original_user_id(caller),
            requested_by_email=user.email,
            requested_by_name=user.name or user.email or "Unknown",
            input_path=zip_path,
            memory_profile_key=memory_profile_key,
        )
    finally:
        _cleanup_file(zip_path)
    return SolutionDeployEnqueued(deploy_job_id=job.id)
