"""Unit tests for ``mcp_client.auth_resolution.resolve_token``.

Covers all 5 resolution paths from the spec table. Uses real DB rows via
``db_session`` so the SQLAlchemy relationship graph (especially
``MCPConnection.service_oauth_token`` lazy-joined load) is actually
exercised. Mocks only the OAuth refresh HTTP call — we don't want unit
tests dialing out to vendor token endpoints.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.core.security import encrypt_secret
from src.models.orm.external_mcp import (
    MCPConnection,
    MCPServer,
    UserMCPCredential,
)
from src.models.orm.oauth import OAuthProvider, OAuthToken
from src.models.orm.organizations import Organization
from src.services.mcp_client.auth_resolution import (
    ResolutionPath,
    resolve_token,
)
from src.services.mcp_client.errors import MisconfigError, NeedsReauthError, ToolDispatchError


def _enc(value: str) -> bytes:
    """Encrypt to the LargeBinary shape OAuthToken expects."""
    return encrypt_secret(value).encode()


async def _make_org(db: AsyncSession) -> Organization:
    org = Organization(
        id=uuid4(),
        name=f"mcp-auth-org-{uuid4().hex[:8]}",
        is_active=True,
        created_by="test@example.com",
    )
    db.add(org)
    await db.flush()
    return org


async def _make_provider(db: AsyncSession, *, flow: str = "authorization_code") -> OAuthProvider:
    provider = OAuthProvider(
        id=uuid4(),
        provider_name=f"mcp-prov-{uuid4().hex[:8]}",
        oauth_flow_type=flow,
        client_id="client-id",
        encrypted_client_secret=encrypt_secret("client-secret").encode(),
        token_url="https://example.com/oauth/token",
    )
    db.add(provider)
    await db.flush()
    return provider


async def _make_server(db: AsyncSession) -> MCPServer:
    server = MCPServer(
        id=uuid4(),
        name=f"mcp-srv-{uuid4().hex[:8]}",
        server_url="https://vendor.example.com/mcp",
        is_active=True,
    )
    db.add(server)
    await db.flush()
    return server


async def _make_oauth_token(
    db: AsyncSession,
    provider: OAuthProvider,
    *,
    access_token: str = "vendor-access-token",
    refresh_token: str | None = "vendor-refresh-token",
    expires_at: datetime | None = None,
    user_id=None,
) -> OAuthToken:
    if expires_at is None:
        expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    token = OAuthToken(
        id=uuid4(),
        provider_id=provider.id,
        user_id=user_id,
        encrypted_access_token=_enc(access_token),
        encrypted_refresh_token=_enc(refresh_token) if refresh_token else None,
        expires_at=expires_at,
        scopes=["read"],
    )
    db.add(token)
    await db.flush()
    return token


async def _make_connection(
    db: AsyncSession,
    server: MCPServer,
    org: Organization,
    *,
    available_in_chat: bool = False,
    available_to_autonomous: bool = False,
    service_oauth_token: OAuthToken | None = None,
) -> MCPConnection:
    if service_oauth_token is not None:
        service_oauth_token.organization_id = org.id
        server.oauth_provider_id = service_oauth_token.provider_id

    connection = MCPConnection(
        id=uuid4(),
        server_id=server.id,
        organization_id=org.id,
        client_id="conn-client-id",
        encrypted_client_secret="encrypted-secret-blob",
        available_in_chat=available_in_chat,
        available_to_autonomous=available_to_autonomous,
        service_oauth_token_id=(
            service_oauth_token.id if service_oauth_token else None
        ),
    )
    db.add(connection)
    await db.flush()
    return connection


async def _reload_connection(db: AsyncSession, connection_id) -> MCPConnection:
    """Re-fetch the connection so eager-loaded relationships are populated."""
    from src.models.orm.external_mcp import MCPServer

    result = await db.execute(
        select(MCPConnection)
        .where(MCPConnection.id == connection_id)
        .options(
            selectinload(MCPConnection.service_oauth_token),
            selectinload(MCPConnection.server).selectinload(
                MCPServer.oauth_provider
            ),
        )
    )
    return result.scalar_one()


# ============================================================================
# Path 1: USER_TOKEN — caller present + per-user credential healthy
# ============================================================================


@pytest.mark.asyncio
async def test_path_1_user_token_when_credential_healthy(
    db_session: AsyncSession, seed_user
):
    """Caller has a per-user credential with a fresh token → USER_TOKEN."""
    org = await _make_org(db_session)
    provider = await _make_provider(db_session)
    server = await _make_server(db_session)
    server.allow_personal_connections = True
    server.oauth_provider_id = provider.id
    connection = await _make_connection(db_session, server, org)

    user_token = await _make_oauth_token(
        db_session, provider, access_token="user-vendor-token"
    )
    user_token.organization_id = org.id
    user_token.user_id = seed_user.id
    db_session.add(
        UserMCPCredential(
            id=uuid4(),
            user_id=seed_user.id,
            connection_id=connection.id,
            oauth_token_id=user_token.id,
            consent_granted_at=datetime.now(timezone.utc),
            granted_scopes=["read"],
        )
    )
    await db_session.flush()
    connection = await _reload_connection(db_session, connection.id)

    access_token, path, _ = await resolve_token(
        connection, seed_user.id, db_session
    )

    assert path == ResolutionPath.USER_TOKEN
    assert access_token == "user-vendor-token"


# ============================================================================
# Path 2: SERVICE_FALLBACK_CHAT — caller present, no creds, chat flag on
# ============================================================================


@pytest.mark.asyncio
async def test_path_2_service_fallback_chat_when_no_user_credential(
    db_session: AsyncSession, seed_user
):
    """No per-user credential + available_in_chat + healthy svc → SERVICE_FALLBACK_CHAT."""
    org = await _make_org(db_session)
    provider = await _make_provider(db_session)
    server = await _make_server(db_session)
    service_token = await _make_oauth_token(
        db_session, provider, access_token="service-vendor-token"
    )
    connection = await _make_connection(
        db_session,
        server,
        org,
        available_in_chat=True,
        service_oauth_token=service_token,
    )
    connection = await _reload_connection(db_session, connection.id)

    access_token, path, _ = await resolve_token(
        connection, seed_user.id, db_session
    )

    assert path == ResolutionPath.SERVICE_FALLBACK_CHAT
    assert access_token == "service-vendor-token"


# ============================================================================
# Path 3: NeedsReauthError — caller present, no creds, no fallback path
# ============================================================================


@pytest.mark.asyncio
async def test_path_3_needs_reauth_when_no_fallback(
    db_session: AsyncSession, seed_user
):
    """Caller present, no user creds, available_in_chat=False → NeedsReauthError."""
    org = await _make_org(db_session)
    provider = await _make_provider(db_session)
    server = await _make_server(db_session)
    server.allow_personal_connections = True
    server.oauth_provider_id = provider.id
    connection = await _make_connection(
        db_session,
        server,
        org,
        available_in_chat=False,
        available_to_autonomous=True,  # autonomous flag is irrelevant here
    )
    connection = await _reload_connection(db_session, connection.id)

    with pytest.raises(NeedsReauthError) as excinfo:
        await resolve_token(connection, seed_user.id, db_session)

    assert excinfo.value.connection_id == connection.id
    assert str(connection.id) in excinfo.value.reauth_url


@pytest.mark.asyncio
async def test_path_3_needs_reauth_when_chat_flag_on_but_no_service_token(
    db_session: AsyncSession, seed_user
):
    """Chat flag on but no service token configured → still NeedsReauthError."""
    org = await _make_org(db_session)
    provider = await _make_provider(db_session)
    server = await _make_server(db_session)
    server.allow_personal_connections = True
    server.oauth_provider_id = provider.id
    connection = await _make_connection(
        db_session,
        server,
        org,
        available_in_chat=True,
        service_oauth_token=None,
    )
    connection = await _reload_connection(db_session, connection.id)

    with pytest.raises(NeedsReauthError):
        await resolve_token(connection, seed_user.id, db_session)


# ============================================================================
# Path 4: SERVICE_FALLBACK_AUTONOMOUS — caller=None, autonomous flag on
# ============================================================================


@pytest.mark.asyncio
async def test_path_4_service_fallback_autonomous(db_session: AsyncSession):
    """No caller + available_to_autonomous + healthy svc → SERVICE_FALLBACK_AUTONOMOUS."""
    org = await _make_org(db_session)
    provider = await _make_provider(db_session, flow="client_credentials")
    server = await _make_server(db_session)
    service_token = await _make_oauth_token(
        db_session, provider, access_token="autonomous-vendor-token"
    )
    connection = await _make_connection(
        db_session,
        server,
        org,
        available_to_autonomous=True,
        service_oauth_token=service_token,
    )
    connection = await _reload_connection(db_session, connection.id)

    access_token, path, _ = await resolve_token(connection, None, db_session)

    assert path == ResolutionPath.SERVICE_FALLBACK_AUTONOMOUS
    assert access_token == "autonomous-vendor-token"


# ============================================================================
# Path 5: MisconfigError — caller=None, autonomous flag off
# ============================================================================


@pytest.mark.asyncio
async def test_path_5_misconfig_when_autonomous_flag_off(
    db_session: AsyncSession,
):
    """No caller + flag off → MisconfigError (planner missed a case)."""
    org = await _make_org(db_session)
    server = await _make_server(db_session)
    connection = await _make_connection(
        db_session,
        server,
        org,
        available_in_chat=True,  # chat flag set; autonomous flag is what matters here
        available_to_autonomous=False,
    )
    connection = await _reload_connection(db_session, connection.id)

    with pytest.raises(MisconfigError) as excinfo:
        await resolve_token(connection, None, db_session)
    assert excinfo.value.connection_id == connection.id


@pytest.mark.asyncio
async def test_path_5_misconfig_when_no_service_token_for_autonomous(
    db_session: AsyncSession,
):
    """Autonomous flag on but no service token → MisconfigError (no token to use)."""
    org = await _make_org(db_session)
    server = await _make_server(db_session)
    connection = await _make_connection(
        db_session,
        server,
        org,
        available_to_autonomous=True,
        service_oauth_token=None,
    )
    connection = await _reload_connection(db_session, connection.id)

    with pytest.raises(MisconfigError):
        await resolve_token(connection, None, db_session)


# ============================================================================
# Refresh failures preserve the selected identity.
@pytest.mark.parametrize("temporary", [False, True])
@pytest.mark.asyncio
async def test_expired_personal_token_never_switches_to_shared_identity(
    db_session: AsyncSession, seed_user, temporary
):
    """A failed personal refresh cannot switch identity to a service account."""
    org = await _make_org(db_session)
    provider = await _make_provider(db_session)
    server = await _make_server(db_session)
    server.allow_personal_connections = True
    server.oauth_provider_id = provider.id

    expired_user_token = await _make_oauth_token(
        db_session,
        provider,
        access_token="expired-user-token",
        expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    service_token = await _make_oauth_token(
        db_session, provider, access_token="svc-token"
    )
    connection = await _make_connection(
        db_session,
        server,
        org,
        available_in_chat=True,
        service_oauth_token=service_token,
    )
    expired_user_token.organization_id = org.id
    expired_user_token.user_id = seed_user.id
    db_session.add(
        UserMCPCredential(
            id=uuid4(),
            user_id=seed_user.id,
            connection_id=connection.id,
            oauth_token_id=expired_user_token.id,
            consent_granted_at=datetime.now(timezone.utc),
            granted_scopes=["read"],
        )
    )
    await db_session.flush()
    connection = await _reload_connection(db_session, connection.id)

    # Force a failed refresh while the service account is healthy.
    async def _failing_refresh(td):
        return {"success": False, "temporary_failure": temporary}

    with patch(
        "src.services.mcp_client.auth_resolution.refresh_oauth_token_http",
        side_effect=_failing_refresh,
    ):
        with pytest.raises(ToolDispatchError if temporary else NeedsReauthError):
            await resolve_token(connection, seed_user.id, db_session)



@pytest.mark.asyncio
async def test_expired_user_token_refresh_succeeds_returns_user_token(
    db_session: AsyncSession, seed_user
):
    """Expired user token + successful refresh → USER_TOKEN with the new value."""
    org = await _make_org(db_session)
    provider = await _make_provider(db_session)
    provider.client_id = "__mcp_per_connection__"
    server = await _make_server(db_session)
    server.allow_personal_connections = True
    server.oauth_provider_id = provider.id

    expired_user_token = await _make_oauth_token(
        db_session,
        provider,
        access_token="old-user-token",
        expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    connection = await _make_connection(db_session, server, org)
    connection.token_endpoint_auth_method = "client_secret_basic"
    expired_user_token.organization_id = org.id
    expired_user_token.user_id = seed_user.id
    db_session.add(
        UserMCPCredential(
            id=uuid4(),
            user_id=seed_user.id,
            connection_id=connection.id,
            oauth_token_id=expired_user_token.id,
            consent_granted_at=datetime.now(timezone.utc),
            granted_scopes=["read"],
        )
    )
    await db_session.flush()
    connection = await _reload_connection(db_session, connection.id)

    # Stub refresh to return a new token.
    new_expiry = datetime.now(timezone.utc) + timedelta(hours=1)

    async def _successful_refresh(td):
        assert td["client_id"] == connection.client_id
        assert td["token_endpoint_auth_method"] == "client_secret_basic"
        assert td["mcp_resource_url"] == server.server_url
        return {
            "success": True,
            "access_token": "rotated-user-token",
            "encrypted_access_token": encrypt_secret("rotated-user-token").encode(),
            "expires_at": new_expiry,
            "encrypted_refresh_token": encrypt_secret("new-refresh").encode(),
            "scopes": ["read"],
        }

    with patch(
        "src.services.mcp_client.auth_resolution.refresh_oauth_token_http",
        side_effect=_successful_refresh,
    ):
        access_token, path, _ = await resolve_token(
            connection, seed_user.id, db_session
        )

    assert path == ResolutionPath.USER_TOKEN
    assert access_token == "rotated-user-token"


@pytest.mark.asyncio
async def test_upgrade_preserves_shared_chat_per_org_and_protects_existing_users(db_session, seed_user):
    """One server can be shared in one org and already have personal users in another."""
    import runpy
    from pathlib import Path
    from sqlalchemy import text

    provider = await _make_provider(db_session)
    server = await _make_server(db_session)
    server.allow_personal_connections = True
    shared_org, mixed_org = await _make_org(db_session), await _make_org(db_session)
    shared = await _make_connection(
        db_session, server, shared_org, available_in_chat=True,
        service_oauth_token=await _make_oauth_token(db_session, provider),
    )
    mixed = await _make_connection(
        db_session, server, mixed_org, available_in_chat=True,
        service_oauth_token=await _make_oauth_token(db_session, provider),
    )
    personal = await _make_oauth_token(db_session, provider, user_id=seed_user.id)
    personal.organization_id = mixed_org.id
    db_session.add(UserMCPCredential(
        user_id=seed_user.id, connection_id=mixed.id, oauth_token_id=personal.id,
        consent_granted_at=datetime.now(timezone.utc), granted_scopes=["read"],
    ))
    await db_session.flush()
    migration = Path(__file__).resolve().parents[3] / "alembic/versions/20261228_mcp_chat_identity.py"
    await db_session.execute(text(runpy.run_path(str(migration))["PRESERVE_SHARED_CHAT"]))
    await db_session.refresh(shared)
    await db_session.refresh(mixed)
    shared = await _reload_connection(db_session, shared.id)
    mixed = await _reload_connection(db_session, mixed.id)
    assert not shared.use_personal_connections
    assert mixed.use_personal_connections
    assert (await resolve_token(shared, seed_user.id, db_session))[1] == ResolutionPath.SERVICE_FALLBACK_CHAT
    assert (await resolve_token(mixed, seed_user.id, db_session))[1] == ResolutionPath.USER_TOKEN
    with pytest.raises(NeedsReauthError):
        await resolve_token(mixed, uuid4(), db_session)


@pytest.mark.asyncio
async def test_revoking_one_personal_account_preserves_the_other(db_session, seed_user):
    from src.models.orm.users import User

    org = await _make_org(db_session)
    peer = User(
        id=uuid4(), organization_id=org.id, email=f"peer-{uuid4()}@example.com",
        name="Peer", is_active=True, is_verified=True, is_registered=True,
    )
    db_session.add(peer)
    provider = await _make_provider(db_session)
    server = await _make_server(db_session)
    server.allow_personal_connections = True
    connection = await _make_connection(
        db_session, server, org, available_in_chat=True,
        service_oauth_token=await _make_oauth_token(db_session, provider),
    )
    grants = []
    for person, value in ((seed_user, "first"), (peer, "second")):
        token = await _make_oauth_token(db_session, provider, user_id=person.id, access_token=value)
        token.organization_id = org.id
        grants.append(token)
        db_session.add(UserMCPCredential(
            user_id=person.id, connection_id=connection.id, oauth_token_id=token.id,
            consent_granted_at=datetime.now(timezone.utc), granted_scopes=["read"],
        ))
    await db_session.flush()
    connection = await _reload_connection(db_session, connection.id)
    assert (await resolve_token(connection, seed_user.id, db_session))[0] == "first"
    assert (await resolve_token(connection, peer.id, db_session))[0] == "second"
    grants[0].status = "revoked"
    await db_session.flush()
    with pytest.raises(NeedsReauthError):
        await resolve_token(connection, seed_user.id, db_session)
    assert (await resolve_token(connection, peer.id, db_session))[0] == "second"
