"""
Applications Router

Manage applications for the App Builder with draft/live versioning.
Uses OrgScopedRepository for standardized org scoping.

Applications follow the same scoping pattern as configs:
- organization_id = NULL: Global application (platform-wide)
- organization_id = UUID: Organization-scoped application

Applications use code-based files (TSX/TypeScript) stored in app_files table.
File operations are handled through the app_files router.
"""

import asyncio
import base64
import logging
import re
import tempfile
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.core.auth import Context, CurrentUser
from src.core.log_safety import log_safe
from src.core.org_filter import OrgFilterType
from src.core.pubsub import publish_app_draft_update
from src.models.contracts.applications import (
    ApplicationCreate,
    ApplicationConnectionRequirementsResponse,
    ApplicationConnectionRequirementStatus,
    ApplicationDefinition,
    ApplicationDraftSave,
    ApplicationListResponse,
    ApplicationPublic,
    ApplicationSdkUpdateAccepted,
    ApplicationSdkUpdateBatchRequest,
    ApplicationSdkUpdateBatchResponse,
    ApplicationSdkUpdateSkipped,
    ApplicationPublishRequest,
    ApplicationReplaceRequest,
    ApplicationRollbackRequest,
    ApplicationSwapSlugsRequest,
    ApplicationUpdate,
)
from src.jobs.platform.application_publish import (
    APPLICATION_PUBLISH_DEFINITION,
    ApplicationPublishPayload,
)
from src.jobs.platform.application_deploy import (
    APPLICATION_DEPLOY_DEFINITION,
    ApplicationDeployPayload,
)
from shared.application_sdk_upgrades import (
    AppSdkUpgradeConflict,
    active_solution_sdk_conflict,
    enqueue_application_sdk_upgrade,
)
from src.models.contracts.platform_jobs import PlatformJobAccepted
from src.models.orm.applications import Application
from src.models.orm.platform_jobs import PlatformJob
from src.services.platform_jobs import (
    enqueue_platform_job,
    ensure_platform_job_notification,
    publish_platform_job_update,
)
from src.services.platform_job_memory_profiles import build_resource_memory_profile_key
from src.services.application_deploy_storage import ApplicationDeployStorage
from src.services.application_sdk_status import (
    CurrentApplicationSdkMetadata,
    application_sdk_status,
    load_current_sdk_metadata,
    sdk_source_available,
)
from src.services.application_source_artifact import ApplicationSourceArtifactStorage
from src.services.audit import emit_audit
from src.services.solutions.guard import assert_entity_id_not_solution_managed
from src.core.exceptions import AccessDeniedError
from shared.logo_processing import (
    LogoProcessingError,
    is_logo_thumbnail_version,
    process_logo,
)
from shared.scope_resolver import UNSET, RequestedScope, shared_read_organization

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/applications", tags=["Applications"])


class AppValidationIssue(BaseModel):
    severity: str  # "error" or "warning"
    file: str
    message: str
    line: int | None = None


class AppValidationResponse(BaseModel):
    valid: bool
    errors: list[AppValidationIssue] = []
    warnings: list[AppValidationIssue] = []


_IMPORT_RE = re.compile(
    r'^\s*import\s+.*?\s+from\s+["\']([^"\']+)["\']\s*;?\s*$',
    re.MULTILINE,
)


def extract_external_deps(content: str) -> set[str]:
    """Extract bare-specifier import targets from a TS/TSX source.

    Excludes:
    - the bifrost runtime (resolved by the bundler)
    - relative imports (./, ../) and absolute paths (/) — these resolve
      within the app and are not external dependencies

    Used by the validator to flag undeclared external deps.
    """
    deps: set[str] = set()
    for match in _IMPORT_RE.finditer(content):
        pkg = match.group(1)
        if pkg == "bifrost" or pkg.startswith((".", "/")):
            continue
        deps.add(pkg)
    return deps


from src.repositories.applications import ApplicationRepository  # noqa: E402
from src.services.operation_catalog import operation_route  # noqa: E402
from src.services.authorization.enforce import (  # noqa: E402
    Caller,
    decide_for,
    load_caller,
    org_target,
    require_named_permission,
    user_reach,
)


# =============================================================================
# Helper functions
# =============================================================================


def _logo_data_url(data: bytes | None, content_type: str | None) -> str | None:
    """Encode a binary logo as a data URL, or None if no logo is set."""
    if not data:
        return None
    mime = content_type or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _application_logo_url(application: Application) -> str | None:
    """Return a logo URL without hiding legacy images during thumbnail backfill."""
    if is_logo_thumbnail_version(application.logo_thumbnail_version):
        return f"/api/applications/{application.id}/logo?v={application.logo_thumbnail_version}"
    if application.logo_content_type:
        return f"/api/applications/{application.id}/logo"
    return None


def _can_view_application_repo_path(caller: Caller, application: Application) -> bool:
    """Whether this caller may inspect the App's workspace source location."""
    from src.services.authorization.explain import permission_entry

    target = org_target(application.organization_id)
    # Optional response fields use current authority, never additional grants
    # inferred for a workflow that performs the operation.
    return (
        decide_for(
            caller,
            permission_entry("apps.read"),
            target,
        ).allowed
        or decide_for(
            caller,
            permission_entry("apps.readwrite"),
            target,
        ).allowed
    )


