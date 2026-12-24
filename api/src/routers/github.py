"""
GitHub Integration Router

Git/GitHub integration for workspace sync.
Provides endpoints for connecting to repos, syncing, and configuration management.
"""

import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Request, HTTPException, Query, Response, status
from shared import github_git_app
from shared.solution_git_sources import authorize_source_scope, query_scope
from shared.models import (
    GitAppAuthorizeResponse, GitAppCallbackRequest, GitAppConnectionRequest, GitAppExistingRequest, GitAppInstallationRequest,
    GitAppManifestRequest, GitAppManifestResponse, GitAppRepositoryRequest,
    GitAppAuthorizeRequest, GitAppSetupHistory, GitAppSetupRequest, GitAppSetupResponse,
    GitAppReuseRequest, GitAppWebhookSetupRequest, GitAppWebhookSetupResponse,
    GitHubConnectionUpdate, GitHubConnections, GitHubWorkspaceConnectionRequest,
    SolutionTokenRequest,
    SolutionGitSource, SolutionGitSources,
)

from src.models.contracts.github import GitHubInstallationSettings
from src.core.auth import Context, CurrentActiveUser
from src.services.authorization.enforce import (
    authorize_operation,
    load_caller,
    permitted_organizations,
    user_reach,
)
from src.services.authorization.evaluator import GLOBAL
from src.core.database import get_db_context
from src.core.db_deps import DbSession
from src.core.rate_limit import rate_limit
from src.services import github_webhook
from src.models import (
    CommitHistoryResponse,
    CommitInfo,
    CommitRequest,
    CreateRepoRequest,
    CreateRepoResponse,
    DiffRequest,
    DiscardRequest,
    GitHubBranchesResponse,
    GitHubBranchInfo,
    GitHubConfigResponse,
    GitHubRepoInfo,
    GitHubReposResponse,
    GitOpRequest,
    SyncRequest,
    SyncResult,
    GitRefreshStatusResponse,
    RepoStatusResponse,
    ResolveRequest,
    ValidateTokenRequest,
)
from src.jobs.platform.git_operation import (
    GIT_OPERATION_DEFINITION,
    GitOperationPayload,
    WORKSPACE_MUTATION_RESOURCE_LOCK_KEY,
    _github_remote_url,
)
from src.models.contracts.github import (
    GitConnectPreview,
    GitConnectPreviewRequest,
    GitConnectRequest,
)
from src.models.contracts.platform_jobs import PlatformJobAccepted, PlatformJobStatus
from src.models.orm.platform_jobs import PlatformJob
from src.services.git_repo_manager import GitRepoManager
from src.services.github_api import GitHubAPIClient, GitHubAPIError
from src.services.github_config import (
    GitHubConnectionAlreadyConfigured,
    delete_github_config,
    ensure_github_token_setup_available,
    get_github_config,
    save_github_config,
)
from src.services.github_sync import (
    GitConnectDecisionError,
    GitConnectPreviewError,
    GitHubSyncService,
    redact_token,
    resolve_connect_items,
)
from src.services.platform_jobs import (
    enqueue_platform_job,
    ensure_platform_job_notification,
    publish_platform_job_update,
)

logger = logging.getLogger(__name__)

async def _authorize_global_route(
    request: Request, user: CurrentActiveUser, db: DbSession
) -> None:
    await authorize_operation(
        db, user, f"{request.method} {request.scope['route'].path}", GLOBAL
    )

router = APIRouter(prefix="/api/github", tags=["GitHub"], dependencies=[Depends(_authorize_global_route)])
webhook_router = APIRouter(prefix="/api/github", tags=["GitHub"])


def _credential_provider(db, config):
    return github_git_app.credential_provider(db, config)


def _github_client(db, config):
    return GitHubAPIClient(config.token, token_provider=_credential_provider(db, config), installation_auth=config.auth_kind == "app")


@router.get("/app/setup", response_model=GitAppSetupHistory | None)
async def get_app_setup(user: CurrentActiveUser, ctx: Context, db: DbSession, purpose: Literal["workspace", "solution"] = "workspace"):
    return await github_git_app.latest_setup(db, str(user.user_id), ctx.org_id, purpose)


