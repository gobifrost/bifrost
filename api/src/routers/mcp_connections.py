"""External MCP clients and personal grants.

A template client stores tool approvals and OAuth client configuration.
Only an organization connection can also have a shared service identity.
Administrators manage each client in its persisted scope. Users with read
access can connect their own account to an enabled client. Credential
enumeration and disconnect are restricted to the signed-in user.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal, Union
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field

from shared.connection_fields import ConnectionFieldSource, FieldValues
from sqlalchemy import delete, or_, select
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
from src.models.orm.external_mcp import MCPConnection, MCPServer, UserMCPCredential
from src.models.orm.oauth import OAuthProvider, OAuthToken
from src.models.orm.organizations import Organization
from src.repositories.external_mcp import (
    MCPConnectionRepository,
    MCPServerRepository,
    delete_personal_tokens,
)
from src.services.mcp_client import catalog_sync
from src.services.connection_fields import inspect_fields
from src.services.mcp_client.destination import (
    Destination, bound_destination, client_metadata_url, destination, is_private_catalog, public_client_id,
)
from src.services.mcp_client.auth_resolution import service_token_binding_error
from src.services.mcp_client.personal import personal_client_for_user, select_personal_client
from src.services.mcp_client.oauth_state import (
    browser_proof,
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

    connection_field_overrides: FieldValues = Field(default_factory=dict)
    server_id: UUID = Field(...)
    organization_id: UUID | None = Field(..., description="Null selects the private template client.")
    token_endpoint_auth_method: Literal["none", "client_secret_basic", "client_secret_post"] | None = None
    client_id: str = Field(..., min_length=1, max_length=512)
    client_secret: str | None = Field(default=None, min_length=1)
    assertion_source_id: str | None = Field(default=None, min_length=1, max_length=100)
    server_url_override: str | None = Field(default=None, max_length=2048)
    available_in_chat: bool = Field(default=False)
    available_to_autonomous: bool = Field(default=False)


class MCPConnectionUpdateRequest(BaseModel):
    """Router-level update payload — plaintext ``client_secret`` if rotated."""

    connection_field_overrides: FieldValues = Field(default_factory=dict)
    use_personal_connections: bool = Field(default_factory=lambda: True)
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


async def _connection_to_public(ctx: Context, connection: MCPConnection) -> MCPConnectionPublic:
    """Convert ``MCPConnection`` ORM to its public response.

    The contract model intentionally omits ``encrypted_client_secret``;
    pydantic's ``from_attributes`` discards it during validation.
    """
    public = MCPConnectionPublic.model_validate(connection)
    fields = await inspect_fields(
        ctx.db,
        connection.server.connection_fields or [],
        connection.organization_id,
        connection.connection_field_overrides or {},
    )
    public.connection_field_sources = [
        ConnectionFieldSource(
            key=field.key,
            label=field.label,
            managed=field.managed,
            source=field.source,
        )
        for field in fields
    ]
    public.credentials_configured = bool(connection.assertion_source_id or connection.encrypted_client_secret or connection.token_endpoint_auth_method == "none")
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
    if connection is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP connection not found")
    target = connection.organization_id
    if target is None and operation.startswith("GET "):
        target = shared_read_organization(caller, None)
        if not is_private_catalog(connection) and not reach.covers(None):
            raise HTTPException(404, "MCP connection not found")
    if not reach.covers(target):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP connection not found")
    require_operation(caller, operation, org_target(target))
    return connection


async def _enforce_can_write_org(
    ctx: Context, user: CurrentActiveUser, organization_id: UUID | None, operation: str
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
    target: Destination,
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

    resolved = target.authorization_url

    from src.services.mcp_client.oauth_state import pkce_challenge_for

    params = {
        "client_id": connection.client_id,
        "response_type": "code",
        "state": state_token,
        "redirect_uri": redirect_uri,
        "code_challenge": pkce_challenge_for(code_verifier),
        "code_challenge_method": "S256",
    }
    params["resource"] = target.url
    if target.scopes:
        params["scope"] = " ".join(target.scopes)
    if target.audience:
        params["audience"] = target.audience

    return append_query_params(resolved, params)


async def _verify_mcp_assertion(
    ctx: Context,
    organization_id: UUID | None,
    provider: OAuthProvider | None,
    source_id: str,
    client_id: str,
    resource_url: str,
    *,
    lock_identity: bool = False,
) -> dict:
    if organization_id is None or provider is None or provider.oauth_flow_type != "client_credentials" or not provider.token_url:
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

    target = None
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

        try:
            target = await destination(ctx.db, connection, provider)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        oauth_client = OAuthProviderClient()
        scopes = " ".join(target.scopes)
        success, result = await oauth_client.get_client_credentials_token(
            token_url=target.token_url,
            client_id=connection.client_id,
            client_secret=client_secret,
            scopes=scopes,
            audience=target.audience,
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
    if target is not None:
        token_row.mcp_destination = target.fingerprint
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
    """Configure an organization connection or a template’s private OAuth client.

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

    if server.organization_id not in (None, request.organization_id):
        raise HTTPException(422, "The server is not available in this organization.")
    if request.organization_id is None:
        provider = await ctx.db.get(OAuthProvider, server.oauth_provider_id) if server.oauth_provider_id else None
        if not server.allow_personal_connections or not provider or provider.oauth_flow_type != "authorization_code":
            raise HTTPException(422, "Enable personal connections on an authorization code template first.")
        if (request.connection_field_overrides or request.server_url_override is not None or request.assertion_source_id
                or request.available_in_chat or request.available_to_autonomous):
            raise HTTPException(422, "A private template cannot have organization overrides or shared access.")
        if public_client_id(server.discovery_metadata):
            raise HTTPException(409, "This template already uses Bifrost client identity.")
        if await ctx.db.scalar(select(MCPConnection.id).where(
            MCPConnection.server_id == server.id, MCPConnection.organization_id.is_(None)
        )):
            raise HTTPException(409, "A private client is already configured for this template.")
    if request.connection_field_overrides.keys() - {f["key"] for f in server.connection_fields}:
        raise HTTPException(422, "Overrides must reference declared connection fields.")
    metadata_client = request.client_id == client_metadata_url()
    method = request.token_endpoint_auth_method or ("none" if metadata_client else "client_secret_post")
    public_client = method == "none"
    if metadata_client and not public_client:
        raise HTTPException(422, "Bifrost client identity requires a public client.")
    if public_client or method == "client_secret_basic":
        oauth = await ctx.db.get(OAuthProvider, server.oauth_provider_id) if server.oauth_provider_id else None
        if not oauth or oauth.oauth_flow_type != "authorization_code" or request.assertion_source_id:
            raise HTTPException(422, "This client authentication requires an authorization code flow.")
        if metadata_client and not request.client_id.startswith("https://"):
            raise HTTPException(422, "URL client identity requires HTTPS.")
    if sum(map(bool, [request.assertion_source_id, request.client_secret, public_client])) != 1:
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
        connection_field_overrides=request.connection_field_overrides,
        server_id=request.server_id,
        organization_id=request.organization_id,
        client_id=request.client_id,
        token_endpoint_auth_method=method,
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
    return await _connection_to_public(ctx, refreshed)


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
    return await _connection_to_public(ctx, connection)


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
    if request.connection_field_overrides.keys() - {f["key"] for f in connection.server.connection_fields}:
        raise HTTPException(422, "Overrides must reference declared connection fields.")
    if connection.organization_id is None:
        if connection.client_id == client_metadata_url():
            raise HTTPException(422, "Manage Bifrost client identity on the server template.")
        if update_fields.keys() - {"client_id", "client_secret"}:
            raise HTTPException(422, "Only the private OAuth client can be edited here.")
        if "client_id" in update_fields and not request.client_id:
            raise HTTPException(422, "A client ID is required.")
    prior_source = connection.assertion_source_id
    if prior_source and update_fields == {"service_oauth_token_id": None}:
        await _release_workload_binding(ctx.db, connection)
        await ctx.db.flush()
        return await _connection_to_public(ctx, await _get_shared_connection_or_404(
            ctx, user, connection_id, operation="GET /api/mcp-connections/{connection_id}",
        ))
    source_id = update_fields.get("assertion_source_id", prior_source)
    client_id = update_fields.get("client_id", connection.client_id)
    if connection.token_endpoint_auth_method == "none" and (request.client_secret or source_id):
        raise HTTPException(422, "A public client cannot use a secret or workload identity.")
    if client_id == client_metadata_url() and connection.token_endpoint_auth_method != "none":
        raise HTTPException(422, "Bifrost client identity requires a public client.")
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
    return await _connection_to_public(ctx, refreshed)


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
    connection = await _get_shared_connection_or_404(
        ctx, user, connection_id, operation="DELETE /api/mcp-connections/{connection_id}"
    )
    if connection.organization_id is None and connection.client_id == client_metadata_url():
        raise HTTPException(422, "Manage Bifrost client identity on the server template.")

    await delete_personal_tokens(ctx.db, server_id=connection.server_id, connection_id=connection_id)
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
    personal: bool = False,
) -> MCPConnectionRefreshToolsResponse:
    """Refresh the per-connection tool catalog."""
    connection = await _get_shared_connection_or_404(
        ctx, user, connection_id, operation="POST /api/mcp-connections/{connection_id}/refresh-tools"
    )

    if connection.organization_id is None and not personal:
        raise HTTPException(422, "Refresh the private catalog with your own account.")
    if personal:
        await _require_interactive_user(ctx)
        await ctx.db.refresh(connection.server, ["oauth_provider"])
    try:
        tools = await catalog_sync.sync_catalog(
            connection, ctx.db, personal_user_id=user.user_id if personal else None,
        )
    except Exception as exc:
        logger.warning("Catalog refresh failed for %s (%s)", connection_id, type(exc).__name__)
        raise HTTPException(400, "Catalog sync failed. Check the connection and try again.") from exc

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

    if connection.organization_id is None:
        raise HTTPException(422, "A private template cannot use a shared service account.")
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

    try:
        target = await destination(ctx.db, connection, provider)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    redirect_uri = _build_callback_redirect_uri()
    code_verifier = generate_pkce_verifier()
    state_token, nonce = encode_state(
        connection_id=connection_id,
        flow_type="service",
        destination=target.fingerprint,
        pkce_verifier=code_verifier,
        redirect_uri=redirect_uri,
    )
    await remember_nonce(nonce)

    authorization_url = await _build_authorization_url(
        target, connection, provider, state_token, code_verifier, redirect_uri
    )
    return MCPConnectAuthorizeResponse(
        flow="authorization_code",
        authorization_url=authorization_url,
        state=state_token,
    )