async def application_to_public(
    application: Application,
    repo: "ApplicationRepository",
    *,
    current_sdk: CurrentApplicationSdkMetadata,
    include_inline_logo: bool = True,
    include_repo_path: bool = False,
) -> ApplicationPublic:
    """Convert Application ORM to ApplicationPublic with role_ids."""
    role_ids = await repo.get_role_ids(application.id)
    return ApplicationPublic(
        id=application.id,
        name=application.name,
        slug=application.slug,
        description=application.description,
        icon=application.icon,
        organization_id=application.organization_id,
        published_at=application.published_at,
        deployed_at=application.deployed_at,
        created_at=application.created_at,
        updated_at=application.updated_at,
        created_by=application.created_by,
        is_published=application.is_published,
        has_unpublished_changes=application.has_unpublished_changes,
        access_level=application.access_level,
        app_model=application.app_model,
        role_ids=role_ids,
        repo_path=application.repo_path if include_repo_path else None,
        logo=(
            _logo_data_url(
                application.logo_thumbnail_data or application.logo_data,
                application.logo_thumbnail_content_type
                or application.logo_content_type,
            )
            if include_inline_logo
            else None
        ),
        logo_url=_application_logo_url(application),
        logo_version=(
            application.logo_thumbnail_version
            if is_logo_thumbnail_version(application.logo_thumbnail_version)
            else None
        ),
        is_solution_managed=application.solution_id is not None,
        solution_id=application.solution_id,
        connection_requirements=application.connection_requirements or [],
        sdk_package_version=application.sdk_package_version,
        sdk_fingerprint=application.sdk_fingerprint,
        sdk_contract_version=application.sdk_contract_version,
        sdk_binding_api_major=application.sdk_binding_api_major,
        sdk_built_at=application.sdk_built_at,
        sdk_status=application_sdk_status(application, current_sdk),
        sdk_source_available=sdk_source_available(application),
    )


def _sdk_update_action_skip_reason(
    application: Application,
    *,
    current_sdk: CurrentApplicationSdkMetadata,
) -> str | None:
    if application.app_model != "standalone_v2":
        return "not_applicable"
    if not sdk_source_available(application):
        return "source_unavailable"
    sdk_status = application_sdk_status(application, current_sdk)
    if sdk_status in ("current", "not_applicable"):
        return sdk_status
    return None


async def _active_solution_job_exists(ctx: Context, solution_id: UUID) -> bool:
    return await active_solution_sdk_conflict(ctx.db, solution_id)


async def _enqueue_sdk_update_for_application(
    *,
    ctx: Context,
    user: CurrentUser,
    application: Application,
    response: Response | None = None,
) -> tuple[PlatformJobAccepted, PlatformJob]:
    try:
        result = await enqueue_application_sdk_upgrade(
            ctx.db,
            application,
            requested_by_user_id=user.user_id,
            requested_by_email=user.email,
            requested_by_name=user.name or user.email or "Unknown",
        )
    except AppSdkUpgradeConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=str(exc)
        ) from exc
    assert (
        result is not None
    )  # A manual request is never suppressed by automatic policy.
    job, reused = result
    if reused and job.requested_by_user_id != str(user.user_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An App SDK update is already in progress.",
        )
    if job.notification_id is None:
        try:
            await ensure_platform_job_notification(ctx.db, job)
        except Exception:
            logger.warning(
                "App SDK update queued without a progress notification",
                extra={"platform_job_id": str(job.id)},
                exc_info=True,
            )
    accepted = PlatformJobAccepted(
        job_id=job.id,
        notification_id=job.notification_id,
        status=job.status,
        reused=reused,
    )
    if response is not None:
        response.headers["Location"] = f"/api/platform-jobs/{job.id}"
    return accepted, job


def _accepted_item(
    application_id: UUID, accepted: PlatformJobAccepted
) -> ApplicationSdkUpdateAccepted:
    return ApplicationSdkUpdateAccepted(
        application_id=application_id,
        job_id=accepted.job_id,
        status=accepted.status.value,
        reused=accepted.reused,
        notification_id=accepted.notification_id,
    )


ApplicationPermission = Literal["apps.readbasic", "apps.read", "apps.readwrite"]


async def _application_repository(
    ctx: Context,
    caller: Caller,
    *,
    org_id: RequestedScope = UNSET,
    permission: ApplicationPermission = "apps.readbasic",
    selected_organization_id: RequestedScope = UNSET,
) -> ApplicationRepository:
    access_mode: Literal["read", "inspect", "write"] = "read"
    if permission == "apps.read":
        access_mode = "inspect"
    elif permission == "apps.readwrite":
        access_mode = "write"
    return ApplicationRepository(
        ctx.db,
        shared_read_organization(caller, None) if org_id is UNSET else org_id,
        caller=caller,
        access_mode=access_mode,
        selected_organization_id=selected_organization_id,
    )


async def _get_application_for_caller(
    ctx: Context,
    caller: Caller,
    reference: str | UUID,
    permission: ApplicationPermission,
) -> Application:
    """Map a common resource decision to the existing App HTTP errors."""
    lookup = {"id": reference} if isinstance(reference, UUID) else {"slug": reference}
    repo = await _application_repository(ctx, caller, permission=permission)
    try:
        # Deployed Apps are usable by slug even though ordinary name lookup
        # excludes Solution-managed execution resources.
        application = await repo.can_access(include_solution_managed=True, **lookup)
    except AccessDeniedError:
        if permission != "apps.readbasic":
            reader = await _application_repository(ctx, caller)
            visible = await reader.get(include_solution_managed=True, **lookup)
            if visible is not None:
                # Visible Apps retain a named-permission 403; unavailable
                # Apps use the same 404 as missing Apps.
                require_named_permission(caller, permission, visible.organization_id)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Application '{reference}' not found",
        ) from None
    target_org = (
        shared_read_organization(caller, application.organization_id)
        if permission == "apps.readbasic"
        else application.organization_id
    )
    # Keep the enforced decision in the Access Checks audit trail.
    require_named_permission(caller, permission, target_org)
    return application


async def get_application_or_404(
    ctx: Context,
    slug: str,
    *,
    permission: ApplicationPermission = "apps.readbasic",
) -> Application:
    """Get application by slug with access control.

    Uses ApplicationRepository for cascade scoping and role-based access.
    Unavailable Apps return 404. A visible App without the requested
    management permission retains its named-permission 403.

    Returns:
        Application if found and accessible

    Raises:
        HTTPException 404 if not found or access denied
    """
    if ctx.user.embed is True:
        # Embed principals are HMAC-pre-authorized for exactly ONE app — the
        # token's app_id claim. Tier/role checks don't apply (the principal
        # is a synthetic external identity with no roles); identity binding
        # does: only the bound app resolves, anything else is a 404. This
        # both keeps embed rendering working under is_external=True (OPEN-D)
        # and stops an embed token browsing other apps' metadata.
        result = await ctx.db.execute(
            select(Application).where(Application.slug == slug)
        )
        app = next(
            (a for a in result.scalars().all() if ctx.user.app_id == str(a.id)),
            None,
        )
        if app is not None:
            return app
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Application '{slug}' not found",
        )

    caller = await load_caller(ctx.db, ctx.user)
    return await _get_application_for_caller(ctx, caller, slug, permission)