@router.delete("/app/setup/{setup_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_app_setup(setup_id: uuid.UUID, user: CurrentActiveUser, ctx: Context, db: DbSession):
    await github_git_app.delete_setup(db, setup_id, user_id=str(user.user_id), scope=ctx.org_id)


@router.post("/app/manifest", response_model=GitAppManifestResponse)
async def start_app_manifest(body: GitAppManifestRequest, user: CurrentActiveUser, ctx: Context, db: DbSession):
    if body.purpose == "solution":
        target_scope = body.organization_id if "organization_id" in body.model_fields_set else ctx.org_id
        await authorize_source_scope(db, user, target_scope)
        if body.connect_installations and body.allow_workspace_write and target_scope != ctx.org_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Workspace Sync requires a connection in the current organization.")
    return await github_git_app.start_manifest(db, body, str(user.user_id), ctx.org_id)


@router.post("/app/existing", response_model=GitAppSetupResponse)
async def configure_existing_app(body: GitAppExistingRequest, user: CurrentActiveUser, ctx: Context, db: DbSession):
    target_scope = body.organization_id if "organization_id" in body.model_fields_set else ctx.org_id
    if body.purpose == "solution":
        await authorize_source_scope(db, user, target_scope)
        if body.connect_installations and body.allow_workspace_write and target_scope != ctx.org_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Workspace Sync requires a connection in the current organization.")
    return await github_git_app.existing_app(db, {"id": body.app_id, "client_id": body.client_id,
        "private_key": body.private_key.get_secret_value(), "client_secret": body.client_secret.get_secret_value()}, str(user.user_id), ctx.org_id, body.purpose, source_scope=target_scope,
        allow_workspace_write=body.allow_workspace_write, connect_installations=body.connect_installations)


@router.post("/app/manifest/complete", response_model=GitAppSetupResponse)
async def finish_app_manifest(body: GitAppCallbackRequest, user: CurrentActiveUser, ctx: Context, db: DbSession):
    return await github_git_app.complete_manifest(db, body.code, body.state, str(user.user_id), ctx.org_id)


@router.post("/app/authorize", response_model=GitAppAuthorizeResponse)
async def authorize_app(body: GitAppAuthorizeRequest, user: CurrentActiveUser, ctx: Context, db: DbSession):
    return GitAppAuthorizeResponse(authorization_url=await github_git_app.authorize_setup(
        db, body.setup_id, str(user.user_id), ctx.org_id, replacement=body.replacement,
        installation_state=body.installation_state, connect_installations=body.connect_installations,
        authorize_connection_scope=lambda scope: authorize_source_scope(db, user, scope),
    ))


@router.post("/app/authorize/complete", response_model=GitAppSetupResponse)
async def finish_app_authorization(body: GitAppCallbackRequest, user: CurrentActiveUser, ctx: Context, db: DbSession):
    caller = await load_caller(db, user)
    return await github_git_app.complete_authorization(
        db, body.code, body.state, str(user.user_id), ctx.org_id,
        can_repair_webhook=caller.is_platform_admin and not caller.is_execution_credential,
        authorize_connection_scope=lambda scope: authorize_source_scope(db, user, scope),
        updated_by=user.email,
    )


@router.post("/app/installations", response_model=GitAppSetupResponse)
async def refresh_app_installations(body: GitAppSetupRequest, user: CurrentActiveUser, ctx: Context, db: DbSession):
    return await github_git_app.refresh_installations(
        db, body.setup_id, str(user.user_id), ctx.org_id,
        authorize_connection_scope=lambda scope: authorize_source_scope(db, user, scope),
        updated_by=user.email,
    )


@router.post("/app/repositories", response_model=GitAppSetupResponse)
async def app_repositories(body: GitAppInstallationRequest, user: CurrentActiveUser, ctx: Context, db: DbSession):
    return await github_git_app.setup_repositories(db, body.setup_id, body.installation_id, str(user.user_id), ctx.org_id)


@router.post("/app/select", response_model=GitAppSetupResponse)
async def select_app_repository(body: GitAppRepositoryRequest, user: CurrentActiveUser, ctx: Context, db: DbSession):
    _, setup = await github_git_app._row(db, body.setup_id, str(user.user_id), ctx.org_id)
    if setup.get("purpose") == "solution":
        await authorize_source_scope(db, user, uuid.UUID(setup["source_scope"]) if setup.get("source_scope") else None)
    return await github_git_app.select_repository(db, body.setup_id, body.installation_id, body.repository_id, str(user.user_id), ctx.org_id, user.email, body.name)


@router.post("/app/reuse", response_model=GitAppSetupResponse)
async def reuse_solution_app(body: GitAppReuseRequest, user: CurrentActiveUser, ctx: Context, db: DbSession):
    from shared.solution_git_sources import reuse_app
    target_scope = body.organization_id if "organization_id" in body.model_fields_set else ctx.org_id
    await authorize_source_scope(db, user, target_scope)
    if body.repair_webhook:
        caller = await load_caller(db, user)
        if not body.sync_installed_accounts or not caller.is_platform_admin or caller.is_execution_credential:
            raise HTTPException(403, "App webhook recovery requires administrator authorization.")
    return await reuse_app(db, body.source_id, str(user.user_id), ctx.org_id, target_scope,
                           sync_installed_accounts=body.sync_installed_accounts, repair_webhook=body.repair_webhook)


@router.post("/app/webhook", response_model=GitAppWebhookSetupResponse)
async def configure_app_webhook(
    body: GitAppWebhookSetupRequest,
    user: CurrentActiveUser,
    ctx: Context,
    db: DbSession,
) -> GitAppWebhookSetupResponse:
    scope = body.organization_id if "organization_id" in body.model_fields_set else ctx.org_id
    await authorize_source_scope(db, user, scope)
    source, webhook_url = await github_git_app.configure_source_webhook(
        db, body.source_id, scope, body.webhook_secret.get_secret_value()
    )
    return GitAppWebhookSetupResponse(source=source, webhook_url=webhook_url)


@router.post("/connections/app", response_model=SolutionGitSource)
async def save_app_connection(
    body: GitAppConnectionRequest, user: CurrentActiveUser, ctx: Context, db: DbSession,
) -> SolutionGitSource:
    """Save an authorized installation without binding a feature."""
    await authorize_source_scope(db, user, body.organization_id)
    return await github_git_app.save_installation(db, body, str(user.user_id), ctx.org_id, user.email)


@router.post("/connections/token", response_model=SolutionGitSource)
async def connect_solution_token(
    body: SolutionTokenRequest,
    user: CurrentActiveUser,
    ctx: Context,
    db: DbSession,
) -> SolutionGitSource:
    from shared.solution_git_sources import save_token_source

    scope = body.organization_id if "organization_id" in body.model_fields_set else ctx.org_id
    await authorize_source_scope(db, user, scope)
    return await save_token_source(db, body, scope, user.email)


@router.get("/app/solution-sources", response_model=SolutionGitSources)
async def get_solution_sources(user: CurrentActiveUser, ctx: Context, db: DbSession, organization_id: str | None = None):
    from shared.solution_git_sources import list_sources
    scope = query_scope(organization_id, ctx.org_id)
    await authorize_source_scope(db, user, scope)
    return SolutionGitSources(sources=await list_sources(db, scope))


@router.get("/connections", response_model=GitHubConnections)
async def get_connections(
    user: CurrentActiveUser,
    ctx: Context,
    db: DbSession,
    organization_id: str | None = None,
    all_scopes: bool = False,
):
    """List non-secret connection inventory; workspace entries are informational only."""
    from shared.solution_git_sources import (
        list_connections,
        list_connections_in_authorized_scopes,
        discover_installations,
        reconcile_connection_access,
    )
    if all_scopes:
        caller = await load_caller(db, user)
        connections = await list_connections_in_authorized_scopes(
            db,
            permitted_organizations(caller, "solutions.readwrite"),
            user_reach(caller),
            ctx.org_id,
        )
        access = await reconcile_connection_access(db, connections)
        # A scoped Solution permission alone cannot expose other tenants' installations.
        installations = await discover_installations(db, connections, access) if (
            caller.is_platform_admin and not caller.is_execution_credential
        ) else {}
        return GitHubConnections(
            connections=connections, access=access, installations=installations,
        )
    scope = query_scope(organization_id, ctx.org_id)
    await authorize_source_scope(db, user, scope)
    return GitHubConnections(connections=await list_connections(db, scope))


@router.patch("/connections/{source_id}", response_model=SolutionGitSource)
async def rename_connection(source_id: uuid.UUID, body: GitHubConnectionUpdate, user: CurrentActiveUser, ctx: Context, db: DbSession, organization_id: str | None = None):
    from shared.solution_git_sources import rename_source
    scope = query_scope(organization_id, ctx.org_id)
    await authorize_source_scope(db, user, scope)
    return await rename_source(db, source_id, scope, body.name, user.email)


@router.get("/connections/{source_id}/installation", response_model=GitHubInstallationSettings)
async def connection_installation_settings(
    source_id: uuid.UUID, user: CurrentActiveUser, ctx: Context, db: DbSession, organization_id: str | None = None,
) -> GitHubInstallationSettings:
    from shared.solution_git_sources import installation_settings_url

    scope = query_scope(organization_id, ctx.org_id)
    await authorize_source_scope(db, user, scope)
    return GitHubInstallationSettings(url=await installation_settings_url(db, source_id, scope, ctx.org_id))


@router.post("/connections/{source_id}/workspace", response_model=GitAppSetupResponse)
async def workspace_setup_from_connection(
    source_id: uuid.UUID,
    body: GitHubWorkspaceConnectionRequest,
    user: CurrentActiveUser,
    ctx: Context,
    db: DbSession,
    organization_id: str | None = None,
):
    """Bind an explicit write-enabled connection to the current Workspace setup flow."""
    from shared.solution_git_sources import workspace_setup_from_source

    scope = query_scope(organization_id, ctx.org_id)
    if scope != ctx.org_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Choose a connection in the current Workspace scope.")
    await authorize_source_scope(db, user, scope)
    return await workspace_setup_from_source(db, source_id, scope, body.repository, str(user.user_id))


@router.delete("/app/solution-sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_solution_source(source_id: uuid.UUID, user: CurrentActiveUser, ctx: Context, db: DbSession, organization_id: str | None = None):
    from shared.solution_git_sources import disable_source
    scope = query_scope(organization_id, ctx.org_id)
    await authorize_source_scope(db, user, scope)
    await disable_source(db, source_id, scope, user.email)


@router.delete("/app/solution-sources/{source_id}/credentials", status_code=status.HTTP_204_NO_CONTENT)
async def remove_solution_source_credentials(source_id: uuid.UUID, user: CurrentActiveUser, ctx: Context, db: DbSession, organization_id: str | None = None):
    from shared.solution_git_sources import remove_source
    scope = query_scope(organization_id, ctx.org_id)
    await authorize_source_scope(db, user, scope)
    await remove_source(db, source_id, scope)


@webhook_router.post(
    "/webhook", status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(rate_limit("github-webhook", max_requests=1200))],
)
async def receive_github_webhook(request: Request, db: DbSession) -> Response:
    """Authenticate supported GitHub App deliveries before Solution automation."""
    await github_webhook.receive(request, db)
    return Response(status_code=status.HTTP_202_ACCEPTED)


# =============================================================================
# Helper Functions
# =============================================================================


def _extract_repo_from_url(repo_url: str) -> str:
    """Extract owner/repo from GitHub URL."""
    if repo_url.startswith("https://github.com/"):
        return repo_url.replace("https://github.com/", "").rstrip(".git")
    return repo_url


def _normalize_connect_repository_url(repository_url: str) -> str:
    """Accept GitHub owner/repo shorthand without permitting arbitrary remotes."""
    candidate = repository_url.strip().removesuffix(".git")
    if not candidate.startswith("http"):
        candidate = f"https://github.com/{candidate}"
    prefix = "https://github.com/"
    repository = candidate.removeprefix(prefix).strip("/")
    if (
        not candidate.startswith(prefix)
        or len(repository.split("/")) != 2
        or not all(repository.split("/"))
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="repository_url must be a GitHub HTTPS repository URL",
        )
    return f"{prefix}{repository}"


async def _enqueue_git_operation(
    db: DbSession,
    *,
    operation: Literal[
        "fetch", "status", "commit", "sync", "resolve", "discard", "abort_merge", "diff", "connect"
    ],
    organization_id,
    user: CurrentActiveUser,
    job_id: uuid.UUID | None,
    options: dict | None = None,
    response: Response | None = None,
    ensure_notification: bool = False,
) -> PlatformJobAccepted:
    """Enqueue one Git operation through the shared durable job transport."""
    config = await get_github_config(db, organization_id)
    options = {**(options or {}), "connection_generation": config.generation if config else None,
               "connection_repository": config.repo_url if config else None}
    job, reused = await enqueue_platform_job(
        db,
        GIT_OPERATION_DEFINITION,
        GitOperationPayload(
            operation=operation,
            organization_id=organization_id,
            options=options or {},
        ),
        dedupe_key=str(job_id) if job_id else None,
        resource_lock_key=WORKSPACE_MUTATION_RESOURCE_LOCK_KEY,
        priority=500,
        organization_id=organization_id,
        requested_by_user_id=user.user_id,
        requested_by_email=user.email,
        requested_by_name=user.email,
        resource_type="workspace",
        resource_id="git",
        title=operation.replace("_", " ").title(),
        action_url="/git",
        job_id=job_id,
    )
    if ensure_notification and job.notification_id is None:
        await ensure_platform_job_notification(db, job)
    await db.commit()
    await publish_platform_job_update(job)
    if response is not None:
        response.headers["Location"] = f"/api/platform-jobs/{job.id}"
    return PlatformJobAccepted(
        job_id=job.id,
        status=PlatformJobStatus(job.status),
        reused=reused,
        notification_id=job.notification_id,
    )


# =============================================================================
# GitHub Configuration Endpoints
# =============================================================================


@router.get(
    "/config",
    response_model=GitHubConfigResponse,
    summary="Get GitHub configuration",
    description="Retrieve current GitHub integration configuration",
)
async def get_config_endpoint(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> GitHubConfigResponse:
    """Get current GitHub configuration."""
    try:
        config = await get_github_config(db, ctx.org_id)

        if not config:
            return GitHubConfigResponse(
                configured=False,
                token_saved=False,
                repo_url=None,
                branch=None,
                backup_path=None,
            )

        return GitHubConfigResponse(
            configured=bool(config.repo_url),
            token_saved=config.has_credentials,
            auth_kind=config.auth_kind,
            app_name=config.app.get("name"),
            repo_url=config.repo_url,
            branch=config.branch,
            backup_path=None,
        )

    except Exception as e:
        logger.exception(f"Failed to get GitHub config: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get GitHub configuration",
        )


@router.get(
    "/status",
    response_model=GitRefreshStatusResponse,
    summary="Get GitHub sync status",
    description="Get current GitHub repository connection and sync status",
)
async def get_github_status(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> GitRefreshStatusResponse:
    """
    Get current GitHub status for the Source Control panel.

    Returns basic status information about GitHub configuration.
    For detailed sync preview (files to pull/push), use GET /api/github/sync.
    """
    try:
        config = await get_github_config(db, ctx.org_id)

        if not config or not config.has_credentials:
            # Not configured
            return GitRefreshStatusResponse(
                success=True,
                initialized=False,
                configured=False,
                current_branch=None,
                changed_files=[],
                conflicts=[],
                merging=False,
                commits_ahead=0,
                commits_behind=0,
                commit_history=[],
                last_synced=None,
                error=None,
            )

        if not config.repo_url:
            # Token saved but repo not configured
            return GitRefreshStatusResponse(
                success=True,
                initialized=False,
                configured=False,
                current_branch=None,
                changed_files=[],
                conflicts=[],
                merging=False,
                commits_ahead=0,
                commits_behind=0,
                commit_history=[],
                last_synced=None,
                error=None,
            )

        # Fully configured
        return GitRefreshStatusResponse(
            success=True,
            initialized=True,
            configured=True,
            current_branch=config.branch,
            changed_files=[],
            conflicts=[],
            merging=False,
            commits_ahead=0,
            commits_behind=0,
            commit_history=[],
            last_synced=config.last_synced_at,
            error=None,
        )

    except Exception as e:
        logger.exception(f"Failed to get GitHub status: {e}", exc_info=True)
        return GitRefreshStatusResponse(
            success=False,
            initialized=False,
            configured=False,
            current_branch=None,
            changed_files=[],
            conflicts=[],
            merging=False,
            commits_ahead=0,
            commits_behind=0,
            commit_history=[],
            last_synced=None,
            error=str(e),
        )


@router.get(
    "/repo-status",
    response_model=RepoStatusResponse,
    summary="Fast repo status for CLI push pre-check",
    description="Check if platform has uncommitted changes and if git is configured",
)
async def get_repo_status(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> RepoStatusResponse:
    """Fast repo status check used by CLI push to gate on dirty state."""
    from src.core.repo_dirty import get_repo_dirty_since

    config = await get_github_config(db, ctx.org_id)
    dirty_since = await get_repo_dirty_since()
    return RepoStatusResponse(
        git_configured=config is not None and bool(config.repo_url),
        dirty=dirty_since is not None,
        dirty_since=dirty_since,
    )


@router.post(
    "/validate",
    response_model=GitHubReposResponse,
    summary="Validate GitHub token",
    description="Validate GitHub token and save to database, returns accessible repositories",
)
async def validate_github_token(
    request: ValidateTokenRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> GitHubReposResponse:
    """Validate GitHub token, save to database, and list repositories."""
    try:
        if not request.token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GitHub token required",
            )

        await ensure_github_token_setup_available(db, ctx.org_id)
        logger.info("Validating GitHub token")

        # Test the token by listing repositories
        client = GitHubAPIClient(request.token)
        repo_list = await client.list_repositories()

        # Convert to GitHubRepoInfo models
        repositories = [
            GitHubRepoInfo(
                name=r["name"],
                full_name=r["full_name"],
                description=r["description"],
                url=r["url"],
                private=r["private"],
            )
            for r in repo_list
        ]

        # Save token to database (repo_url=None indicates not configured yet)
        await save_github_config(
            db=db,
            org_id=ctx.org_id,
            token=request.token,
            repo_url=None,
            branch="main",
            updated_by=user.email,
        )

        logger.info("GitHub token validated and saved successfully")

        return GitHubReposResponse(
            repositories=repositories,
            detected_repo=None,
        )

    except GitHubConnectionAlreadyConfigured as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    except GitHubAPIError as e:
        logger.exception(f"GitHub API error validating token: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"GitHub token validation failed (HTTP {e.status_code}): {e.message}"
                if e.status_code is not None
                else f"GitHub token validation failed: {e.message}"
            ),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Failed to validate GitHub token: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to validate GitHub token: {str(e)}",
        )


@router.get(
    "/repositories",
    response_model=GitHubReposResponse,
    summary="List GitHub repositories",
    description="List accessible repositories using the saved GitHub token",
)
async def list_github_repos(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> GitHubReposResponse:
    """List user's GitHub repositories using saved token."""
    try:
        config = await get_github_config(db, ctx.org_id)

        if not config or not config.has_credentials:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GitHub token not found. Please validate your token first.",
            )

        client = _github_client(db, config)
        repo_list = await client.list_repositories()

        repositories = [
            GitHubRepoInfo(
                name=r["name"],
                full_name=r["full_name"],
                description=r["description"],
                url=r["url"],
                private=r["private"],
            )
            for r in repo_list
        ]

        return GitHubReposResponse(repositories=repositories, detected_repo=None)

    except GitHubAPIError as e:
        logger.exception(f"GitHub API error listing repositories: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"GitHub API error: {e.message}",
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Failed to list repositories: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list repositories",
        )


@router.get(
    "/branches",
    response_model=GitHubBranchesResponse,
    summary="List repository branches",
    description="List branches in a GitHub repository using saved token",
)
async def list_github_branches(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    repo: str = Query(..., description="Repository full name (owner/repo)"),
    app_setup_id: uuid.UUID | None = None,
) -> GitHubBranchesResponse:
    """List branches in a repository using saved token."""
    try:
        if not repo:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Repository name required",
            )

        config = (await github_git_app.pending_config(db, app_setup_id, str(user.user_id), ctx.org_id)
                  if app_setup_id else await get_github_config(db, ctx.org_id))

        if not config or not config.has_credentials:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GitHub token not found. Please validate your token first.",
            )

        client = _github_client(db, config)
        branch_list = await client.list_branches(repo)

        branches = [
            GitHubBranchInfo(
                name=b["name"],
                protected=b["protected"],
                commit_sha=b["commit_sha"],
            )
            for b in branch_list
        ]

        return GitHubBranchesResponse(branches=branches)

    except GitHubAPIError as e:
        logger.exception(f"GitHub API error listing branches: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"GitHub API error: {e.message}",
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Failed to list branches: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list branches",
        )


@router.post(
    "/create-repository",
    response_model=CreateRepoResponse,
    summary="Create GitHub repository",
    description="Create a new GitHub repository using saved token",
)
async def create_github_repository(
    request: CreateRepoRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> CreateRepoResponse:
    """Create new GitHub repository."""
    try:
        config = await get_github_config(db, ctx.org_id)

        if config and config.auth_kind == "app":
            raise HTTPException(400, "Create the repository in GitHub, then grant the App access to it.")

        if not config or not config.has_credentials:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GitHub token not found. Please validate your token first.",
            )

        client = _github_client(db, config)
        result = await client.create_repository(
            name=request.name,
            description=request.description,
            private=request.private,
            organization=request.organization,
        )

        return CreateRepoResponse(**result)

    except GitHubAPIError as e:
        logger.exception(f"GitHub API error creating repository: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Failed to create repository: {e.message}",
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Failed to create repository: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to create repository",
        )


@router.post(
    "/disconnect",
    summary="Disconnect GitHub integration",
    description="Remove GitHub integration configuration",
)
async def disconnect_github(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> dict:
    """Disconnect GitHub integration."""
    try:
        # Authorization has finished; release its connection before storage I/O.
        await db.commit()
        await GitRepoManager().remove_stored_credentials()
        async with get_db_context() as delete_db:
            await delete_github_config(delete_db, ctx.org_id)

        logger.info("GitHub integration disconnected")

        return {"success": True, "message": "GitHub integration disconnected"}

    except Exception as e:
        logger.exception(f"Failed to disconnect GitHub: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to disconnect GitHub",
        )


# =============================================================================
# Commit History Endpoint
# =============================================================================


@router.get(
    "/commits",
    response_model=CommitHistoryResponse,
    summary="Get commit history",
    description="Get commit history with pagination",
)
async def get_commits(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    limit: int = Query(20, description="Number of commits to return"),
    offset: int = Query(0, description="Offset for pagination"),
) -> CommitHistoryResponse:
    """
    Get commit history with pagination support.

    Uses GitHub API directly to fetch commits from the configured repository.
    """
    try:
        config = await get_github_config(db, ctx.org_id)

        if not config or not config.has_credentials:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GitHub token not found. Please validate your token first.",
            )

        if not config.repo_url:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="GitHub repository not configured.",
            )

        repo = _extract_repo_from_url(config.repo_url)
        client = _github_client(db, config)

        # Calculate pagination - GitHub uses page-based, we expose offset-based
        page = (offset // limit) + 1 if limit > 0 else 1
        per_page = min(limit, 100)  # GitHub max is 100

        github_commits = await client.list_commits(
            repo=repo,
            sha=config.branch,
            per_page=per_page,
            page=page,
        )

        # Map GitHub API response to our CommitInfo model
        commits = [
            CommitInfo(
                sha=c.sha,
                message=c.commit.message.split("\n")[0],  # First line only
                author=c.commit.author.name,
                timestamp=c.commit.author.date,
                is_pushed=True,
            )
            for c in github_commits
        ]

        has_more = len(github_commits) == per_page

        return CommitHistoryResponse(
            commits=commits,
            total_commits=offset + len(commits) + (1 if has_more else 0),
            has_more=has_more,
        )

    except GitHubAPIError as e:
        logger.exception(f"GitHub API error getting commits: {e}")
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"GitHub API error: {e.message}",
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error getting commits: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get commit history",
        )


