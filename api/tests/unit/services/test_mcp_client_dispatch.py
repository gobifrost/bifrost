"""A provider rejection may only invalidate the exact personal grant used."""
from uuid import uuid4

import pytest

from src.core.security import encrypt_secret
from src.models.orm.external_mcp import MCPConnection, MCPServer, UserMCPCredential
from src.models.orm.oauth import OAuthProvider, OAuthToken
from src.services.mcp_client.dispatch import _mark_rejected


@pytest.mark.asyncio
async def test_private_rejection_excludes_other_users_and_replaced_tokens(db_session, seed_user):
    provider = OAuthProvider(
        provider_name=f"dispatch-{uuid4()}", client_id="private", encrypted_client_secret=b"",
    )
    server = MCPServer(
        name=f"dispatch-{uuid4()}", server_url="https://example.com/mcp",
        allow_personal_connections=True, oauth_provider=provider,
    )
    catalog = MCPConnection(
        server=server, organization_id=None, client_id="private", encrypted_client_secret="",
        token_endpoint_auth_method="none",
    )
    token = OAuthToken(
        provider=provider, user_id=seed_user.id, status="connected",
        encrypted_access_token=encrypt_secret("current").encode(), mcp_destination="a" * 64,
    )
    db_session.add_all([catalog, token])
    await db_session.flush()
    db_session.add(UserMCPCredential(user_id=seed_user.id, connection_id=catalog.id, oauth_token_id=token.id))
    await db_session.flush()

    await _mark_rejected(db_session, catalog, uuid4(), "current")
    await _mark_rejected(db_session, catalog, seed_user.id, "previous")
    assert token.status == "connected"
    await _mark_rejected(db_session, catalog, seed_user.id, "current")
    await db_session.refresh(token)
    assert token.status == "failed"