async def get_application_by_id_or_404(
    ctx: Context,
    app_id: UUID,
    *,
    permission: ApplicationPermission = "apps.readbasic",
) -> Application:
    """Get application by UUID with access control.

    Uses ApplicationRepository for cascade scoping and role-based access.
    Unavailable Apps return 404. A visible App without the requested
    management permission retains its named-permission 403.

    Returns:
        Application if found and accessible

    Raises:
        HTTPException 404 if not found or access denied
    """
    if ctx.user.embed is True:
        # Embed pre-auth: bound to the token's app_id only (see the slug
        # helper above — OPEN-D).
        if ctx.user.app_id == str(app_id):
            app = await ctx.db.get(Application, app_id)
            if app is not None:
                return app
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Application '{app_id}' not found",
        )

    caller = await load_caller(ctx.db, ctx.user)
    return await _get_application_for_caller(ctx, caller, app_id, permission)


async def get_application_for_write_or_404(
    ctx: Context,
    app_id: UUID,
) -> Application:
    """Get application by UUID, enforcing write scope.

    Resolves the App against the original caller's reach and requires named
    write authority at the App's actual organization.

    Unavailable Apps remain 404; visible Apps without write permission
    retain the existing 403 response.
    """
    return await get_application_by_id_or_404(ctx, app_id, permission="apps.readwrite")


# =============================================================================
# CRUD Endpoints
# =============================================================================


@router.post(
    "",
    response_model=ApplicationPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Create an application",
    **operation_route("apps.create"),
)
async def create_application(
    data: ApplicationCreate,
    ctx: Context,
    user: CurrentUser,
) -> ApplicationPublic:
    """Create a new application."""
    # Use organization_id from request body if explicitly provided, else default to current org
    if "organization_id" in (data.model_fields_set or set()):
        target_org_id = data.organization_id
    else:
        target_org_id = ctx.org_id
    caller = await load_caller(ctx.db, user)
    if not user_reach(caller).covers(target_org_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Access denied"
        )
    require_named_permission(caller, "apps.readwrite", target_org_id)
    repo = await _application_repository(
        ctx, caller, org_id=target_org_id, permission="apps.readwrite"
    )

    try:
        application = await repo.create_application(data, created_by=user.email)
        current_sdk = await load_current_sdk_metadata()
        response = await application_to_public(
            application,
            repo,
            current_sdk=current_sdk,
            include_repo_path=_can_view_application_repo_path(caller, application),
        )
        await emit_audit(
            ctx.db,
            "app.create",
            resource_type="application",
            resource_id=application.id,
            details={
                "name": application.name,
                "slug": application.slug,
                "organization_id": str(application.organization_id)
                if application.organization_id
                else None,
            },
        )
        # The default request-scoped database dependency commits during
        # teardown, after the response may already have been sent.  A caller
        # that immediately uses the returned ID can therefore race that commit
        # and observe a 404.  A successful create response must only leave this
        # command boundary once the row is durable.
        await ctx.db.commit()
        return response
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        )
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Application with slug '{data.slug}' already exists",
        )


@router.get(
    "",
    response_model=ApplicationListResponse,
    summary="List applications",
    **operation_route("apps.list"),
)
async def list_applications(
    ctx: Context,
    user: CurrentUser,
    scope: str | None = Query(
        default=None,
        description="Filter scope: 'global' for global only, org UUID for specific org.",
    ),
) -> ApplicationListResponse:
    """List all applications in the current scope."""
    caller = await load_caller(ctx.db, user)
    selected_organization_id: RequestedScope = UNSET
    if scope == "global":
        filter_type, filter_org = OrgFilterType.GLOBAL_ONLY, None
        selected_organization_id = None
    elif scope:
        try:
            filter_org = UUID(scope)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid scope value: {scope}",
            ) from exc
        if not user_reach(caller).covers(filter_org):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Access denied"
            )
        filter_type = OrgFilterType.ORG_PLUS_GLOBAL
        selected_organization_id = filter_org
    else:
        filter_type, filter_org = OrgFilterType.ALL, None

    repo = await _application_repository(
        ctx,
        caller,
        org_id=filter_org,
        selected_organization_id=selected_organization_id,
    )
    applications = await repo.list_applications(filter_type)

    current_sdk = await load_current_sdk_metadata()
    # Convert each application with role_ids
    public_apps = [
        await application_to_public(
            app,
            repo,
            current_sdk=current_sdk,
            include_inline_logo=False,
            include_repo_path=_can_view_application_repo_path(caller, app),
        )
        for app in applications
    ]

    return ApplicationListResponse(
        applications=public_apps,
        total=len(applications),
    )


@router.post(
    "/sdk/update",
    response_model=ApplicationSdkUpdateBatchResponse,
    summary="Enqueue SDK updates for Apps",
)
async def batch_update_application_sdks(
    data: ApplicationSdkUpdateBatchRequest,
    ctx: Context,
    user: CurrentUser,
) -> ApplicationSdkUpdateBatchResponse:
    caller = await load_caller(ctx.db, user)
    repo = await _application_repository(ctx, caller, permission="apps.readwrite")
    if data.application_ids is None:
        applications = await repo.list_all_in_scope("all")
        for application in applications:
            require_named_permission(
                caller, "apps.readwrite", application.organization_id
            )
    else:
        applications = []
        for app_id in data.application_ids:
            applications.append(await get_application_for_write_or_404(ctx, app_id))

    current_sdk = await load_current_sdk_metadata()
    accepted: list[ApplicationSdkUpdateAccepted] = []
    skipped: list[ApplicationSdkUpdateSkipped] = []
    jobs: list[PlatformJob] = []
    for application in applications:
        reason = _sdk_update_action_skip_reason(application, current_sdk=current_sdk)
        if reason is not None:
            skipped.append(
                ApplicationSdkUpdateSkipped(
                    application_id=application.id,
                    reason=reason,
                )
            )
            continue
        if application.solution_id is not None and await _active_solution_job_exists(
            ctx, application.solution_id
        ):
            skipped.append(
                ApplicationSdkUpdateSkipped(
                    application_id=application.id,
                    reason="solution_deploy_in_progress",
                )
            )
            continue
        job_accepted, job = await _enqueue_sdk_update_for_application(
            ctx=ctx,
            user=user,
            application=application,
        )
        accepted.append(_accepted_item(application.id, job_accepted))
        jobs.append(job)

    await ctx.db.commit()
    for job in jobs:
        await ctx.db.refresh(job)
        await publish_platform_job_update(job)
    return ApplicationSdkUpdateBatchResponse(accepted=accepted, skipped=skipped)