# =============================================================================
# Endpoints — per-user (delegated) connect
# =============================================================================


async def _require_interactive_user(ctx: Context) -> None:
    from shared.sdk_integrations import IntegrationServiceError, require_personal_connection_caller

    try:
        await require_personal_connection_caller(await load_caller(ctx.db, ctx.user))
    except IntegrationServiceError:
        raise HTTPException(403, "Sign in with your own account to connect.") from None


class MCPPersonalField(BaseModel):
    key: str
    label: str
    managed: bool
    source: str
    has_value: bool


class MCPPersonalConnection(BaseModel):
    server_id: UUID
    connection_id: UUID
    inherited_connection_ids: list[UUID] = Field(default_factory=list)
    organization_id: UUID | None
    organization_name: str | None
    connection_name: str
    logo_url: str | None
    status: Literal["connected", "needs_setup", "needs_reconnect", "not_connected"]
    requested_scopes: list[str] = Field(default_factory=list)
    fields: list[MCPPersonalField]


@me_router.get("/available")
async def available_personal_connections(
    ctx: Context, organization_id: UUID | None = None,
) -> list[MCPPersonalConnection]:
    """List approved templates without disclosing saved field values or client credentials."""
    caller = await load_caller(ctx.db, ctx.user)
    reach = operation_reach(caller, "GET /api/mcp-connections")
    query = (
        select(MCPConnection, OAuthProvider, OAuthToken, Organization.name, UserMCPCredential.id)
        .outerjoin(Organization, Organization.id == MCPConnection.organization_id)
        .join(MCPServer, MCPConnection.server_id == MCPServer.id)
        .join(OAuthProvider, OAuthProvider.id == MCPServer.oauth_provider_id)
        .outerjoin(UserMCPCredential, (UserMCPCredential.connection_id == MCPConnection.id)
                   & (UserMCPCredential.user_id == ctx.user.user_id))
        .outerjoin(OAuthToken, (OAuthToken.id == UserMCPCredential.oauth_token_id)
                   & (OAuthToken.user_id == ctx.user.user_id)
                   & OAuthToken.organization_id.is_not_distinct_from(MCPConnection.organization_id)
                   & (OAuthToken.provider_id == OAuthProvider.id))
        .options(joinedload(MCPConnection.server))
        .where(
            or_(MCPConnection.organization_id.is_(None), Organization.is_active.is_(True)),
            MCPServer.is_active.is_(True), MCPServer.allow_personal_connections.is_(True),
            MCPServer.organization_id.is_(None) | (MCPServer.organization_id == MCPConnection.organization_id),
            OAuthProvider.oauth_flow_type == "authorization_code",
        ).order_by(MCPServer.name, MCPConnection.organization_id.is_not(None), Organization.name, MCPConnection.id)
    )
    if organization_id is not None:
        if not reach.covers(organization_id):
            return []
        query = query.where(or_(MCPConnection.organization_id == organization_id, MCPConnection.organization_id.is_(None)))
    if (allowed := reach.where(MCPConnection.organization_id)) is not None:
        query = query.where(or_(allowed, MCPConnection.organization_id.is_(None)) if not reach.is_empty else allowed)
    rows: list[MCPPersonalConnection] = []
    choices = (await ctx.db.execute(query)).unique().all()
    templates = {c.server_id: c for c, *_ in choices if c.organization_id is None}
    inherited: dict[UUID, list[UUID]] = {}
    hidden: set[UUID] = set()
    for connection, _, _, _, grant_id in choices:
        if connection.organization_id is None:
            continue
        template = templates.get(connection.server_id)
        if template is None:
            continue
        selected = await select_personal_client(
            ctx.db, connection, template, has_grant=grant_id is not None,
        )
        if selected.id == template.id:
            inherited.setdefault(template.id, []).append(connection.id)
            hidden.add(connection.id)
        elif organization_id is not None:
            # A scoped App must honor overrides and explicit opt-outs.
            hidden.add(template.id)

    for connection, provider, token, org_name, _ in choices:
        if not connection.use_personal_connections or connection.id in hidden:
            continue
        server = connection.server
        fields = await inspect_fields(
            ctx.db, server.connection_fields, connection.organization_id, connection.connection_field_overrides,
            token.mcp_field_values if token else None,
        )
        state: Literal["connected", "needs_setup", "needs_reconnect", "not_connected"] = "not_connected"
        if (any(f.managed and not f.value for f in fields) or not provider.authorization_url or not provider.token_url
                or (connection.token_endpoint_auth_method != "none" and not connection.encrypted_client_secret)):
            state = "needs_setup"
        elif token is not None:
            try:
                await bound_destination(ctx.db, connection, token, provider)
                expired = token.expires_at and token.expires_at <= datetime.now(timezone.utc)
                state = "needs_reconnect" if (
                    (expired and not token.encrypted_refresh_token) or not token.encrypted_access_token
                    or token.status in {"failed", "revoked", "expired"}
                ) else "connected"
            except ValueError:
                state = "needs_reconnect"
        rows.append(MCPPersonalConnection(
            server_id=connection.server_id, inherited_connection_ids=inherited.get(connection.id, []),
            connection_id=connection.id, organization_id=connection.organization_id,
            organization_name=org_name, connection_name=server.name,
            logo_url=server.logo_url, status=state, requested_scopes=provider.scopes or [],
            fields=[MCPPersonalField(key=f.key, label=f.label, managed=f.managed, source=f.source,
                                     has_value=f.value is not None) for f in fields],
        ))
    return rows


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
    response: Response,
    ctx: Context,
) -> MCPConnectAuthorizeResponse:
    """Begin a per-user OAuth flow for the caller."""
    return await _begin_user_connection(ctx, response, connection_id, {})