# =============================================================================
# Desktop-Style Git Operations
# =============================================================================


@router.post(
    "/connect/preview",
    response_model=GitConnectPreview,
    summary="Preview first workspace Git connection",
)
async def preview_git_connect(
    body: GitConnectPreviewRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> GitConnectPreview:
    """Compare the detached workspace with a remote branch without changing either."""
    config = (await github_git_app.pending_config(db, body.app_setup_id, str(user.user_id), ctx.org_id)
              if body.app_setup_id else await get_github_config(db, ctx.org_id))
    if config is None or not config.has_credentials:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="GitHub token not found. Please validate your token first.",
        )
    if config.repo_url and not body.app_setup_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="GitHub is already connected; disconnect it before connecting another repository.",
        )
    repository_url = _normalize_connect_repository_url(body.repository_url)
    if body.app_setup_id and config.repo_url != repository_url:
        raise HTTPException(403, "Select the verified App repository before connecting.")
    service = GitHubSyncService(
        db,
        repo_url=_github_remote_url(config, repository_url),
        branch=body.branch,
        token=config.token,
        token_provider=_credential_provider(db, config),
        app_setup_id=body.app_setup_id,
        app_auth=config.auth_kind == "app",
    )
    try:
        return await service.preview_connect(
            repository_url,
            body.branch,
            requested_by_user_id=str(user.user_id),
            organization_id=str(ctx.org_id) if ctx.org_id else None,
        )
    except GitConnectPreviewError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=redact_token(str(exc), config.token),
        ) from exc