@router.get(
    "/{application_ref}/connection-requirements",
    response_model=ApplicationConnectionRequirementsResponse,
    summary="Get App connection requirements",
    **operation_route("apps.connection_requirements"),
)
async def get_application_connection_requirements(
    application_ref: str,
    ctx: Context,
) -> ApplicationConnectionRequirementsResponse:
    """Return launch-safe connection readiness without credential values."""
    application = await get_application_or_404(ctx, application_ref)
    from src.services.solutions.connection_requirements import (
        list_installed_app_connection_requirements,
    )

    requirements = await list_installed_app_connection_requirements(ctx.db, application.id)
    return ApplicationConnectionRequirementsResponse(
        organization_id=application.organization_id,
        requirements=[
            ApplicationConnectionRequirementStatus(
                name=requirement.name,
                kind=requirement.kind,
                needs_admin_setup=requirement.needs_admin_setup,
            )
            for requirement in requirements
        ],
    )


@router.get(
    "/{application_ref}",
    response_model=ApplicationPublic,
    summary="Get application metadata",
    **operation_route("apps.get"),
)
async def get_application(
    application_ref: str,
    ctx: Context,
    user: CurrentUser,
    request: Request,
    launch: bool = Query(default=False, description="Record one production App launch"),
) -> ApplicationPublic:
    """Get application metadata by slug (globally unique)."""
    caller = await load_caller(ctx.db, user)
    repo = await _application_repository(ctx, caller)
    application = await get_application_or_404(ctx, application_ref)
    if launch and application.is_published:
        from src.services.usage_metering import record_app_open

        await record_app_open(
            ctx.db,
            application.id,
            application.organization_id,
            application.solution_id,
            user.user_id,
            session_id=request.headers.get("x-bifrost-app-session"),
        )
    current_sdk = await load_current_sdk_metadata()
    return await application_to_public(
        application,
        repo,
        current_sdk=current_sdk,
        include_repo_path=_can_view_application_repo_path(caller, application),
    )


@router.patch(
    "/{application_ref}",
    response_model=ApplicationPublic,
    summary="Update application metadata",
    **operation_route("apps.update"),
)
async def update_application(
    application_ref: UUID,
    data: ApplicationUpdate,
    ctx: Context,
    user: CurrentUser,
) -> ApplicationPublic:
    """Update application metadata and access control by ID."""
    app_id = application_ref
    await assert_entity_id_not_solution_managed(ctx.db, Application, app_id)
    existing = await get_application_for_write_or_404(ctx, app_id)
    caller = await load_caller(ctx.db, user)
    allow_scope_change = False
    if data.scope is not None:
        if data.scope == "global":
            target_org_id = None
        else:
            try:
                target_org_id = UUID(data.scope)
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Application scope must be an organization UUID or 'global'.",
                ) from exc
        if not user_reach(caller).covers(target_org_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="Access denied"
            )
        require_named_permission(caller, "apps.readwrite", existing.organization_id)
        require_named_permission(caller, "apps.readwrite", target_org_id)
        allow_scope_change = True
    repo = await _application_repository(ctx, caller, permission="apps.readwrite")

    try:
        application = await repo.update_application(
            app_id,
            data,
            updated_by=ctx.user.email,
            allow_scope_change=allow_scope_change,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(e),
        )
    except IntegrityError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Application with slug '{data.slug}' already exists",
        )

    if not application:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Application '{app_id}' not found",
        )
    # Emit event for real-time updates
    await publish_app_draft_update(
        app_id=str(application.id),
        user_id=str(user.user_id),
        user_name=user.name or user.email or "Unknown",
        entity_type="app",
        entity_id=str(application.id),
    )

    await emit_audit(
        ctx.db,
        "app.update",
        resource_type="application",
        resource_id=application.id,
        details={"name": application.name, "slug": application.slug},
    )

    current_sdk = await load_current_sdk_metadata()
    return await application_to_public(
        application,
        repo,
        current_sdk=current_sdk,
        include_repo_path=_can_view_application_repo_path(caller, application),
    )


@router.delete(
    "/{application_ref}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete application",
    **operation_route("apps.delete"),
)
async def delete_application(
    application_ref: UUID,
    ctx: Context,
    user: CurrentUser,
) -> None:
    """Delete an application by ID."""
    app_id = application_ref
    await assert_entity_id_not_solution_managed(ctx.db, Application, app_id)
    application = await get_application_for_write_or_404(ctx, app_id)
    active_deployment_id = application.active_deployment_id
    caller = await load_caller(ctx.db, user)
    repo = await _application_repository(ctx, caller, permission="apps.readwrite")
    success = await repo.delete_application(app_id)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Application '{app_id}' not found",
        )
    await emit_audit(
        ctx.db,
        "app.delete",
        resource_type="application",
        resource_id=app_id,
        details={"name": application.name, "slug": application.slug},
    )
    await ctx.db.commit()
    try:
        await ApplicationSourceArtifactStorage().delete_application_artifacts(app_id)
    except Exception:
        logger.warning(
            "Failed to remove retained App source artifacts for %s",
            log_safe(app_id),
            exc_info=True,
        )
    if active_deployment_id is not None:
        from src.services.solutions.app_build import SolutionAppBuilder

        try:
            await SolutionAppBuilder().delete_deployment(app_id, active_deployment_id)
        except Exception:
            logger.warning(
                "Failed to remove deleted App deployment %s",
                active_deployment_id,
                exc_info=True,
            )


