"""
OAuth Connections Router

Manages OAuth connections for workflow integrations.
This is separate from oauth_sso.py which handles user authentication.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    CreateOAuthConnectionRequest,
    EntityIdPickerCandidate,
    UpdateOAuthConnectionRequest,
    OAuthConnectionDetail,
    OAuthCredentialsResponse,
    OAuthCallbackRequest,
    OAuthCallbackResponse,
    OAuthStatus,
)
from src.core.auth import Context, CurrentActiveUser
from src.core.log_safety import log_safe
from src.models import OAuthProvider, OAuthToken
from src.models.orm.integrations import IntegrationMapping
from src.models.orm.external_mcp import MCPConnection, UserMCPCredential
from src.models.orm.platform_jobs import PlatformJob
from src.models.contracts.platform_jobs import PlatformJobAccepted
from src.jobs.platform.system_maintenance import (
    OAUTH_REFRESH_DEFINITION,
    OAuthRefreshPayload,
)
from src.services.platform_jobs import enqueue_platform_job, publish_platform_job_update
from src.services.oauth_entity_id import extract_entity_id
from src.services.oauth_client_metadata import integration_client_id
from src.services.oauth_provider import (
    append_query_params,
    build_token_refresh_context,
    get_url_resolution_defaults,
    refresh_oauth_token_http,
    resolve_url_template,
)
from shared.oauth_assertion_sources import AssertionSourceError
from src.models.contracts.oauth import OAuthAssertionSourcePublic
from src.services.oauth_assertion_bindings import available_sources, exchange_bound_source
from src.repositories.oauth import OAuthProviderRepository
from src.services.oauth_state import (
    OAuthStateError, caller_binding, consume_nonce, decode_state, encode_state, remember_nonce,
)
from src.services.authorization.enforce import Caller, load_caller, require_permission, user_reach
from shared.scope_resolver import UNSET, resolve_effective_scope

# Import cache invalidation
try:
    from src.core.cache import invalidate_oauth, invalidate_oauth_token
    CACHE_INVALIDATION_AVAILABLE = True
except ImportError:
    CACHE_INVALIDATION_AVAILABLE = False
    invalidate_oauth = None  # type: ignore
    invalidate_oauth_token = None  # type: ignore

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/oauth", tags=["OAuth Connections"])


def _not_found(connection_name: str) -> HTTPException:
    """Keep unreachable OAuth connections indistinguishable from missing ones."""
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=f"OAuth connection '{connection_name}' not found",
    )


def _workload_identity_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Workload Identity is SDK managed and does not obtain or refresh OAuth tokens",
    )


async def _connection_for_caller(
    ctx: Context,
    user: CurrentActiveUser,
    connection_name: str,
    permission: str,
) -> tuple[Caller, OAuthProvider, OAuthProviderRepository]:
    """Resolve a connection through normal cascade, then authorize its row target.

    ``OAuthProviderRepository`` deliberately supports UUID connection names.  That
    lookup is globally unique, so authorization must use the resolved provider's
    persisted organization instead of the selected lookup scope.
    """
    caller = await load_caller(ctx.db, user)
    selected_org = resolve_effective_scope(caller=caller, requested_scope=UNSET)
    lookup_repo = OAuthProviderRepository(ctx.db, org_id=selected_org, is_superuser=False)
    provider = await lookup_repo.get_by_connection_name(connection_name)
    if provider is None or not user_reach(caller).covers(provider.organization_id):
        raise _not_found(connection_name)
    require_permission(caller, permission, provider.organization_id)
    return (
        caller,
        provider,
        OAuthProviderRepository(
            ctx.db, org_id=provider.organization_id, is_superuser=False
        ),
    )


async def _set_provider_status(
    db: AsyncSession,
    provider: OAuthProvider,
    status_value: str,
    status_message: str | None = None,
) -> None:
    provider.status = status_value
    provider.status_message = status_message
    provider.updated_at = datetime.now(timezone.utc)
    await db.flush()


# =============================================================================
# Response Models
# =============================================================================


class AuthorizeResponse(BaseModel):
    """Response for initiating OAuth authorization."""
    authorization_url: str = Field(..., description="URL to redirect user for authorization")
    state: str = Field(..., description="State parameter for CSRF protection")
    message: str = Field(default="Redirect user to authorization_url")


class RefreshTokenResponse(BaseModel):
    """Response for token refresh."""
    success: bool
    message: str
    expires_at: str | None = None


class RefreshJobRun(BaseModel):
    """Details of a single refresh job run."""
    status: str = Field(default="completed")
    start_time: datetime | None = None
    end_time: datetime | None = None
    connections_checked: int = 0
    refreshed_successfully: int = 0
    refresh_failed: int = 0
    needs_refresh: int = 0
    total_connections: int = 0
    error: str | None = None
    errors: list[str | dict[str, Any]] = Field(default_factory=list)


class RefreshJobStatusResponse(BaseModel):
    """Response for refresh job status."""
    enabled: bool = Field(default=True)
    last_run: RefreshJobRun | None = None
    next_run: datetime | None = None


# =============================================================================
# Repository
# =============================================================================


# =============================================================================
# HTTP Endpoints
# =============================================================================


@router.get(
    "/connections/{connection_name}",
    response_model=OAuthConnectionDetail,
    summary="Get OAuth connection",
    description="Get a specific OAuth connection (Platform admin only)",
)
async def get_connection(
    connection_name: str,
    ctx: Context,
    user: CurrentActiveUser,
) -> OAuthConnectionDetail:
    """Get a specific OAuth connection."""
    _, provider, repo = await _connection_for_caller(
        ctx, user, connection_name, "integrations.read"
    )
    return await repo.to_detail(provider)


@router.get("/assertion-sources", response_model=list[OAuthAssertionSourcePublic])
async def list_oauth_assertion_sources(
    ctx: Context, user: CurrentActiveUser,
) -> list[OAuthAssertionSourcePublic]:
    require_permission(await load_caller(ctx.db, user), "integrations.readwrite", None)
    try:
        return await available_sources(ctx.db, None, "integration")
    except AssertionSourceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post(
    "/connections",
    response_model=OAuthConnectionDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Create OAuth connection",
    description="Create a new OAuth connection (Platform admin only)",
)
async def create_connection(
    request: CreateOAuthConnectionRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> OAuthConnectionDetail:
    """Create a new OAuth connection."""
    from uuid import UUID
    from src.models.orm.integrations import Integration

    caller = await load_caller(ctx.db, user)
    # OAuth connections are deliberately Global.  The request carries no
    # organization selector, so creation is decided at that persisted target.
    require_permission(caller, "integrations.readwrite", None)
    org_id = None
    repo = OAuthProviderRepository(ctx.db, org_id=org_id, is_superuser=False)

    # Look up integration by ID to verify it exists
    integration_id = UUID(request.integration_id)
    query = select(Integration).where(Integration.id == integration_id)
    result = await ctx.db.execute(query)
    integration = result.scalar_one_or_none()

    if not integration:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Integration '{request.integration_id}' not found",
        )

    if request.client_id == integration_client_id(integration_id):
        from src.repositories.integrations import IntegrationsRepository

        definition = await IntegrationsRepository(ctx.db).get_definition_by_id(integration_id)
        if (
            definition is None or not definition.allow_personal_connections
            or request.oauth_flow_type != "authorization_code" or request.client_secret
        ):
            raise HTTPException(422, "Bifrost client identity requires personal authorization without a secret.")

    # Use the integration name as the provider/connection name
    provider_name = integration.name

    # Check for existing connection (global check — top-level connections are org=NULL)
    existing = await repo.get_by_connection_name(provider_name)
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"OAuth connection for integration '{integration.name}' already exists",
        )

    assertion = None
    scopes = request.scopes.split(",") if request.scopes else []
    if request.oauth_flow_type == "authorization_code":
        scopes = [scope for group in scopes for scope in group.split()]
    method = request.token_endpoint_auth_method
    if method and (request.oauth_flow_type != "authorization_code" or (method == "none") == bool(request.client_secret)):
        raise HTTPException(422, "Client authentication must match the authorization code credentials.")
    if request.assertion_source_id is not None:
        try:
            source, assertion = await exchange_bound_source(
                ctx.db,
                request.assertion_source_id,
                None,
                "integration",
                client_id=request.client_id or None,
                token_endpoint=request.token_url,
                scope=request.scopes or None,
                lock_identity=True,
            )
        except AssertionSourceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        request.client_id = str(source.client_id)
        request.token_url = str(source.token_endpoint)
        scopes = source.scope.split()
        request.audience = None

    # Create OAuth provider with integration_id
    encrypted_secret = b""
    if request.client_secret:
        from src.core.security import encrypt_secret
        encrypted_secret = encrypt_secret(request.client_secret).encode()

    provider = OAuthProvider(
        # organization_id omitted → NULL → global connection
        provider_name=provider_name,
        display_name=integration.name,
        description=request.description,
        oauth_flow_type=request.oauth_flow_type,
        client_id=request.client_id,
        encrypted_client_secret=encrypted_secret,
        authorization_url=request.authorization_url,
        token_url=request.token_url,
        scopes=scopes,
        audience=request.audience,
        status="not_connected",
        created_by=ctx.user.email,
        integration_id=integration_id,
        provider_metadata={
            **({"tenant_id": request.tenant_id} if request.tenant_id else {}),
            **({"token_endpoint_auth_method": method} if method else {}),
        },
    )

    ctx.db.add(provider)
    integration.authentication_method = "oauth"
    await ctx.db.flush()
    await ctx.db.refresh(provider)

    if assertion is not None:
        provider.provider_metadata = {
            **provider.provider_metadata, "assertion_source_id": request.assertion_source_id
        }
        await repo.store_token(
            str(provider.integration_id or provider.provider_name),
            assertion["access_token"], None, assertion["expires_at"], provider.scopes
        )

    logger.info(f"Created OAuth connection for integration: {integration.name}")

    # Invalidate cache
    if CACHE_INVALIDATION_AVAILABLE and invalidate_oauth:
        org_id_str = str(org_id) if org_id else None
        await invalidate_oauth(org_id_str, provider_name)

    return await repo.to_detail(provider)


@router.put(
    "/connections/{connection_name}",
    response_model=OAuthConnectionDetail,
    summary="Update OAuth connection",
    description="Update an existing OAuth connection (Platform admin only)",
)
async def update_connection(
    connection_name: str,
    request: UpdateOAuthConnectionRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> OAuthConnectionDetail:
    """Update an OAuth connection."""
    _, provider, repo = await _connection_for_caller(
        ctx, user, connection_name, "integrations.readwrite"
    )
    # Serialize connection edits before validating a replacement credential.
    provider = (await ctx.db.execute(
        select(OAuthProvider).where(OAuthProvider.id == provider.id)
        .with_for_update().execution_options(populate_existing=True)
    )).scalar_one()
    prior_source = provider.provider_metadata.get("assertion_source_id")
    source_id = (
        request.assertion_source_id if "assertion_source_id" in request.model_fields_set
        else prior_source
    )
    effective_flow = request.oauth_flow_type or provider.oauth_flow_type
    if provider.integration_id and (request.client_id or provider.client_id) == integration_client_id(provider.integration_id):
        if provider.client_id and provider.client_id != integration_client_id(provider.integration_id):
            raise HTTPException(409, "Create a separate personal connection to preserve the current registration.")
        if effective_flow != "authorization_code" or request.client_secret or provider.encrypted_client_secret:
            raise HTTPException(422, "Bifrost client identity requires personal authorization without a secret.")
    if effective_flow != "client_credentials":
        if request.assertion_source_id:
            raise HTTPException(status_code=422, detail="Workload JWT requires Client Credentials.")
        source_id = None
    assertion = None
    if source_id:
        if provider.integration_id is None:
            raise HTTPException(status_code=422, detail="Workload JWT requires an integration connection.")
        if request.client_secret:
            raise HTTPException(status_code=422, detail="Choose one client authentication method.")
        try:
            source, assertion = await exchange_bound_source(
                ctx.db,
                source_id,
                provider.organization_id,
                "integration",
                client_id=request.client_id,
                token_endpoint=request.token_url,
                scope=" ".join(request.scopes) if request.scopes is not None else None,
                lock_identity=True,
            )
        except AssertionSourceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        request.client_id = str(source.client_id)
        request.token_url = str(source.token_endpoint)
        request.scopes = source.scope.split()
        provider.audience = None
        provider.encrypted_client_secret = b""
        provider.token_url_defaults = {}
    elif prior_source and effective_flow == "client_credentials" and not request.client_secret:
        raise HTTPException(status_code=422, detail="Enter a client secret to change authentication.")
    provider.provider_metadata = {**provider.provider_metadata}
    if source_id:
        provider.provider_metadata["assertion_source_id"] = source_id
    else:
        provider.provider_metadata.pop("assertion_source_id", None)
    if request.name is not None:
        provider.display_name = request.name
    if effective_flow == "workload_identity":
        if provider.oauth_flow_type != "workload_identity":
            token_ids = list(
                (await ctx.db.execute(
                    select(OAuthToken.id).where(OAuthToken.provider_id == provider.id)
                )).scalars()
            )
            if token_ids:
                shared_service_token = await ctx.db.scalar(
                    select(MCPConnection.id).where(
                        MCPConnection.service_oauth_token_id.in_(token_ids)
                    ).limit(1)
                )
                shared_user_token = await ctx.db.scalar(
                    select(UserMCPCredential.id).where(
                        UserMCPCredential.oauth_token_id.in_(token_ids)
                    ).limit(1)
                )
                if shared_service_token or shared_user_token:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            "Cannot switch to Workload Identity while this OAuth "
                            "connection's tokens are used by MCP credentials"
                        ),
                    )
                await ctx.db.execute(
                    update(IntegrationMapping)
                    .where(IntegrationMapping.oauth_token_id.in_(token_ids))
                    .values(oauth_token_id=None)
                )
                await ctx.db.execute(
                    delete(OAuthToken).where(OAuthToken.id.in_(token_ids))
                )
            provider.encrypted_client_secret = b""
            provider.authorization_url = None
            provider.token_url = None
            provider.token_url_defaults = {}
            provider.scopes = []
            provider.audience = None
            provider.status = "not_connected"
            provider.status_message = None
            provider.last_token_refresh = None
        provider.oauth_flow_type = "workload_identity"
        if request.client_id is not None:
            provider.client_id = request.client_id
    else:
        client_id = request.client_id if request.client_id is not None else provider.client_id
        token_url = request.token_url if request.token_url is not None else provider.token_url
        authorization_url = (
            request.authorization_url
            if "authorization_url" in request.model_fields_set
            else provider.authorization_url
        )
        has_client_secret = (
            request.client_secret is not None or bool(provider.encrypted_client_secret)
        )
        changing_flow = effective_flow != provider.oauth_flow_type
        if request.client_id == "":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="client_id is required for OAuth flows",
            )
        # Existing OAuth shells may be configured incrementally. Require the
        # complete credential shape when changing modes, not for a name-only edit.
        if changing_flow and (not client_id or not token_url):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="client_id and token_url are required for OAuth flows",
            )
        if changing_flow and effective_flow == "authorization_code" and not authorization_url:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="authorization_url is required for authorization_code flow",
            )
        if changing_flow and effective_flow == "client_credentials" and not (has_client_secret or assertion):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="client_secret is required for client_credentials flow",
            )
        provider.oauth_flow_type = effective_flow
        provider.client_id = client_id
        if request.client_secret is not None:
            from src.core.security import encrypt_secret
            provider.encrypted_client_secret = encrypt_secret(request.client_secret).encode()
        if request.authorization_url is not None:
            provider.authorization_url = request.authorization_url
        if request.token_url is not None:
            provider.token_url = request.token_url
        if request.scopes is not None:
            provider.scopes = request.scopes
        if request.audience is not None:
            provider.audience = request.audience
    method = request.token_endpoint_auth_method or provider.provider_metadata.get("token_endpoint_auth_method")
    if effective_flow != "authorization_code":
        provider.provider_metadata.pop("token_endpoint_auth_method", None)
    elif method:
        if (method == "none") == bool(provider.encrypted_client_secret):
            raise HTTPException(422, "Client authentication must match the authorization code credentials.")
        provider.provider_metadata = {**provider.provider_metadata, "token_endpoint_auth_method": method}
    if "tenant_id" in request.model_fields_set:
        provider.provider_metadata = {
            **(provider.provider_metadata or {}),
        }
        if request.tenant_id:
            provider.provider_metadata["tenant_id"] = request.tenant_id
        else:
            provider.provider_metadata.pop("tenant_id", None)
    provider.updated_at = datetime.now(timezone.utc)
    await ctx.db.flush()
    await ctx.db.refresh(provider)

    if assertion is not None:
        await repo.store_token(
            str(provider.integration_id or provider.provider_name),
            assertion["access_token"], None, assertion["expires_at"], provider.scopes
        )

    logger.info(f"Updated OAuth connection: {log_safe(connection_name)}")

    # Invalidate cache
    if CACHE_INVALIDATION_AVAILABLE and invalidate_oauth:
        org_id_str = str(provider.organization_id) if provider.organization_id else None
        await invalidate_oauth(org_id_str, connection_name)

    return await repo.to_detail(provider)


@router.delete(
    "/connections/{connection_name}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete OAuth connection",
    description="Delete an OAuth connection (Platform admin only)",
)
async def delete_connection(
    connection_name: str,
    ctx: Context,
    user: CurrentActiveUser,
) -> None:
    """Delete an OAuth connection."""
    _, provider, _ = await _connection_for_caller(
        ctx, user, connection_name, "integrations.readwrite"
    )
    token_result = await ctx.db.execute(
        select(OAuthToken).where(OAuthToken.provider_id == provider.id)
    )
    for token in token_result.scalars():
        await ctx.db.delete(token)
    await ctx.db.delete(provider)
    await ctx.db.flush()

    logger.info(f"Deleted OAuth connection: {log_safe(connection_name)}")

    # Invalidate cache
    if CACHE_INVALIDATION_AVAILABLE and invalidate_oauth:
        org_id_str = str(provider.organization_id) if provider.organization_id else None
        await invalidate_oauth(org_id_str, connection_name)


@router.post(
    "/connections/{connection_name}/authorize",
    response_model=AuthorizeResponse,
    summary="Initiate OAuth authorization",
    description="Get authorization URL for user to complete OAuth flow",
)
async def authorize_connection(
    connection_name: str,
    ctx: Context,
    user: CurrentActiveUser,
    redirect_uri: str = Query(..., description="Frontend callback URL for OAuth redirect"),
) -> AuthorizeResponse:
    """Initiate OAuth authorization flow."""
    _, provider, _ = await _connection_for_caller(
        ctx, user, connection_name, "integrations.readwrite"
    )

    if provider.integration_id and provider.client_id == integration_client_id(provider.integration_id):
        raise HTTPException(422, "Connect this personal account in My Connections.")
    if provider.oauth_flow_type == "workload_identity":
        raise _workload_identity_error()
    if not provider.authorization_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This connection uses client_credentials flow and doesn't require user authorization",
        )

    # Resolve URL template placeholders (e.g., {entity_id} -> actual tenant ID)
    defaults = await get_url_resolution_defaults(ctx.db, provider)
    resolved_authorization_url = resolve_url_template(
        url=provider.authorization_url,
        defaults=defaults,
    )

    # Generate state for CSRF protection
    state, nonce = encode_state(provider_id=provider.id, user=user, redirect_uri=redirect_uri)
    await remember_nonce(nonce)

    # Build authorization URL
    # Convert scopes list to space-separated string (OAuth standard format)
    scopes_str = " ".join(provider.scopes) if provider.scopes else ""
    params = {
        "client_id": provider.client_id,
        "response_type": "code",
        "state": state,
        "scope": scopes_str,
        "redirect_uri": redirect_uri,
    }

    authorization_url = append_query_params(resolved_authorization_url, params)

    # Update status to waiting
    await _set_provider_status(
        ctx.db,
        provider,
        "waiting_callback",
        "Waiting for user to complete authorization",
    )

    return AuthorizeResponse(
        authorization_url=authorization_url,
        state=state,
        message="Redirect user to authorization_url to complete OAuth flow",
    )


@router.post(
    "/connections/{connection_name}/cancel",
    response_model=OAuthConnectionDetail,
    summary="Cancel OAuth authorization",
    description="Cancel pending OAuth authorization and reset to not_connected",
)
async def cancel_authorization(
    connection_name: str,
    ctx: Context,
    user: CurrentActiveUser,
) -> OAuthConnectionDetail:
    """Cancel OAuth authorization and reset status."""
    _, provider, repo = await _connection_for_caller(
        ctx, user, connection_name, "integrations.readwrite"
    )
    await ctx.db.refresh(provider, with_for_update=True)
    if provider.provider_metadata.get("assertion_source_id"):
        raise HTTPException(status_code=409, detail="This connection now uses Workload JWT.")
    await _set_provider_status(
        ctx.db,
        provider,
        "not_connected",
        "Authorization cancelled",
    )

    # Refresh provider to get updated data
    await ctx.db.refresh(provider)
    return await repo.to_detail(provider)


@router.post(
    "/connections/{connection_name}/refresh",
    response_model=RefreshTokenResponse,
    summary="Refresh OAuth token",
    description="Refresh the OAuth access token. For client_credentials flow, fetches a new token. For authorization_code flow, uses the refresh token.",
)
async def refresh_token(
    connection_name: str,
    ctx: Context,
    user: CurrentActiveUser,
) -> RefreshTokenResponse:
    """Refresh OAuth token.

    For client_credentials flow: Fetches a new token using client credentials.
    For authorization_code flow: Uses the stored refresh token.

    The HTTP refresh itself is delegated to the shared primitive
    :func:`src.services.oauth_provider.refresh_oauth_token_http`; this handler
    only owns the provider lookup, context build, persistence, and cache
    invalidation.
    """
    caller, provider, _ = await _connection_for_caller(
        ctx, user, connection_name, "integrations.readwrite"
    )
    # Token refresh decrypts a client or refresh secret.  This comes before
    # token lookup, template expansion, and provider I/O.
    require_permission(caller, "secrets.read", provider.organization_id)

    # Keep a verified connection edit from racing this credential read and token write.
    await ctx.db.refresh(provider, with_for_update=True)

    if provider.oauth_flow_type == "workload_identity":
        raise _workload_identity_error()

    if not provider.token_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No token URL configured for this connection",
        )

    # The token's scope follows the PROVIDER, not the caller. A global
    # connection (provider.organization_id IS NULL) must store a global
    # (NULL) token regardless of which admin triggers the refresh —
    # otherwise a provider-org admin re-stamps the shared token with their
    # own org and every other org's read cascade misses it. Mirrors the SDK
    # path in cli.py. See api/src/repositories/README.md and the
    # project_oauth_global_token_restamp note.
    token_repo = OAuthProviderRepository(
        ctx.db, org_id=provider.organization_id, is_superuser=False
    )

    # For authorization_code flows we need the stored token up front.
    stored_token: OAuthToken | None = None
    if provider.oauth_flow_type != "client_credentials":
        stored_token = await token_repo.get_token(connection_name)
        if not stored_token or not stored_token.encrypted_refresh_token:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No refresh token available for this connection",
            )

    if (
        provider.oauth_flow_type == "client_credentials"
        and not provider.encrypted_client_secret
        and not provider.provider_metadata.get("assertion_source_id")
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Client secret is required for client_credentials flow",
        )

    # Build context and delegate. The {entity_id} fallback chain lives in
    # build_token_refresh_context so this handler, the SDK endpoint, and the
    # scheduler cannot drift.
    # Resolve {entity_id} against the token's scope (the provider's org), not
    # the caller's. A global connection must template against integration
    # defaults, not the connecting admin's org mapping.
    td = await build_token_refresh_context(
        db=ctx.db,
        provider=provider,
        token=stored_token,
        org_id=provider.organization_id,
    )
    outcome = await refresh_oauth_token_http(td)

    if not outcome["success"]:
        error_msg = outcome.get("error", "Refresh failed")
        provider.status = "failed"
        provider.status_message = error_msg
        await ctx.db.flush()
        return RefreshTokenResponse(
            success=False,
            message=error_msg,
            expires_at=None,
        )

    new_expires_at = outcome.get("expires_at")

    # Persistence differs per flow to preserve existing behavior:
    #   - client_credentials uses repo.store_token (may create the row)
    #   - authorization_code updates the existing row in place
    if provider.oauth_flow_type == "client_credentials":
        if not new_expires_at:
            # Default to 1 hour from now if no expiry provided
            new_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)

        await token_repo.store_token(
            connection_name=connection_name,
            access_token=outcome["access_token"],
            refresh_token=None,  # client_credentials doesn't have refresh tokens
            expires_at=new_expires_at,
            scopes=provider.scopes,
        )

        logger.info(f"Client credentials token acquired for {log_safe(connection_name)}")

    else:
        # Update the token row we already loaded above.
        assert stored_token is not None  # narrowed by the guard above
        stored_token.encrypted_access_token = outcome["encrypted_access_token"]
        if outcome.get("encrypted_refresh_token"):
            stored_token.encrypted_refresh_token = outcome["encrypted_refresh_token"]
        stored_token.expires_at = new_expires_at

        provider.status = "completed"
        provider.status_message = None
        provider.last_token_refresh = datetime.now(timezone.utc)

        await ctx.db.flush()

        logger.info(f"Token refreshed successfully for {log_safe(connection_name)}")

    # Invalidate cache (token was updated). Key on the token's scope —
    # the provider's org — not the caller's, so the cached entry that
    # actually changed is the one busted.
    if CACHE_INVALIDATION_AVAILABLE and invalidate_oauth_token:
        token_org_str = str(provider.organization_id) if provider.organization_id else None
        await invalidate_oauth_token(token_org_str, connection_name)

    expires_at_str = new_expires_at.isoformat() if new_expires_at else None
    return RefreshTokenResponse(
        success=True,
        message="Token acquired successfully" if provider.oauth_flow_type == "client_credentials" else "Token refreshed successfully",
        expires_at=expires_at_str,
    )


async def _apply_callback_to_mapping(
    db: AsyncSession,
    mapping_id: UUID,
    token: OAuthToken,
    provider: OAuthProvider,
    callback_url_params: dict[str, str],
    token_response: dict[str, Any],
) -> str | None:
    """Link the freshly-stored token to the mapping and capture entity_id.

    Idempotent for the ``oauth_token_id`` link. Does NOT overwrite a non-empty
    ``mapping.entity_id`` — manual overrides win over auto-capture.

    Returns the captured entity_id value when extraction succeeded AND was
    actually written to the mapping. Returns None otherwise (no source set,
    extraction missed, mapping already had a value, or mapping not found).
    """
    mapping = await db.get(IntegrationMapping, mapping_id)
    if not mapping:
        return None  # silently skip — the connection still happened at the provider level

    mapping.oauth_token_id = token.id

    captured: str | None = None
    if not mapping.entity_id:
        extracted = extract_entity_id(
            provider.entity_id_source,
            callback_url_params=callback_url_params,
            token_response=token_response,
        )
        if extracted:
            mapping.entity_id = extracted
            captured = extracted

    await db.flush()

    try:
        from src.models.orm import Integration
        from src.services.events.builtins import emit_integration_connected

        integration = None
        if provider.integration_id:
            integration = await db.get(Integration, provider.integration_id)

        await emit_integration_connected(
            integration_id=provider.integration_id,
            integration_name=integration.name if integration else provider.display_name,
            organization_id=mapping.organization_id,
            organization_name=mapping.organization.name if mapping.organization else None,
            connection_id=mapping.id,
            external_account_id=mapping.entity_id,
            external_account_name=mapping.entity_name,
        )
    except Exception as e:
        logger.warning(f"Failed to emit integration.connected: {e}", exc_info=True)

    return captured


@router.post(
    "/callback/{connection_name}",
    response_model=OAuthCallbackResponse,
    summary="OAuth callback",
    description="Handle OAuth callback and exchange code for tokens",
)
async def oauth_callback(
    connection_name: str,
    request: OAuthCallbackRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> OAuthCallbackResponse:
    """Handle OAuth callback and exchange authorization code for tokens."""
    from src.core.security import decrypt_secret
    from src.services.oauth_provider import OAuthProviderClient

    try:
        if not request.state:
            raise OAuthStateError("missing state")
        payload = decode_state(request.state)
        if "personal" in payload:
            raise OAuthStateError("Personal OAuth state cannot authorize a shared connection")
        mapping_id_from_state = UUID(payload["mapping_id"]) if payload["mapping_id"] else None
        if payload["caller"] != caller_binding(user) or payload["redirect_uri"] != request.redirect_uri:
            raise OAuthStateError("state binding mismatch")
        nonce_from_state = payload["nonce"]
        if not isinstance(nonce_from_state, str) or not nonce_from_state:
            raise OAuthStateError("invalid nonce")
    except (OAuthStateError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(status_code=400, detail="Invalid OAuth state") from exc

    mapping_row = None
    if mapping_id_from_state is not None:
        mapping_row = await ctx.db.get(IntegrationMapping, mapping_id_from_state)
        if mapping_row is None:
            raise _not_found(connection_name)

    caller = await load_caller(ctx.db, user)
    if mapping_row is not None:
        # A signed state binds a token to this exact mapping.  It never gains
        # authority from the request body or the acting identity.
        if not user_reach(caller).covers(mapping_row.organization_id):
            raise _not_found(connection_name)
        require_permission(caller, "integrations.readwrite", mapping_row.organization_id)
        require_permission(caller, "secrets.read", mapping_row.organization_id)
        token_org_id = mapping_row.organization_id
        lookup_org_id = mapping_row.organization_id
    else:
        lookup_org_id = resolve_effective_scope(caller=caller, requested_scope=UNSET)
        token_org_id = None

    repo = OAuthProviderRepository(ctx.db, org_id=lookup_org_id, is_superuser=False)
    provider = await repo.get_by_connection_name(connection_name)

    if provider is None or not user_reach(caller).covers(provider.organization_id):
        raise _not_found(connection_name)
    require_permission(caller, "integrations.readwrite", provider.organization_id)
    require_permission(caller, "secrets.read", provider.organization_id)
    if payload["provider_id"] != str(provider.id):
        raise HTTPException(status_code=400, detail="Invalid OAuth state")
    # A delayed authorization-code callback must not replace a verified workload token.
    await ctx.db.refresh(provider, with_for_update=True)
    if provider.provider_metadata.get("assertion_source_id"):
        raise HTTPException(status_code=409, detail="This connection now uses Workload JWT.")
    if provider.oauth_flow_type == "workload_identity":
        raise _workload_identity_error()
    if mapping_row is not None and mapping_row.integration_id != provider.integration_id:
        raise _not_found(connection_name)
    if token_org_id is None:
        # Connection-level state has no mapping binding. Persist only at the provider's
        # stored target; request.organization_id is not an authority or token
        # scope selector.
        token_org_id = provider.organization_id
    if not user_reach(caller).covers(token_org_id):
        raise _not_found(connection_name)
    require_permission(caller, "integrations.readwrite", token_org_id)
    require_permission(caller, "secrets.read", token_org_id)
    token_repo = OAuthProviderRepository(ctx.db, org_id=token_org_id, is_superuser=False)

    if not provider.token_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No token URL configured for this connection",
        )

    if not await consume_nonce(nonce_from_state):
        raise HTTPException(status_code=400, detail="Invalid or already used OAuth state")

    # Decrypt client secret
    client_secret = None
    if provider.encrypted_client_secret:
        try:
            client_secret = decrypt_secret(provider.encrypted_client_secret.decode())
        except Exception as e:
            logger.error(f"Failed to decrypt client secret: {e}")

    # Get redirect URI from request (must match what was used in authorization)
    if not request.redirect_uri:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="redirect_uri is required in callback request",
        )
    redirect_uri = request.redirect_uri

    # Resolve URL template placeholders (e.g., {entity_id} -> actual tenant ID)
    defaults = await get_url_resolution_defaults(ctx.db, provider)
    resolved_token_url = resolve_url_template(
        url=provider.token_url,
        defaults=defaults,
    )

    # Exchange authorization code for tokens
    oauth_client = OAuthProviderClient(
        client_secret_basic=(provider.provider_metadata or {}).get("token_endpoint_auth_method") == "client_secret_basic",
    )
    success, result = await oauth_client.exchange_code_for_token(
        token_url=resolved_token_url,
        code=request.code,
        client_id=provider.client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        scopes=" ".join(provider.scopes) if provider.scopes else None,
        audience=provider.audience,
    )

    if not success:
        error_msg = result.get("error_description", result.get("error", "Token exchange failed"))
        await _set_provider_status(ctx.db, provider, "failed", error_msg)
        return OAuthCallbackResponse(
            success=False,
            message="Token exchange failed",
            status="failed",
            connection_name=connection_name,
            error_message=error_msg,
            warning_message=None,
        )

    # Extract tokens from result
    access_token = result.get("access_token")
    refresh_token = result.get("refresh_token")
    expires_at = result.get("expires_at")
    scope = result.get("scope", "")
    scopes = scope.split() if scope else list(provider.scopes or [])

    if not access_token:
        await _set_provider_status(ctx.db, provider, "failed", "No access token in response")
        return OAuthCallbackResponse(
            success=False,
            message="Token exchange failed - no access token received",
            status="failed",
            connection_name=connection_name,
            error_message="No access token in response",
            warning_message=None,
        )

    if not expires_at:
        # Default to 1 hour from now if no expiry provided
        expires_at = datetime.now(timezone.utc) + timedelta(hours=1)

    # Store tokens
    await token_repo.store_token(
        connection_name=connection_name,
        access_token=access_token,
        refresh_token=refresh_token,
        expires_at=expires_at,
        scopes=scopes,
    )

    logger.info(f"OAuth callback completed for {log_safe(connection_name)}")

    if mapping_id_from_state is None:
        try:
            from src.services.events.builtins import emit_integration_connected

            await emit_integration_connected(
                integration_id=provider.integration_id,
                integration_name=provider.display_name or provider.provider_name,
                organization_id=token_org_id,
                connection_id=provider.id,
                external_account_id=None,
                external_account_name=provider.display_name,
                actor_user_id=ctx.user.user_id,
                actor_email=ctx.user.email,
                actor_name=ctx.user.name,
            )
        except Exception as e:
            logger.warning(f"Failed to emit integration.connected: {e}", exc_info=True)

    # Per-mapping flow: link the freshly-stored (org-scoped) token to the mapping
    # and capture entity_id from the provider's configured source. State + org_id
    # were already decoded at the top of this handler — see mapping_id_from_state.
    captured_value: str | None = None
    if mapping_id_from_state is not None:
        stored = await token_repo.get_token(connection_name)
        if stored:
            captured_value = await _apply_callback_to_mapping(
                db=ctx.db,
                mapping_id=mapping_id_from_state,
                token=stored,
                provider=provider,
                callback_url_params=request.callback_url_params or {},
                token_response=result,
            )

    # Invalidate cache (token was stored)
    if CACHE_INVALIDATION_AVAILABLE and invalidate_oauth_token:
        await invalidate_oauth_token(
            str(token_org_id) if token_org_id else None, connection_name
        )

    # Surface the picker when the admin needs to make (or correct) a choice:
    #   (a) entity_id_source is unset — first-time setup, any connect path
    #   (b) entity_id_source IS set, this was a per-mapping connect, but
    #       extraction returned nothing (the configured field wasn't in this
    #       response). Re-show candidates so admin can pick a different source.
    # When source is set AND extraction succeeded, we skip the picker.
    picker: list[EntityIdPickerCandidate] | None = None
    extraction_missed = (
        provider.entity_id_source is not None
        and mapping_id_from_state is not None
        and captured_value is None
    )
    if provider.entity_id_source is None or extraction_missed:
        from src.services.oauth_entity_id import enumerate_candidate_fields
        candidates = enumerate_candidate_fields(
            callback_url_params=request.callback_url_params or {},
            token_response=result,
        )
        if candidates:
            picker = [EntityIdPickerCandidate(**c) for c in candidates]
        if extraction_missed:
            src = provider.entity_id_source or {}
            logger.warning(
                f"entity_id auto-capture missed: source={src.get('type')}:{src.get('key')} "
                f"not found in callback artifacts for {log_safe(connection_name)}; "
                f"re-showing picker"
            )

    # Build response with optional warning
    warning_msg = None
    if not refresh_token:
        warning_msg = (
            "No refresh token received. The connection may require re-authorization "
            "when the access token expires."
        )

    captured_from: str | None = None
    if captured_value and provider.entity_id_source:
        src = provider.entity_id_source
        captured_from = f"{src.get('type')}:{src.get('key')}"

    return OAuthCallbackResponse(
        success=True,
        message="OAuth connection completed successfully",
        status="completed",
        connection_name=connection_name,
        warning_message=warning_msg,
        error_message=None,
        entity_id_picker=picker,
        triggering_mapping_id=mapping_id_from_state,
        captured_entity_id=captured_value,
        captured_entity_id_from=captured_from,
    )


@router.get(
    "/credentials/{connection_name}",
    response_model=OAuthCredentialsResponse,
    summary="Get OAuth credentials",
    description="Get OAuth credentials for use in workflows (Platform admin only)",
)
async def get_credentials(
    connection_name: str,
    ctx: Context,
    user: CurrentActiveUser,
) -> OAuthCredentialsResponse:
    """Get OAuth credential metadata; token values are masked.

    Workflows read decrypted tokens through /api/sdk/integrations/*, never here.
    """
    from src.core.security import SECRET_PLACEHOLDER
    from src.models import OAuthCredentialsModel

    _, provider, repo = await _connection_for_caller(
        ctx, user, connection_name, "integrations.read"
    )

    if provider.oauth_flow_type == "workload_identity":
        return OAuthCredentialsResponse(
            connection_name=connection_name,
            credentials=None,
            status="not_connected",
            integration_id=str(provider.integration_id) if provider.integration_id else None,
            expires_at=None,
        )

    token = await repo.get_token(connection_name)

    # If no token, return response with null credentials
    if not token:
        status_val: OAuthStatus = provider.status or "not_connected"  # type: ignore[assignment]
        return OAuthCredentialsResponse(
            connection_name=connection_name,
            credentials=None,
            status=status_val,
            integration_id=str(provider.integration_id) if provider.integration_id else None,
            expires_at=None,
        )

    expires_at_str = token.expires_at.isoformat() if token.expires_at else None
    scopes = " ".join(token.scopes) if token.scopes else ""

    credentials = OAuthCredentialsModel(
        connection_name=connection_name,
        access_token=SECRET_PLACEHOLDER,
        token_type="Bearer",
        expires_at=expires_at_str or "",
        refresh_token=SECRET_PLACEHOLDER if token.encrypted_refresh_token else None,
        scopes=scopes,
        integration_id=str(provider.integration_id) if provider.integration_id else None,
    )

    status_val: OAuthStatus = provider.status or "completed"  # type: ignore[assignment]
    return OAuthCredentialsResponse(
        connection_name=connection_name,
        credentials=credentials,
        status=status_val,
        integration_id=str(provider.integration_id) if provider.integration_id else None,
        expires_at=expires_at_str,
    )


@router.get(
    "/refresh_job_status",
    response_model=RefreshJobStatusResponse,
    summary="Get OAuth refresh job status",
    description="Get status of the background token refresh job",
)
async def get_refresh_job_status(
    ctx: Context,
    user: CurrentActiveUser,
) -> RefreshJobStatusResponse:
    """Get the latest durable OAuth refresh job."""
    caller = await load_caller(ctx.db, user)
    require_permission(caller, "platform.read", None)
    job = (
        await ctx.db.execute(
            select(PlatformJob)
            .where(PlatformJob.job_type == OAUTH_REFRESH_DEFINITION.job_type)
            .order_by(PlatformJob.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if job is None:
        return RefreshJobStatusResponse(
            enabled=True,
            last_run=None,
            next_run=None,
        )
    job_data = job.result or {}
    last_run = RefreshJobRun(
        status=job.status,
        start_time=job.started_at,
        end_time=job.completed_at,
        connections_checked=job_data.get("total_connections", 0),
        refreshed_successfully=job_data.get("refreshed_successfully", 0),
        refresh_failed=job_data.get("refresh_failed", 0),
        needs_refresh=job_data.get("needs_refresh", 0),
        total_connections=job_data.get("total_connections", 0),
        error=job.error_message,
        errors=job_data.get("errors", []),
    )

    return RefreshJobStatusResponse(
        enabled=True,
        last_run=last_run,
        next_run=None,  # Could calculate from scheduler if needed
    )


@router.post(
    "/refresh_all",
    response_model=PlatformJobAccepted,
    summary="Trigger refresh of all OAuth tokens",
    description="Manually trigger refresh of all OAuth tokens (Platform admin only)",
)
async def trigger_refresh_all(
    ctx: Context,
    user: CurrentActiveUser,
) -> PlatformJobAccepted:
    """Queue a manual refresh of all OAuth tokens."""
    caller = await load_caller(ctx.db, user)
    require_permission(caller, "platform.readwrite", None)

    logger.info("Manually triggering OAuth refresh job", extra={"user_id": ctx.user.user_id})

    job, reused = await enqueue_platform_job(
        ctx.db,
        OAUTH_REFRESH_DEFINITION,
        OAuthRefreshPayload(
            trigger_type="manual",
            refresh_threshold_minutes=None,
        ),
        dedupe_key="manual",
        resource_lock_key=OAUTH_REFRESH_DEFINITION.job_type,
        priority=1000,
        organization_id=None,
        requested_by_user_id=user.user_id,
        requested_by_email=user.email,
        requested_by_name=user.name or user.email or "Unknown",
        resource_type="system",
        resource_id=OAUTH_REFRESH_DEFINITION.job_type,
        title="Refresh all OAuth tokens",
        action_url="/diagnostics",
    )
    await ctx.db.commit()
    await publish_platform_job_update(job)
    return PlatformJobAccepted(job_id=job.id, status=job.status, reused=reused)