@router.post(
    "/connect",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue reviewed first workspace Git connection",
)
async def enqueue_git_connect(
    body: GitConnectRequest,
    response: Response,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> PlatformJobAccepted:
    """Validate a requester-bound preview, then run it through ``workspace.git``."""
    config = (await github_git_app.pending_config(db, body.app_setup_id, str(user.user_id), ctx.org_id)
              if body.app_setup_id else await get_github_config(db, ctx.org_id))
    if config is None or not config.has_credentials:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="GitHub token not found. Please validate your token first.",
        )
    if config.repo_url and not body.app_setup_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="GitHub is already connected; disconnect it before connecting another repository.",
        )
    try:
        preview = await GitHubSyncService.load_connect_preview(
            body.preview_token,
            requested_by_user_id=str(user.user_id),
            organization_id=str(ctx.org_id) if ctx.org_id else None,
        )
        if preview.app_setup_id != body.app_setup_id:
            raise GitConnectPreviewError("GitHub App setup does not match this preview")
        resolve_connect_items(
            preview.items, strategy=body.strategy, decisions=body.decisions
        )
        if body.strategy == "start_from_remote" and any(
            item.classification in {"local_only", "conflict"} for item in preview.items
        ) and not body.confirm_destructive:
            raise GitConnectDecisionError(
                "start_from_remote would discard local content; set confirm_destructive"
            )
    except GitConnectPreviewError as exc:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except GitConnectDecisionError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    return await _enqueue_git_operation(
        db,
        operation="connect",
        organization_id=ctx.org_id,
        user=user,
        job_id=uuid.uuid4(),
        options={"request": body.model_dump(mode="json")},
        response=response,
        ensure_notification=True,
    )