# =============================================================================
# Draft Endpoints
# =============================================================================


@router.get(
    "/{app_id}/draft",
    response_model=ApplicationDefinition,
    summary="Get draft definition",
)
async def get_draft(
    app_id: UUID,
    ctx: Context,
    user: CurrentUser,
) -> ApplicationDefinition:
    """
    Get the current draft definition.

    Returns the draft files serialized as JSON.
    """
    caller = await load_caller(ctx.db, user)
    repo = await _application_repository(ctx, caller)
    app = await get_application_by_id_or_404(ctx, app_id, permission="apps.read")
    if app.repo_path is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This App's source is local. Use `bifrost app deploy`.",
        )
    export_data = await repo.export_application(app)
    return ApplicationDefinition(
        definition=export_data,
        version=0,  # Legacy field - deprecated
        is_live=False,
    )


@router.put(
    "/{app_id}/draft",
    response_model=ApplicationDefinition,
    summary="Save draft definition",
)
async def save_draft(
    app_id: UUID,
    data: ApplicationDraftSave,
    ctx: Context,
    user: CurrentUser,
) -> ApplicationDefinition:
    """
    Save a new draft definition.

    Replaces all existing draft files with the provided definition.
    """
    await assert_entity_id_not_solution_managed(ctx.db, Application, app_id)
    caller = await load_caller(ctx.db, user)
    repo = await _application_repository(ctx, caller, permission="apps.readwrite")
    app = await get_application_for_write_or_404(ctx, app_id)
    if app.repo_path is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This App has no server-side draft or editor.",
        )

    # Extract files from definition and update
    files_data = data.definition.get("files", [])
    await repo.update_draft_files(app, files_data)
    await ctx.db.flush()
    await ctx.db.refresh(app)
    return ApplicationDefinition(
        definition=data.definition,
        version=0,  # Legacy field - deprecated
        is_live=False,
    )


# =============================================================================
# Publish Endpoint
# =============================================================================


@router.post(
    "/{app_id}/deploy",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Deploy an App",
)
async def deploy_application(
    app_id: UUID,
    source: UploadFile = File(...),
    *,
    ctx: Context,
    user: CurrentUser,
    response: Response,
) -> PlatformJobAccepted:
    """Build local App source and atomically activate the resulting artifact.

    The raw upload is staged only for the platform job and is deleted whether
    the job succeeds or fails. Successful deployments retain a sanitized source
    archive beside the immutable compiled deployment artifact.
    """
    application = await get_application_for_write_or_404(ctx, app_id)
    if application.solution_id is not None or application.app_model != "standalone_v2":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only independently managed V2 Apps can be deployed with this command.",
        )

    job_id = uuid4()
    deployment_id = uuid4()
    storage = ApplicationDeployStorage(job_id)
    worker_owns_source = False
    tmp = tempfile.NamedTemporaryFile(
        prefix="bifrost-app-upload-", suffix=".zip", delete=False
    )
    tmp_path = Path(tmp.name)
    try:
        with tmp:
            while chunk := await source.read(8 * 1024 * 1024):
                tmp.write(chunk)
        input_sha256, _size = await storage.write_path(tmp_path)
        job, reused = await enqueue_platform_job(
            ctx.db,
            APPLICATION_DEPLOY_DEFINITION,
            ApplicationDeployPayload(
                application_id=application.id,
                deployment_id=deployment_id,
                input_sha256=input_sha256,
            ),
            job_id=job_id,
            dedupe_key=str(application.id),
            resource_lock_key=f"application:{application.id}",
            organization_id=application.organization_id,
            requested_by_user_id=user.user_id,
            requested_by_email=user.email,
            requested_by_name=user.name or user.email or "Unknown",
            resource_type="application",
            resource_id=str(application.id),
            title=f"Deploying {application.name}",
            action_url=f"/apps/{application.slug}",
            memory_profile_key=build_resource_memory_profile_key(
                APPLICATION_DEPLOY_DEFINITION.job_type, application.id
            ),
        )
        if reused:
            await storage.delete()
            if job.requested_by_user_id != str(user.user_id):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An App deployment is already in progress.",
                )
        if job.notification_id is None:
            try:
                await ensure_platform_job_notification(ctx.db, job)
            except Exception:
                logger.warning(
                    "App deploy queued without a progress notification",
                    extra={"platform_job_id": str(job.id)},
                    exc_info=True,
                )
        await ctx.db.commit()
        worker_owns_source = True
        await ctx.db.refresh(job)
        await publish_platform_job_update(job)
        response.headers["Location"] = f"/api/platform-jobs/{job.id}"
        return PlatformJobAccepted(
            job_id=job.id,
            notification_id=job.notification_id,
            status=job.status,
            reused=reused,
        )
    except Exception:
        # Once committed the worker owns deletion. Before that, avoid leaving
        # an unreferenced source object behind.
        if not worker_owns_source:
            try:
                await storage.delete()
            except Exception:
                logger.warning(
                    "Failed to clean rejected App source upload", exc_info=True
                )
        raise
    finally:
        tmp_path.unlink(missing_ok=True)


@router.get(
    "/{app_id}/source",
    response_class=StreamingResponse,
    summary="Download retained App source",
    responses={
        200: {"content": {"application/zip": {}}},
        409: {"description": "Retained source is unavailable"},
        503: {"description": "Retained source storage is unavailable"},
    },
)
async def download_application_source(
    app_id: UUID,
    ctx: Context,
    user: CurrentUser,
) -> StreamingResponse:
    application = await get_application_by_id_or_404(
        ctx, app_id, permission="apps.read"
    )
    if (
        application.solution_id is not None
        or application.app_model != "standalone_v2"
        or application.active_deployment_id is None
        or not sdk_source_available(application)
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Retained source is not available for this App.",
        )
    source = ApplicationSourceArtifactStorage()
    try:
        source_exists = await source.deployment_source_exists(
            application.id, application.active_deployment_id
        )
    except Exception as exc:
        logger.warning(
            "Retained App source availability check failed",
            extra={"application_id": str(application.id)},
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Retained source could not be accessed.",
        ) from exc
    if not source_exists:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Retained source is not available for this App.",
        )
    return StreamingResponse(
        source.iter_deployment_source(application.id, application.active_deployment_id),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{application.slug}-source.zip"'
            )
        },
    )


