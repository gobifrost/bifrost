"""External MCP per-org connections router.

Connections are per-org instances of a server template. They carry the
encrypted client_secret, the visibility flags
(``available_in_chat`` / ``available_to_autonomous``), and (after the
``/connect`` flow completes) a ``service_oauth_token_id`` pointing at the
shared service token that backs both flags.

Authorization model:
- Shared connection reads require ``mcp.readbasic`` and mutations require
  ``mcp.readwrite`` at the connection's persisted organization. Detail
  lookups mask connections outside the caller's operation reach as not found.
- Shared service-token connect and catalog refresh use the same persisted-org
  ``mcp.readwrite`` authorization as other mutations.
- Per-user OAuth connect requires visibility of the shared connection through
  ``mcp.readbasic``; credential enumeration and disconnect remain restricted
  to the caller's own credential rows.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal, Union
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from shared.scope_resolver import shared_read_organization
from src.config import get_settings
from src.core.auth import Context, CurrentActiveUser
from src.core.log_safety import log_safe
from src.core.security import decrypt_secret, encrypt_secret
from src.models.contracts.external_mcp import (
    MCPConnectionPublic,
    MCPConnectionSummary,
    MCPConnectionToolPublic,
    UserMCPCredentialPublic,
)
from src.models.orm.external_mcp import MCPConnection, UserMCPCredential
from src.models.orm.oauth import OAuthProvider, OAuthToken
from src.repositories.external_mcp import (
    MCPConnectionRepository,
    MCPServerRepository,
)
from src.services.mcp_client import catalog_sync
from src.services.mcp_client.auth_resolution import service_token_binding_error
from src.services.mcp_client.oauth_state import (
    encode_state,
    generate_pkce_verifier,
    remember_nonce,
)
from src.services.oauth_provider import (
    OAuthProviderClient,
    append_query_params,
    get_url_resolution_defaults,
    resolve_url_template,
)
from src.services.authorization.enforce import (
    load_caller,
    operation_reach,
    org_target,
    require_operation,
)
from src.services.authorization.reach import NOWHERE
from shared.oauth_assertion_sources import AssertionSourceError
from src.models.contracts.oauth import OAuthAssertionSourcePublic
from src.services.oauth_assertion_bindings import available_sources, exchange_bound_source


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/mcp-connections", tags=["MCP Connections"])
me_router = APIRouter(prefix="/api/me/mcp-connections", tags=["MCP Connections"])


# =============================================================================
# Request / response models
# =============================================================================


class MCPConnectionCreateRequest(BaseModel):
    """Router-level create payload — accepts plaintext ``client_secret``.

    The internal ``MCPConnectionCreate`` contract carries the
    *already-encrypted* secret because manifest import/export consumes
    it; the API surface accepts plaintext and encrypts here.
    """

    server_id: UUID = Field(...)
    organization_id: UUID = Field(...)
    client_id: str = Field(..., min_length=1, max_length=512)
    client_secret: str | None = Field(default=None, min_length=1)
    assertion_source_id: str | None = Field(default=None, min_length=1, max_length=100)
    server_url_override: str | None = Field(default=None, max_length=2048)
    available_in_chat: bool = Field(default=False)
    available_to_autonomous: bool = Field(default=False)


class MCPConnectionUpdateRequest(BaseModel):
    """Router-level update payload — plaintext ``client_secret`` if rotated."""

    client_id: str | None = Field(default=None, min_length=1, max_length=512)
    client_secret: str | None = Field(default=None, min_length=1)
    assertion_source_id: str | None = Field(default=None, min_length=1, max_length=100)
    server_url_override: str | None = Field(default=None, max_length=2048)
    available_in_chat: bool | None = Field(default=None)
    available_to_autonomous: bool | None = Field(default=None)
    service_oauth_token_id: UUID | None = Field(default=None)


class MCPConnectionRefreshToolsResponse(BaseModel):
    """Counts returned after a tool catalog refresh."""

    model_config = ConfigDict(from_attributes=True)

    total: int = Field(..., description="Total tool rows on the connection after sync")
    enabled: int = Field(..., description="Number that are currently enabled")
    disabled: int = Field(..., description="Number that are currently disabled")


class MCPConnectAuthorizeResponse(BaseModel):
    """Response for ``POST /connect`` when the linked OAuth provider uses
    the ``authorization_code`` flow.

    The frontend opens ``authorization_url`` in a popup; the vendor
    redirects back to ``/api/mcp/oauth/callback`` which completes the
    exchange.
    """

    flow: Literal["authorization_code"] = Field(default="authorization_code")
    authorization_url: str = Field(...)
    state: str = Field(...)


class MCPConnectActivateResponse(BaseModel):
    """Response for ``POST /connect`` when the linked OAuth provider uses
    the ``client_credentials`` flow.

    No popup — the server already exchanged client_id+secret for a token
    and stored it as ``service_oauth_token_id``.
    """

    flow: Literal["client_credentials"] = Field(default="client_credentials")
    success: bool = Field(...)
    service_oauth_token_id: UUID = Field(...)


# Discriminated union return type for the connect endpoints. The OpenAPI
# schema renders this as ``oneOf`` on ``flow``; the frontend branches on
# ``flow`` to decide whether to open a popup or just refetch.
MCPConnectResponse = Union[
    MCPConnectAuthorizeResponse, MCPConnectActivateResponse
]


# =============================================================================
# Helpers
# =============================================================================


def _connection_to_public(connection: MCPConnection) -> MCPConnectionPublic:
    """Convert ``MCPConnection`` ORM to its public response.

    The contract model intentionally omits ``encrypted_client_secret``;
    pydantic's ``from_attributes`` discards it during validation.
    """
    public = MCPConnectionPublic.model_validate(connection)
    public.credentials_configured = bool(connection.assertion_source_id or connection.encrypted_client_secret)
    if not public.credentials_configured:
        public.service_oauth_status = "disconnected"
    token = connection.service_oauth_token if connection.assertion_source_id else None
    if token is not None:
        if service_token_binding_error(connection, token):
            public.service_oauth_status = "failed"
            public.service_oauth_refresh_error = "The saved token does not match the connection."
        elif token.status == "failed":
            public.service_oauth_status = "failed"
            public.service_oauth_refresh_error = token.status_message
        elif token.expires_at is not None and token.expires_at <= datetime.now(timezone.utc):
            public.service_oauth_status = "expired"
        else:
            public.service_oauth_status = token.status
        public.service_oauth_last_refresh_attempt = token.last_refresh_at
    public.tools = [MCPConnectionToolPublic.model_validate(t) for t in connection.tools]
    return public


async def _get_shared_connection_or_404(
    ctx: Context,
    user: CurrentActiveUser,
    connection_id: UUID,
    operation: str,
) -> MCPConnection:
    """Load and authorize a shared connection at its persisted organization."""
    caller = await load_caller(ctx.db, user)
    reach = operation_reach(caller, operation)
    repo = MCPConnectionRepository(session=ctx.db, org_id=None)
    connection = await repo.get_connection(connection_id)
    if connection is None or not reach.covers(connection.organization_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP connection not found")
    require_operation(caller, operation, org_target(connection.organization_id))
    return connection


async def _enforce_can_write_org(
    ctx: Context, user: CurrentActiveUser, organization_id: UUID, operation: str
) -> None:
    """Authorize a shared connection mutation at the destination organization."""
    caller = await load_caller(ctx.db, user)
    require_operation(caller, operation, org_target(organization_id))


def _build_callback_redirect_uri() -> str:
    """The deterministic callback URL registered with the vendor.

    Spec §3 mandates this be fixed per Bifrost deployment so the admin
    can register exactly one redirect URI in the vendor's OAuth app.
    """
    public_url = get_settings().public_url.rstrip("/")
    return f"{public_url}/api/mcp/oauth/callback"


async def _load_service_token_for_connection_or_422(
    db: AsyncSession, connection: MCPConnection, token_id: UUID
) -> OAuthToken:
    """Load a PATCH-supplied service token after enforcing its binding.

    The relation is checked against the connection's persisted organization
    and server template rather than the caller's selected scope.
    """
    result = await db.execute(select(OAuthToken).where(OAuthToken.id == token_id))
    token = result.scalar_one_or_none()
    if service_token_binding_error(connection, token) is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Service OAuth token is not valid for this connection",
        )
    assert token is not None
    return token


async def _release_workload_binding(db: AsyncSession, connection: MCPConnection) -> None:
    token_id = connection.service_oauth_token_id
    connection.service_oauth_token = None
    connection.service_oauth_token_id = None
    connection.assertion_source_id = None
    connection.assertion_resource_url = None
    connection.updated_at = datetime.now(timezone.utc)
    await db.flush()
    if token_id is not None:
        await db.execute(delete(OAuthToken).where(
            OAuthToken.id == token_id,
            OAuthToken.mcp_workload_owner_id == connection.id,
        ))


async def _load_provider_or_400(
    ctx: Context, connection: MCPConnection
) -> OAuthProvider:
    """Resolve the OAuth provider linked to the connection's server template.

    Raises 400 if the template has no provider configured.
    """
    provider_id = connection.server.oauth_provider_id
    if provider_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Server template has no OAuth provider configured",
        )
    result = await ctx.db.execute(
        select(OAuthProvider).where(OAuthProvider.id == provider_id)
    )
    provider = result.scalar_one_or_none()
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth provider linked to server template is missing",
        )
    return provider


async def _build_authorization_url(
    ctx: Context,
    connection: MCPConnection,
    provider: OAuthProvider,
    state_token: str,
    code_verifier: str,
    redirect_uri: str,
) -> str:
    """Build the vendor's authorize URL for a connect popup.

    Uses the OAuth provider attached to the server template; we resolve
    URL placeholders ({entity_id}) the same way the integrations
    authorize flow does.
    """
    if not provider.authorization_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth provider missing authorization_url; cannot start flow",
        )

    defaults = await get_url_resolution_defaults(ctx.db, provider)
    resolved = resolve_url_template(provider.authorization_url, defaults=defaults)

    from src.services.mcp_client.oauth_state import pkce_challenge_for

    params = {
        "client_id": connection.client_id,
        "response_type": "code",
        "state": state_token,
        "redirect_uri": redirect_uri,
        "code_challenge": pkce_challenge_for(code_verifier),
        "code_challenge_method": "S256",
    }
    if provider.scopes:
        params["scope"] = " ".join(provider.scopes)
    if provider.audience:
        params["audience"] = provider.audience

    return append_query_params(resolved, params)


async def _verify_mcp_assertion(
    ctx: Context,
    organization_id: UUID,
    provider: OAuthProvider | None,
    source_id: str,
    client_id: str,
    resource_url: str,
    *,
    lock_identity: bool = False,
) -> dict:
    if provider is None or provider.oauth_flow_type != "client_credentials" or not provider.token_url:
        raise HTTPException(status_code=422, detail="Workload JWT requires a Client Credentials server.")
    if provider.audience:
        raise HTTPException(status_code=422, detail="This server uses an incompatible audience setting.")
    defaults = await get_url_resolution_defaults(ctx.db, provider)
    try:
        _, token = await exchange_bound_source(
            ctx.db,
            source_id, organization_id, "mcp",
            client_id=client_id,
            token_endpoint=resolve_url_template(provider.token_url, defaults=defaults),
            scope=" ".join(provider.scopes or []),
            resource_url=resource_url,
            lock_identity=lock_identity,
        )
    except AssertionSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return token


async def _activate_client_credentials(
    ctx: Context,
    connection: MCPConnection,
    provider: OAuthProvider,
) -> MCPConnectActivateResponse:
    """Run the ``client_credentials`` token exchange (server-to-server, no user).

    The OAuth provider row holds the schema (token_url, scopes, audience,
    flow_type). The actual ``client_id`` and ``client_secret`` come from
    the *connection* — each org has its own pair registered with the
    vendor — so we override the provider's stored credentials at the
    call site rather than using ``provider.client_id`` /
    ``provider.encrypted_client_secret``.
    """
    if not provider.token_url:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OAuth provider missing token_url; cannot exchange",
        )

    if connection.service_oauth_token_id is not None:
        binding_error = service_token_binding_error(
            connection, connection.service_oauth_token
        )
        if binding_error is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Existing service OAuth token is not valid for this connection",
            )

    if connection.assertion_source_id:
        result = await _verify_mcp_assertion(
            ctx, connection.organization_id, provider, connection.assertion_source_id, connection.client_id,
            connection.server_url_override or connection.server.server_url,
        )
    else:
        # Decrypt the per-org client_secret from the connection row.
        try:
            client_secret = decrypt_secret(connection.encrypted_client_secret)
        except Exception:
            logger.exception(
                "failed to decrypt client_secret for connection %s",
                log_safe(str(connection.id)),
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Stored client_secret could not be decrypted",
            )

        defaults = await get_url_resolution_defaults(ctx.db, provider)
        resolved_token_url = resolve_url_template(
            provider.token_url, defaults=defaults
        )

        oauth_client = OAuthProviderClient()
        scopes = " ".join(provider.scopes) if provider.scopes else ""
        success, result = await oauth_client.get_client_credentials_token(
            token_url=resolved_token_url,
            client_id=connection.client_id,
            client_secret=client_secret,
            scopes=scopes,
            audience=provider.audience,
        )

        if not success:
            # Don't echo upstream raw text — we trust the parsed error fields.
            error_msg = result.get("error_description") or result.get(
                "error", "client_credentials exchange failed"
            )
            logger.warning(
                "client_credentials exchange failed for connection %s: %s",
                log_safe(str(connection.id)),
                log_safe(str(error_msg)),
            )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Token exchange failed: {error_msg}",
            )

    token_row = await _store_mcp_service_token(ctx, connection, provider, result)
    logger.info(
        "client_credentials connection %s activated (token=%s)",
        log_safe(str(connection.id)),
        log_safe(str(token_row.id)),
    )
    return MCPConnectActivateResponse(
        flow="client_credentials",
        success=True,
        service_oauth_token_id=token_row.id,
    )


async def _store_mcp_service_token(
    ctx: Context, connection: MCPConnection, provider: OAuthProvider, result: dict,
) -> OAuthToken:
    if connection.service_oauth_token_id is not None and service_token_binding_error(
        connection, await ctx.db.get(OAuthToken, connection.service_oauth_token_id)
    ):
        raise HTTPException(status_code=422, detail="Existing service token is invalid for this connection.")
    access_token = result.get("access_token")
    if not access_token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Vendor returned no access_token",
        )

    # Persist as a new OAuthToken row, reuse if connection already had one.
    expires_at = result.get("expires_at")
    response_scopes_raw = result.get("scope", "")
    response_scopes = (
        response_scopes_raw.split(" ")
        if isinstance(response_scopes_raw, str) and response_scopes_raw
        else (provider.scopes or [])
    )

    encrypted_access = encrypt_secret(access_token).encode()

    if connection.service_oauth_token_id is not None:
        # Update in place — preserves FK referenced by other consumers.
        existing = await ctx.db.execute(
            select(OAuthToken).where(
                OAuthToken.id == connection.service_oauth_token_id
            )
        )
        token_row = existing.scalar_one_or_none()
    else:
        token_row = None

    if token_row is None:
        token_row = OAuthToken(
            organization_id=connection.organization_id,
            provider_id=provider.id,
            user_id=None,
            mcp_workload_owner_id=connection.id if connection.assertion_source_id else None,
            encrypted_access_token=encrypted_access,
            encrypted_refresh_token=None,
            expires_at=expires_at,
            scopes=response_scopes,
        )
        ctx.db.add(token_row)
        await ctx.db.flush()
        connection.service_oauth_token = token_row
        connection.service_oauth_token_id = token_row.id
    else:
        token_row.encrypted_access_token = encrypted_access
        token_row.encrypted_refresh_token = None
        token_row.expires_at = expires_at
        token_row.scopes = response_scopes
        token_row.updated_at = datetime.now(timezone.utc)

    now = datetime.now(timezone.utc)
    token_row.status = "completed"
    token_row.status_message = None
    token_row.last_refresh_at = now
    connection.updated_at = now
    await ctx.db.flush()

    return token_row


# =============================================================================
# Endpoints — admin CRUD
# =============================================================================


@router.get(
    "",
    response_model=list[MCPConnectionSummary],
    summary="List MCP connections",
)
async def list_mcp_connections(
    ctx: Context,
    user: CurrentActiveUser,
    server_id: UUID | None = Query(default=None),
    scope: str | None = Query(
        default=None,
        description=(
            "Platform admin filter: omit to see all orgs' connections, or "
            "pass an org UUID to filter to that org. Ignored for non-admins."
        ),
    ),
) -> list[MCPConnectionSummary]:
    """List MCP connections.

    Platform admins see all connections by default; pass ``?scope=<uuid>``
    to filter to a single org. Org users see only their own org's
    connections regardless of the ``scope`` parameter.
    """
    caller = await load_caller(ctx.db, user)
    reach = operation_reach(caller, "GET /api/mcp-connections")
    scope_org: UUID | None = None
    if scope is not None:
        try:
            scope_org = UUID(scope)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Invalid scope value: {scope}",
            ) from exc
        require_operation(caller, "GET /api/mcp-connections", org_target(scope_org))
    repo = MCPConnectionRepository(session=ctx.db, org_id=None)
    connections = await repo.list_connections(
        reach=reach, server_id=server_id, organization_id=scope_org
    )

    return [MCPConnectionSummary.model_validate(c) for c in connections]


@router.get("/assertion-sources", response_model=list[OAuthAssertionSourcePublic])
async def list_mcp_assertion_sources(
    organization_id: UUID, mcp_server_id: UUID, ctx: Context, user: CurrentActiveUser,
    server_url_override: str | None = Query(default=None, max_length=2048),
) -> list[OAuthAssertionSourcePublic]:
    caller = await load_caller(ctx.db, user)
    require_operation(caller, "GET /api/mcp-connections/assertion-sources", org_target(organization_id))
    server = await MCPServerRepository(
        session=ctx.db, org_id=organization_id, user_id=user.user_id
    ).get_server(mcp_server_id, connection_reach=NOWHERE)
    if server is None:
        raise HTTPException(status_code=404, detail="MCP server template not found")
    require_operation(
        caller, "GET /api/mcp-servers/{server_id}",
        org_target(shared_read_organization(caller, server.organization_id, selected_organization_id=organization_id)),
    )
    provider = await ctx.db.get(OAuthProvider, server.oauth_provider_id) if server.oauth_provider_id else None
    if not provider or provider.oauth_flow_type != "client_credentials" or not provider.token_url or provider.audience:
        return []
    defaults = await get_url_resolution_defaults(ctx.db, provider)
    try:
        return await available_sources(
            ctx.db,
            organization_id, "mcp",
            token_endpoint=resolve_url_template(provider.token_url, defaults=defaults),
            scope=" ".join(provider.scopes or []),
            resource_url=server_url_override or server.server_url,
        )
    except AssertionSourceError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post(
    "",
    response_model=MCPConnectionPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Create MCP connection",
)
async def create_mcp_connection(
    request: MCPConnectionCreateRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> MCPConnectionPublic:
    """Create a per-org connection under a server template.

    Encrypts the client_secret at rest using the same envelope encryption
    as ``oauth_providers.encrypted_client_secret``.
    """
    await _enforce_can_write_org(
        ctx, user, request.organization_id, operation="POST /api/mcp-connections"
    )

    server_repo = MCPServerRepository(
        session=ctx.db,
        org_id=request.organization_id,
        user_id=user.user_id,
    )
    server = await server_repo.get_server(request.server_id, connection_reach=NOWHERE)
    if server is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP server template not found",
        )
    caller = await load_caller(ctx.db, user)
    require_operation(
        caller,
        "GET /api/mcp-servers/{server_id}",
        org_target(
            shared_read_organization(
                caller,
                server.organization_id,
                selected_organization_id=request.organization_id,
            )
        ),
    )

    if bool(request.assertion_source_id) == bool(request.client_secret):
        raise HTTPException(status_code=422, detail="Choose one client authentication method.")
    assertion = None
    provider = None
    resource_url = request.server_url_override or server.server_url
    if request.assertion_source_id:
        provider = await ctx.db.get(OAuthProvider, server.oauth_provider_id) if server.oauth_provider_id else None
        assertion = await _verify_mcp_assertion(
            ctx, request.organization_id, provider, request.assertion_source_id, request.client_id, resource_url, lock_identity=True,
        )
    connection = MCPConnection(
        server_id=request.server_id,
        organization_id=request.organization_id,
        client_id=request.client_id,
        encrypted_client_secret=encrypt_secret(request.client_secret) if request.client_secret else "",
        assertion_source_id=request.assertion_source_id,
        assertion_resource_url=resource_url if request.assertion_source_id else None,
        server_url_override=request.server_url_override,
        available_in_chat=request.available_in_chat,
        available_to_autonomous=request.available_to_autonomous,
    )
    ctx.db.add(connection)
    await ctx.db.flush()
    if assertion is not None and provider is not None:
        connection.server = server
        await _store_mcp_service_token(ctx, connection, provider, assertion)
    # Reload via repo so all eager-load options are honored (server, tools).
    conn_repo = MCPConnectionRepository(
        session=ctx.db,
        org_id=request.organization_id,
        user_id=user.user_id,
    )
    refreshed = await conn_repo.get_connection(connection.id)
    assert refreshed is not None  # we just inserted it
    logger.info(
        f"Created MCP connection {refreshed.id} for org {log_safe(request.organization_id)} "
        f"on server {log_safe(request.server_id)}"
    )
    return _connection_to_public(refreshed)


@router.get(
    "/{connection_id}",
    response_model=MCPConnectionPublic,
    summary="Get MCP connection",
)
async def get_mcp_connection(
    connection_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
) -> MCPConnectionPublic:
    """Get a single connection with its tool catalog."""
    connection = await _get_shared_connection_or_404(
        ctx, user, connection_id, operation="GET /api/mcp-connections/{connection_id}"
    )
    return _connection_to_public(connection)


@router.patch(
    "/{connection_id}",
    response_model=MCPConnectionPublic,
    summary="Update MCP connection",
)
async def update_mcp_connection(
    connection_id: UUID,
    request: MCPConnectionUpdateRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> MCPConnectionPublic:
    """Update a connection.

    If ``client_secret`` is supplied it is re-encrypted before persist.
    All other fields are passed through verbatim.
    """
    connection = await _get_shared_connection_or_404(
        ctx, user, connection_id, operation="PATCH /api/mcp-connections/{connection_id}"
    )

    await ctx.db.execute(select(MCPConnection.id).where(
        MCPConnection.id == connection.id
    ).with_for_update())
    await ctx.db.refresh(connection, ["assertion_source_id", "assertion_resource_url", "client_id", "server_url_override", "service_oauth_token_id"])
    update_fields = request.model_dump(exclude_unset=True)
    prior_source = connection.assertion_source_id
    if prior_source and update_fields == {"service_oauth_token_id": None}:
        await _release_workload_binding(ctx.db, connection)
        await ctx.db.flush()
        return _connection_to_public(await _get_shared_connection_or_404(
            ctx, user, connection_id, operation="GET /api/mcp-connections/{connection_id}",
        ))
    source_id = update_fields.get("assertion_source_id", prior_source)
    client_id = update_fields.get("client_id", connection.client_id)
    assertion = None
    provider = None
    if source_id and ({"assertion_source_id", "client_id", "client_secret", "server_url_override"} & update_fields.keys()):
        if request.client_secret:
            raise HTTPException(status_code=422, detail="Choose one client authentication method.")
        if not client_id:
            raise HTTPException(status_code=422, detail="Choose an identity source with a client ID.")
        provider = await _load_provider_or_400(ctx, connection)
        resource_url = update_fields.get("server_url_override", connection.server_url_override) or connection.server.server_url
        assertion = await _verify_mcp_assertion(
            ctx, connection.organization_id, provider, source_id, client_id, resource_url, lock_identity=True,
        )
        if not prior_source:
            connection.service_oauth_token = None
            connection.service_oauth_token_id = None
        connection.assertion_resource_url = resource_url
        connection.encrypted_client_secret = ""
    elif prior_source and not source_id:
        if not request.client_secret:
            raise HTTPException(status_code=422, detail="Enter a client secret to change authentication.")
        if request.service_oauth_token_id is not None:
            raise HTTPException(status_code=422, detail="Reconnect the service after changing client authentication.")
        await _release_workload_binding(ctx.db, connection)
    service_token_id = update_fields.get("service_oauth_token_id")
    if source_id and "service_oauth_token_id" in update_fields:
        raise HTTPException(status_code=422, detail="Workload JWT manages the service token for this connection.")
    if service_token_id is not None:
        await _load_service_token_for_connection_or_422(
            ctx.db, connection, service_token_id
        )

    plaintext_secret = update_fields.pop("client_secret", None)
    if plaintext_secret is not None:
        connection.encrypted_client_secret = encrypt_secret(plaintext_secret)
        connection.assertion_resource_url = None

    for key, value in update_fields.items():
        setattr(connection, key, value)
    connection.updated_at = datetime.now(timezone.utc)

    await ctx.db.flush()
    if assertion is not None and provider is not None:
        await _store_mcp_service_token(ctx, connection, provider, assertion)
    refreshed = await _get_shared_connection_or_404(
        ctx, user, connection_id, operation="GET /api/mcp-connections/{connection_id}"
    )
    logger.info("Updated MCP connection %s", log_safe(str(connection_id)))
    return _connection_to_public(refreshed)


@router.delete(
    "/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete MCP connection",
    description=(
        "Hard delete. Cascades to tool catalog rows and per-user "
        "credentials per the FK definitions."
    ),
)
async def delete_mcp_connection(
    connection_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
) -> None:
    """Delete a connection (cascade)."""
    await _get_shared_connection_or_404(
        ctx, user, connection_id, operation="DELETE /api/mcp-connections/{connection_id}"
    )

    await ctx.db.execute(delete(MCPConnection).where(MCPConnection.id == connection_id))
    await ctx.db.flush()
    logger.info("Deleted MCP connection %s", log_safe(str(connection_id)))


# =============================================================================
# Endpoints — per-tool catalog overrides
# =============================================================================


class MCPToolPatchRequest(BaseModel):
    """Body for ``PATCH /api/mcp-connections/{cid}/tools/{tid}``."""

    enabled: bool | None = Field(
        default=None,
        description=(
            "Admin override. False removes this tool from the catalog "
            "surfaced to agents; True puts it back. Independent from the "
            "auto-disable that catalog sync applies when a tool disappears "
            "from the vendor's tools/list (those carry a "
            "disabled_reason starting with 'Removed from server catalog')."
        ),
    )


@router.patch(
    "/{connection_id}/tools/{tool_id}",
    response_model=MCPConnectionToolPublic,
    summary="Update a single tool in the connection's catalog",
    description=(
        "Toggle ``enabled`` for one tool on a connection. Used by the "
        "Connection edit UI when an admin opts a tool out of the catalog. "
        "Setting enabled=true clears any auto-set ``disabled_reason``; "
        "setting enabled=false records ``Manually disabled by admin`` "
        "so a future catalog sync won't auto-re-enable it."
    ),
)
async def update_mcp_connection_tool(
    connection_id: UUID,
    tool_id: UUID,
    request: MCPToolPatchRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> MCPConnectionToolPublic:
    """Update one tool's enabled flag on a connection's catalog."""
    from src.models.orm.external_mcp import MCPConnectionTool

    await _get_shared_connection_or_404(
        ctx, user, connection_id, operation="PATCH /api/mcp-connections/{connection_id}/tools/{tool_id}"
    )

    tool_q = await ctx.db.execute(
        select(MCPConnectionTool).where(
            MCPConnectionTool.id == tool_id,
            MCPConnectionTool.connection_id == connection_id,
        )
    )
    tool = tool_q.scalar_one_or_none()
    if tool is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="MCP connection tool not found",
        )

    if request.enabled is not None and request.enabled != tool.enabled:
        tool.enabled = request.enabled
        if request.enabled:
            # Re-enabling clears the auto-disable marker so a future catalog
            # sync's "still missing from vendor's tools/list" check has clean
            # state to work from.
            tool.disabled_reason = None
        else:
            tool.disabled_reason = "Manually disabled by admin"
        tool.updated_at = datetime.now(timezone.utc)

    await ctx.db.flush()
    await ctx.db.refresh(tool)
    return MCPConnectionToolPublic.model_validate(tool)


# =============================================================================
# Endpoints — refresh tools / connect (admin)
# =============================================================================


@router.post(
    "/{connection_id}/refresh-tools",
    response_model=MCPConnectionRefreshToolsResponse,
    summary="Refresh tool catalog",
    description=(
        "Calls ``tools/list`` on the vendor and upserts ``mcp_connection_tools``. "
        "Tools that disappear are flagged ``enabled=False`` rather than deleted "
        "(see ``catalog_sync`` docstring)."
    ),
)
async def refresh_tools(
    connection_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
) -> MCPConnectionRefreshToolsResponse:
    """Refresh the per-connection tool catalog."""
    connection = await _get_shared_connection_or_404(
        ctx, user, connection_id, operation="POST /api/mcp-connections/{connection_id}/refresh-tools"
    )

    try:
        tools = await catalog_sync.sync_catalog(connection, ctx.db)
    except Exception as exc:
        logger.warning(
            "refresh-tools failed for connection %s: %s",
            log_safe(str(connection_id)),
            log_safe(str(exc)),
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Catalog sync failed: {exc}",
        )

    enabled = sum(1 for t in tools if t.enabled)
    return MCPConnectionRefreshToolsResponse(
        total=len(tools),
        enabled=enabled,
        disabled=len(tools) - enabled,
    )


@router.post(
    "/{connection_id}/connect",
    response_model=MCPConnectResponse,
    summary="Initiate or activate the shared service connection",
    description=(
        "Branches on the linked OAuth provider's ``oauth_flow_type``:\n\n"
        "- ``authorization_code`` — returns the vendor's authorize URL plus "
        "the signed ``state`` token. The frontend opens the URL in a popup; "
        "the vendor redirects back to ``/api/mcp/oauth/callback`` which "
        "completes the exchange and writes ``service_oauth_token_id`` on "
        "the connection.\n\n"
        "- ``client_credentials`` — performs a server-to-server token "
        "exchange using the connection's client_id+secret and persists the "
        "resulting access token as ``service_oauth_token_id``. Synchronous, "
        "no popup."
    ),
)
async def connect_service_token(
    connection_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
) -> MCPConnectResponse:
    """Begin or complete the service-token flow."""
    connection = await _get_shared_connection_or_404(
        ctx, user, connection_id, operation="POST /api/mcp-connections/{connection_id}/connect"
    )

    provider = await _load_provider_or_400(ctx, connection)

    if provider.oauth_flow_type == "client_credentials":
        locked_id = await ctx.db.scalar(select(MCPConnection.id).where(
            MCPConnection.id == connection.id,
        ).with_for_update())
        if locked_id is None:
            raise HTTPException(status_code=404, detail="MCP connection not found")
        await ctx.db.refresh(connection, [
            "client_id", "encrypted_client_secret", "assertion_source_id", "assertion_resource_url",
            "server_url_override", "service_oauth_token_id", "service_oauth_token",
        ])
        try:
            return await _activate_client_credentials(ctx, connection, provider)
        except HTTPException as exc:
            token = connection.service_oauth_token
            if connection.assertion_source_id and token and token.mcp_workload_owner_id == connection.id:
                token.status = "failed"
                token.status_message = str(exc.detail)[:200]
                token.last_refresh_at = datetime.now(timezone.utc)
                # Persist the attempt on the saved connection even when the
                # exchange failed and the request returns an error.
                await ctx.db.commit()
            raise

    redirect_uri = _build_callback_redirect_uri()
    code_verifier = generate_pkce_verifier()
    state_token, nonce = encode_state(
        connection_id=connection_id,
        flow_type="service",
        pkce_verifier=code_verifier,
        redirect_uri=redirect_uri,
    )
    await remember_nonce(nonce)

    authorization_url = await _build_authorization_url(
        ctx, connection, provider, state_token, code_verifier, redirect_uri
    )
    return MCPConnectAuthorizeResponse(
        flow="authorization_code",
        authorization_url=authorization_url,
        state=state_token,
    )


# =============================================================================
# Endpoints — per-user (delegated) connect
# =============================================================================


@me_router.get(
    "/{connection_id}/connect",
    response_model=MCPConnectAuthorizeResponse,
    summary="Initiate per-user OAuth flow",
    description=(
        "Per-user delegated connect. Returns the vendor's authorize URL "
        "with state encoded for the *user* flow — the callback writes a "
        "``user_mcp_credentials`` row instead of touching "
        "``mcp_connections.service_oauth_token_id``.\n\n"
        "Per-user delegation is only meaningful for ``authorization_code`` "
        "providers; ``client_credentials`` connections are rejected with "
        "400."
    ),
)
async def connect_user_credential(
    connection_id: UUID,
    ctx: Context,
) -> MCPConnectAuthorizeResponse:
    """Begin a per-user OAuth flow for the caller."""
    connection = await _get_shared_connection_or_404(
        ctx,
        ctx.user,
        connection_id,
        "GET /api/mcp-connections/{connection_id}",
    )
    # No write-org enforcement for the per-user path: the user is
    # connecting their own credentials, which they're entitled to do
    # provided they can see the connection.

    provider = await _load_provider_or_400(ctx, connection)
    if provider.oauth_flow_type != "authorization_code":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Per-user delegated connections are only supported for "
                "authorization_code flows"
            ),
        )

    redirect_uri = _build_callback_redirect_uri()
    code_verifier = generate_pkce_verifier()
    state_token, nonce = encode_state(
        connection_id=connection_id,
        flow_type="user",
        pkce_verifier=code_verifier,
        user_id=ctx.user.user_id,
        redirect_uri=redirect_uri,
    )
    await remember_nonce(nonce)

    authorization_url = await _build_authorization_url(
        ctx, connection, provider, state_token, code_verifier, redirect_uri
    )
    return MCPConnectAuthorizeResponse(
        flow="authorization_code",
        authorization_url=authorization_url,
        state=state_token,
    )


# =============================================================================
# Per-user credentials enumeration / disconnect
# =============================================================================


@me_router.get(
    "",
    response_model=list[UserMCPCredentialPublic],
    summary="List the caller's per-user MCP credentials",
    description=(
        "Returns one row per MCP connection the caller has personally "
        "OAuth'd. Includes the OAuth token's expiry so the UI can render "
        "'expires in N days'. Does not return the bearer token itself."
    ),
)
async def list_user_credentials(ctx: Context) -> list[UserMCPCredentialPublic]:
    stmt = (
        select(UserMCPCredential)
        .options(joinedload(UserMCPCredential.oauth_token))
        .where(UserMCPCredential.user_id == ctx.user.user_id)
    )
    rows = (await ctx.db.execute(stmt)).scalars().all()
    return [UserMCPCredentialPublic.model_validate(r) for r in rows]


@me_router.delete(
    "/{connection_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Disconnect (forget) the caller's per-user credential",
    description=(
        "Deletes the caller's user_mcp_credentials row for this connection "
        "and the underlying oauth_tokens row. Idempotent — returns 204 "
        "whether or not a credential existed."
    ),
)
async def disconnect_user_credential(connection_id: UUID, ctx: Context) -> None:
    cred_q = (
        select(UserMCPCredential)
        .where(UserMCPCredential.user_id == ctx.user.user_id)
        .where(UserMCPCredential.connection_id == connection_id)
    )
    cred = (await ctx.db.execute(cred_q)).scalar_one_or_none()
    if cred is None:
        return  # idempotent: nothing to do

    token_id = cred.oauth_token_id
    await ctx.db.execute(
        delete(UserMCPCredential).where(UserMCPCredential.id == cred.id)
    )
    # Tokens are CASCADE-deleted from credentials, but we own the lifecycle
    # for the per-user case: drop the token explicitly so it doesn't linger
    # if some future schema change drops the cascade.
    await ctx.db.execute(delete(OAuthToken).where(OAuthToken.id == token_id))
    await ctx.db.commit()
    logger.info(
        "user mcp credential disconnected: user=%s connection=%s",
        log_safe(str(ctx.user.user_id)),
        log_safe(str(connection_id)),
    )