@router.post(
    "/fetch",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue git fetch",
    description="Queue a git fetch operation. Results via WebSocket.",
)
async def git_fetch(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    request: GitOpRequest | None = None,
) -> PlatformJobAccepted:
    """Queue a git fetch operation."""
    config = await get_github_config(db, ctx.org_id)
    if not config or not config.has_credentials or not config.repo_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GitHub not configured")

    return await _enqueue_git_operation(
        db,
        operation="fetch",
        organization_id=ctx.org_id,
        user=user,
        job_id=request.job_id if request else None,
    )


@router.post(
    "/commit",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue git commit",
    description="Queue a git commit operation (local only, no push).",
)
async def git_commit(
    request: CommitRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> PlatformJobAccepted:
    """Queue a git commit."""
    config = await get_github_config(db, ctx.org_id)
    if not config or not config.has_credentials or not config.repo_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GitHub not configured")

    return await _enqueue_git_operation(
        db,
        operation="commit",
        organization_id=ctx.org_id,
        user=user,
        job_id=request.job_id,
        options={"message": request.message},
    )


@router.post(
    "/sync",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue sync (pull + push)",
    description="Queue a combined sync: pull remote changes, push local commits, import entities. Results via WebSocket.",
)
async def git_sync(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    request: SyncRequest | None = None,
) -> PlatformJobAccepted:
    """Queue a sync (pull + push + entity import)."""
    config = await get_github_config(db, ctx.org_id)
    if not config or not config.has_credentials or not config.repo_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GitHub not configured")

    job_id = request.job_id if request and request.job_id else uuid.uuid4()
    confirm_deletes = request.confirm_deletes if request else False
    retry_plan = None
    if request and request.retry_job_id:
        previous_job = await db.get(PlatformJob, request.retry_job_id)
        if (
            previous_job is None
            or previous_job.organization_id != ctx.org_id
            or previous_job.requested_by_user_id != str(user.user_id)
        ):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Retry plan not found")
        if previous_job.job_type != "workspace.git" or previous_job.status != "failed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Retry plan is not from a failed workspace sync",
            )
        try:
            previous_result = SyncResult.model_validate(
                previous_job.result
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Retry plan is unavailable",
            ) from exc
        if not previous_result.retryable or previous_result.retry_plan is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Workspace sync is not retryable",
            )
        retry_plan = previous_result.retry_plan.model_dump(mode="json")
    return await _enqueue_git_operation(
        db,
        operation="sync",
        organization_id=ctx.org_id,
        user=user,
        job_id=job_id,
        options={
            "confirm_deletes": confirm_deletes,
            "retry_plan": retry_plan,
        },
    )