@router.post(
    "/{app_id}/sdk/update",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Enqueue an App SDK update",
)
async def update_application_sdk(
    app_id: UUID,
    *,
    ctx: Context,
    user: CurrentUser,
    response: Response,
) -> PlatformJobAccepted:
    application = await get_application_for_write_or_404(ctx, app_id)
    current_sdk = await load_current_sdk_metadata()
    reason = _sdk_update_action_skip_reason(application, current_sdk=current_sdk)
    if reason is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"App SDK update is not actionable: {reason}.",
        )
    accepted, job = await _enqueue_sdk_update_for_application(
        ctx=ctx,
        user=user,
        application=application,
        response=response,
    )
    await ctx.db.commit()
    await ctx.db.refresh(job)
    await publish_platform_job_update(job)
    return accepted


@router.post(
    "/{app_id}/publish",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Publish draft to live",
    **operation_route("apps.publish"),
)
async def publish_application(
    app_id: UUID,
    ctx: Context,
    user: CurrentUser,
    response: Response,
    data: ApplicationPublishRequest | None = None,
) -> PlatformJobAccepted:
    """
    Queue a durable publish of the current source.

    The platform scheduler rebuilds source into preview and only promotes the
    freshly generated bundle when that build succeeds. Read
    ``/api/platform-jobs/{id}`` or subscribe to the caller's notification
    WebSocket channel for progress. A repeated
    request while the same app is queued or running returns the existing
    operation instead of launching a conflicting publish.
    """
    # Publishing a solution-managed app is a deploy-owned action.
    await assert_entity_id_not_solution_managed(ctx.db, Application, app_id)
    application = await get_application_by_id_or_404(
        ctx, app_id, permission="apps.publish"
    )
    if application.app_model == "standalone_v2":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="V2 Apps are deployed, not published. Use `bifrost app deploy`.",
        )
    job, reused = await enqueue_platform_job(
        ctx.db,
        APPLICATION_PUBLISH_DEFINITION,
        ApplicationPublishPayload(
            application_id=application.id,
            message=data.message if data else None,
        ),
        dedupe_key=str(application.id),
        organization_id=application.organization_id,
        requested_by_user_id=user.user_id,
        requested_by_email=user.email,
        requested_by_name=user.name or user.email or "Unknown",
        resource_type="application",
        resource_id=str(application.id),
        title=f"Publishing {application.name}",
        action_url=f"/apps/{application.slug}/edit",
    )
    if reused and job.requested_by_user_id != str(user.user_id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An application publish is already in progress",
        )
    if job.notification_id is None:
        try:
            await ensure_platform_job_notification(ctx.db, job)
        except Exception:
            logger.warning(
                "Application publish queued without a progress notification",
                extra={"platform_job_id": str(job.id)},
                exc_info=True,
            )

    if not reused:
        await emit_audit(
            ctx.db,
            "app.publish",
            resource_type="application",
            resource_id=application.id,
            details={"name": application.name, "job_id": str(job.id)},
        )

    # Make the durable row visible to the scheduler only after its optional
    # notification ID is attached. This removes the claim-before-notification
    # race while still allowing publishes to proceed when Redis is unavailable.
    await ctx.db.commit()
    await ctx.db.refresh(job)
    await publish_platform_job_update(job)

    response.headers["Location"] = f"/api/platform-jobs/{job.id}"
    return PlatformJobAccepted(
        job_id=job.id,
        notification_id=job.notification_id,
        status=job.status,
        reused=reused,
    )


# =============================================================================
# Replace Endpoint
# =============================================================================


@router.post(
    "/{app_id}/replace",
    response_model=ApplicationPublic,
    summary="Repoint application source directory",
    **operation_route("apps.replace"),
)
async def replace_application_endpoint(
    app_id: UUID,
    data: ApplicationReplaceRequest,
    ctx: Context,
    user: CurrentUser,
) -> ApplicationPublic:
    """Update ``repo_path`` after source files have been moved/renamed.

    Validates that the new path is unique, non-nested with other apps, and has
    source files under it. ``force: true`` bypasses all three checks.
    """
    # Repointing a solution-managed app's source is a deploy-owned action.
    await assert_entity_id_not_solution_managed(ctx.db, Application, app_id)
    app = await get_application_for_write_or_404(ctx, app_id)
    if app.app_model == "standalone_v2":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="V2 App source is local and cannot be assigned an _repo path.",
        )
    caller = await load_caller(ctx.db, user)
    repo = await _application_repository(ctx, caller, permission="apps.readwrite")

    try:
        application = await repo.replace_application(
            app_id, data.repo_path, force=data.force
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    if application is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Application '{app_id}' not found",
        )

    await emit_audit(
        ctx.db,
        "app.replace",
        resource_type="application",
        resource_id=application.id,
        details={"name": application.name, "repo_path": application.repo_path},
    )

    current_sdk = await load_current_sdk_metadata()
    return await application_to_public(
        application,
        repo,
        current_sdk=current_sdk,
        include_repo_path=_can_view_application_repo_path(caller, application),
    )


@router.post(
    "/swap-slugs",
    response_model=ApplicationListResponse,
    summary="Atomically exchange two applications' slugs",
)
async def swap_application_slugs(
    data: ApplicationSwapSlugsRequest,
    ctx: Context,
    user: CurrentUser,
) -> ApplicationListResponse:
    """Swap two apps' slugs in one transaction (v1→v2 migration cutover).

    Gives the new (v2) app the live slug and parks the old (v1) app under the
    other slug, so bookmarks/links to ``/apps/{slug}`` keep working. Holds the
    slug advisory lock for both slugs, so it can't race a same-slug deploy or
    leave the live slug momentarily unowned.
    """
    # Slug is a deploy-owned property for solution-managed apps — refuse both.
    await assert_entity_id_not_solution_managed(ctx.db, Application, data.app_a)
    await assert_entity_id_not_solution_managed(ctx.db, Application, data.app_b)
    for app_id in (data.app_a, data.app_b):
        await get_application_for_write_or_404(ctx, app_id)
    caller = await load_caller(ctx.db, user)
    repo = await _application_repository(ctx, caller, permission="apps.readwrite")
    try:
        app_a, app_b = await repo.swap_slugs(data.app_a, data.app_b)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))

    current_sdk = await load_current_sdk_metadata()
    apps = [
        await application_to_public(
            app_a,
            repo,
            current_sdk=current_sdk,
            include_repo_path=_can_view_application_repo_path(caller, app_a),
        ),
        await application_to_public(
            app_b,
            repo,
            current_sdk=current_sdk,
            include_repo_path=_can_view_application_repo_path(caller, app_b),
        ),
    ]
    return ApplicationListResponse(applications=apps, total=len(apps))