@me_router.post("/{connection_id}/connect")
async def connect_with_fields(
    connection_id: UUID, ctx: Context, field_values: FieldValues, response: Response,
) -> MCPConnectAuthorizeResponse:
    return await _begin_user_connection(ctx, response, connection_id, field_values)


async def _begin_user_connection(
    ctx: Context, response: Response, connection_id: UUID, field_values: dict[str, str],
) -> MCPConnectAuthorizeResponse:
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

    await _require_interactive_user(ctx)
    allowed = {f["key"] for f in connection.server.connection_fields if not f.get("managed", True)}
    if field_values.keys() - allowed:
        raise HTTPException(422, "Only personal fields can be supplied")
    if not connection.use_personal_connections or not connection.server.allow_personal_connections:
        raise HTTPException(403, "Personal connections are disabled")
    selected = await personal_client_for_user(ctx.db, connection, ctx.user.user_id)
    if selected.id != connection.id:
        raise HTTPException(409, "This connection uses the template sign-in. Refresh your connections.")
    try:
        target = await destination(ctx.db, connection, provider, field_values)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    redirect_uri = _build_callback_redirect_uri()
    code_verifier = generate_pkce_verifier()
    state_token, nonce = encode_state(
        connection_id=connection_id,
        flow_type="user",
        destination=target.fingerprint,
        field_values=field_values,
        pkce_verifier=code_verifier,
        user_id=ctx.user.user_id,
        redirect_uri=redirect_uri,
    )
    response.set_cookie(
        key=f"mcp_connect_{nonce}", value=browser_proof(code_verifier, nonce),
        httponly=True, secure=redirect_uri.startswith("https://"), samesite="lax",
        max_age=600, path="/api/mcp/oauth/callback",
    )
    response.headers["Cache-Control"] = "no-store"
    await remember_nonce(nonce)

    authorization_url = await _build_authorization_url(
        target, connection, provider, state_token, code_verifier, redirect_uri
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
    # The foreign key cascades from token to credential, never in reverse.
    await ctx.db.execute(delete(OAuthToken).where(OAuthToken.id == token_id, OAuthToken.user_id == ctx.user.user_id))
    await ctx.db.commit()
    logger.info(
        "user mcp credential disconnected: user=%s connection=%s",
        log_safe(str(ctx.user.user_id)),
        log_safe(str(connection_id)),
    )