@router.post(
    "/abort-merge",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Abort merge",
    description="Abort an in-progress merge, returning to pre-pull state.",
)
async def git_abort_merge(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    request: GitOpRequest | None = None,
) -> PlatformJobAccepted:
    """Queue a merge abort."""
    config = await get_github_config(db, ctx.org_id)
    if not config or not config.has_credentials or not config.repo_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GitHub not configured")

    return await _enqueue_git_operation(
        db,
        operation="abort_merge",
        organization_id=ctx.org_id,
        user=user,
        job_id=request.job_id if request else None,
    )


@router.post(
    "/changes",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue working tree status",
    description="Queue a working tree status check.",
)
async def git_changes(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    request: GitOpRequest | None = None,
) -> PlatformJobAccepted:
    """Queue a working tree status check."""
    config = await get_github_config(db, ctx.org_id)
    if not config or not config.has_credentials or not config.repo_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GitHub not configured")

    return await _enqueue_git_operation(
        db,
        operation="status",
        organization_id=ctx.org_id,
        user=user,
        job_id=request.job_id if request else None,
    )


@router.post(
    "/resolve",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue conflict resolution",
    description="Queue conflict resolution after a failed pull.",
)
async def git_resolve(
    request: ResolveRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> PlatformJobAccepted:
    """Queue conflict resolution."""
    config = await get_github_config(db, ctx.org_id)
    if not config or not config.has_credentials or not config.repo_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GitHub not configured")

    return await _enqueue_git_operation(
        db,
        operation="resolve",
        organization_id=ctx.org_id,
        user=user,
        job_id=request.job_id,
        options={"resolutions": request.resolutions},
    )


@router.post(
    "/diff",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue file diff",
    description="Queue a file diff operation.",
)
async def git_diff(
    request: DiffRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> PlatformJobAccepted:
    """Queue a file diff."""
    config = await get_github_config(db, ctx.org_id)
    if not config or not config.has_credentials or not config.repo_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GitHub not configured")

    return await _enqueue_git_operation(
        db,
        operation="diff",
        organization_id=ctx.org_id,
        user=user,
        job_id=request.job_id,
        options={"path": request.path},
    )


@router.post(
    "/discard",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Discard working tree changes",
    description="Discard uncommitted changes for specific files (git checkout -- <path>).",
)
async def git_discard(
    request: DiscardRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> PlatformJobAccepted:
    """Queue a discard operation."""
    config = await get_github_config(db, ctx.org_id)
    if not config or not config.has_credentials or not config.repo_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="GitHub not configured")

    return await _enqueue_git_operation(
        db,
        operation="discard",
        organization_id=ctx.org_id,
        user=user,
        job_id=request.job_id,
        options={"paths": request.paths},
    )