# =============================================================================
# Validate Endpoint
# =============================================================================


@router.post(
    "/{app_id}/validate",
    response_model=AppValidationResponse,
    summary="Validate application files",
    **operation_route("apps.validate"),
)
async def validate_application(
    app_id: UUID,
    ctx: Context,
    user: CurrentUser,
) -> AppValidationResponse:
    """
    Run static analysis on application files.

    Checks for: unknown components, workflow ID format/existence,
    bad imports, forbidden patterns, required file structure.
    """
    from src.models.orm.file_index import FileIndex
    from src.models.orm.workflows import Workflow

    app = await get_application_by_id_or_404(ctx, app_id, permission="apps.read")
    if app.repo_path is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This App's source is local. Run validation in the local project.",
        )
    prefix = app.repo_prefix

    # Get all app files
    result = await ctx.db.execute(
        select(FileIndex.path, FileIndex.content).where(
            FileIndex.path.startswith(prefix)
        )
    )
    files = {row.path: row.content or "" for row in result.all()}

    errors: list[AppValidationIssue] = []
    warnings: list[AppValidationIssue] = []

    # standalone_v2 apps own their createRoot + router; the v1 _layout.tsx /
    # pages-routing convention (and its <Outlet /> requirement) does not apply.
    is_v2 = app.app_model == "standalone_v2"

    # Check required file structure (v1-only — v2 has no _layout/pages convention)
    if not is_v2:
        layout_path = f"{prefix}_layout.tsx"
        index_path = f"{prefix}pages/index.tsx"

        if layout_path not in files:
            errors.append(
                AppValidationIssue(
                    severity="error",
                    file="_layout.tsx",
                    message="Missing required _layout.tsx file",
                )
            )

        if index_path not in files:
            warnings.append(
                AppValidationIssue(
                    severity="warning",
                    file="pages/index.tsx",
                    message="Missing pages/index.tsx (home page)",
                )
            )

    # Get declared dependencies and track referenced ones
    declared_deps = app.dependencies or {}
    referenced_deps: set[str] = set()

    # Collect all compilable TSX/TS files
    compilable_files = []
    for full_path, content in files.items():
        rel_path = full_path[len(prefix) :]
        if rel_path.endswith(".tsx") or rel_path.endswith(".ts"):
            compilable_files.append(
                {"path": rel_path, "source": content, "full_path": full_path}
            )

    # Compile all files via the server-side compiler
    if compilable_files:
        from src.services.app_compiler import AppCompilerService

        compiler = AppCompilerService()
        compile_inputs = [
            {"path": f["path"], "source": f["source"]} for f in compilable_files
        ]
        compile_results = await compiler.compile_batch(compile_inputs)

        for comp_file, comp_result in zip(compilable_files, compile_results):
            rel_path = comp_file["path"]
            content = comp_file["source"]

            # Report compilation errors
            if not comp_result.success:
                errors.append(
                    AppValidationIssue(
                        severity="error",
                        file=rel_path,
                        message=f"Compilation failed: {comp_result.error}",
                    )
                )

            # Check for missing default export in pages and components
            if comp_result.success and comp_result.default_export is None:
                if rel_path.startswith("pages/") or rel_path.startswith("components/"):
                    errors.append(
                        AppValidationIssue(
                            severity="error",
                            file=rel_path,
                            message="Missing default export. Pages and components must have a default export (e.g., export default function MyComponent() { ... })",
                        )
                    )

            # Check _layout.tsx uses <Outlet /> not {children} (v1-only convention)
            if not is_v2 and rel_path == "_layout.tsx":
                if "{children}" in content and "Outlet" not in content:
                    errors.append(
                        AppValidationIssue(
                            severity="error",
                            file=rel_path,
                            message="Layout uses {children} but should use <Outlet /> for page routing. Replace {children} with <Outlet />.",
                        )
                    )

            # Check for forbidden patterns
            forbidden = [
                (r"\brequire\s*\(", "require() is not allowed"),
                (r"\bmodule\.exports\b", "module.exports is not allowed"),
            ]
            for pattern, msg in forbidden:
                for i, line in enumerate(content.split("\n"), 1):
                    if re.search(pattern, line) and not line.strip().startswith("//"):
                        errors.append(
                            AppValidationIssue(
                                severity="error",
                                file=rel_path,
                                message=msg,
                                line=i,
                            )
                        )

            referenced_deps |= extract_external_deps(content)

            # Check workflow IDs
            # Match useWorkflowQuery("...") and useWorkflowMutation("...")
            workflow_refs = re.findall(
                r'(?:useWorkflowQuery|useWorkflowMutation)\s*\(\s*["\']([^"\']+)["\']',
                content,
            )
            for wf_ref in workflow_refs:
                # Check UUID format
                try:
                    wf_uuid = UUID(wf_ref)
                except ValueError:
                    errors.append(
                        AppValidationIssue(
                            severity="error",
                            file=rel_path,
                            message=f"Workflow reference '{wf_ref}' is not a valid UUID. Use workflow IDs, not names.",
                        )
                    )
                    continue

                # Check workflow exists
                wf_result = await ctx.db.execute(
                    select(Workflow.id).where(
                        Workflow.id == wf_uuid,
                        Workflow.is_active == True,  # noqa: E712
                    )
                )
                if not wf_result.scalar_one_or_none():
                    errors.append(
                        AppValidationIssue(
                            severity="error",
                            file=rel_path,
                            message=f"Workflow '{wf_ref}' not found or inactive",
                        )
                    )

    # Check for missing/unused dependencies. Host-provided modules
    # (DEFAULT_EXTERNALS — react, lucide-react, sonner, etc.) are
    # resolved by the host import map and never need to appear in
    # `app.dependencies`, so subtract them before the missing check.
    from src.services.app_bundler import DEFAULT_EXTERNALS

    host_provided = set(DEFAULT_EXTERNALS)
    user_referenced = referenced_deps - host_provided
    for dep in user_referenced:
        if dep not in declared_deps:
            errors.append(
                AppValidationIssue(
                    severity="error",
                    file="dependencies",
                    message=f"Missing dependency: '{dep}' is imported but not declared in app dependencies",
                )
            )
    for dep in declared_deps:
        if dep not in user_referenced:
            warnings.append(
                AppValidationIssue(
                    severity="warning",
                    file="dependencies",
                    message=f"Unused dependency: '{dep}' is declared but not imported by any file",
                )
            )

    return AppValidationResponse(
        valid=len(errors) == 0,
        errors=errors,
        warnings=warnings,
    )


# =============================================================================
# Export/Import Endpoints
# =============================================================================


@router.get(
    "/{app_id}/export",
    response_model=ApplicationPublic,
    summary="Export application to JSON",
)
async def export_application(
    app_id: UUID,
    ctx: Context,
    user: CurrentUser,
    version_id: UUID | None = Query(
        default=None, description="Version UUID to export (defaults to draft)"
    ),
) -> ApplicationPublic:
    """
    Export full application to JSON for GitHub sync/portability.

    Returns the complete application structure including all files.
    Pass version_id to export a specific version, or omit to export draft.
    """
    caller = await load_caller(ctx.db, user)
    repo = await _application_repository(ctx, caller)
    application = await get_application_by_id_or_404(
        ctx, app_id, permission="apps.read"
    )
    export_data = await repo.export_application(application, version_id)
    export_data["repo_path"] = (
        export_data.get("repo_path")
        if _can_view_application_repo_path(caller, application)
        else None
    )

    return ApplicationPublic.model_validate(export_data)


# =============================================================================
# Rollback Endpoint
# =============================================================================


@router.post(
    "/{app_id}/rollback",
    response_model=ApplicationPublic,
    summary="Rollback to a previous version",
)
async def rollback_application(
    app_id: UUID,
    data: ApplicationRollbackRequest,
    ctx: Context,
    user: CurrentUser,
) -> ApplicationPublic:
    """
    Rollback the application's active (live) version to a previous version.

    Sets the specified version as the new active version.
    The draft version remains unchanged.
    """
    # Version rollback of a solution-managed app is a deploy-owned action.
    await assert_entity_id_not_solution_managed(ctx.db, Application, app_id)
    caller = await load_caller(ctx.db, user)
    repo = await _application_repository(ctx, caller, permission="apps.readwrite")
    application = await get_application_for_write_or_404(ctx, app_id)

    try:
        await repo.rollback_to_version(application, data.version_id)
        await ctx.db.flush()
        await ctx.db.refresh(application)
        logger.info(
            f"Rolled back application {log_safe(app_id)} to version {log_safe(data.version_id)}"
        )
        current_sdk = await load_current_sdk_metadata()
        return await application_to_public(
            application,
            repo,
            current_sdk=current_sdk,
            include_repo_path=_can_view_application_repo_path(caller, application),
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


# =============================================================================
# Logo Endpoints
# =============================================================================


@router.post(
    "/{app_id}/logo",
    summary="Upload application logo",
)
async def upload_application_logo(
    app_id: UUID,
    ctx: Context,
    file: UploadFile = File(..., description="Logo image (PNG/JPEG/SVG, ≤5MB)"),
) -> dict:
    """Upload a square logo for an application.

    Requires the same permissions as updating the application.
    """
    await assert_entity_id_not_solution_managed(ctx.db, Application, app_id)
    application = await get_application_for_write_or_404(ctx, app_id)

    content = await file.read()
    try:
        processed = await asyncio.to_thread(
            process_logo, content, file.content_type or ""
        )
    except LogoProcessingError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    application.logo_data = processed.original_data
    application.logo_content_type = processed.original_content_type
    application.logo_thumbnail_data = processed.thumbnail_data
    application.logo_thumbnail_content_type = processed.thumbnail_content_type
    application.logo_thumbnail_version = processed.thumbnail_version
    await ctx.db.commit()
    return {"ok": True}


@router.get(
    "/{app_id}/logo",
    summary="Get application logo",
    responses={
        200: {
            "content": {
                "image/webp": {},
                "image/png": {},
                "image/jpeg": {},
                "image/svg+xml": {},
            }
        },
        404: {"description": "No logo set"},
    },
)
async def get_application_logo(
    app_id: UUID,
    ctx: Context,
) -> Response:
    application = await get_application_by_id_or_404(ctx, app_id)
    if not application.logo_data:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Logo not set",
        )
    thumbnail_ready = bool(
        application.logo_thumbnail_data and application.logo_thumbnail_version
    )
    headers = (
        {
            "Cache-Control": "private, max-age=31536000, immutable",
            "ETag": f'"{application.logo_thumbnail_version}"',
        }
        if thumbnail_ready
        else {"Cache-Control": "no-store"}
    )
    return Response(
        content=application.logo_thumbnail_data or application.logo_data,
        media_type=(
            application.logo_thumbnail_content_type
            or application.logo_content_type
            or "application/octet-stream"
        ),
        headers=headers,
    )


@router.delete(
    "/{app_id}/logo",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete application logo",
)
async def delete_application_logo(
    app_id: UUID,
    ctx: Context,
) -> Response:
    await assert_entity_id_not_solution_managed(ctx.db, Application, app_id)
    application = await get_application_for_write_or_404(ctx, app_id)
    application.logo_data = None
    application.logo_content_type = None
    application.logo_thumbnail_data = None
    application.logo_thumbnail_content_type = None
    application.logo_thumbnail_version = None
    await ctx.db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
