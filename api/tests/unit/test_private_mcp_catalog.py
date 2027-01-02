"""Private templates have one tool catalog and a distinct grant per person."""
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from bifrost.manifest import ManifestMCPConnection
from src.core.constants import PROVIDER_ORG_ID
from src.core.security import encrypt_secret
from src.models.orm.external_mcp import MCPConnection, MCPServer, UserMCPCredential
from src.models.orm.oauth import OAuthProvider, OAuthToken
from src.models.orm.organizations import Organization
from src.models.orm.users import User
from src.repositories.external_mcp import delete_personal_tokens
from src.routers.mcp_oauth_callback import mcp_oauth_callback
from src.routers.mcp_servers import _configure_private_catalog
from src.services.mcp_client.auth_resolution import ResolutionPath, resolve_token
from src.services.mcp_client.destination import destination, is_private_catalog
from src.services.mcp_client.dispatch import _mark_rejected
from src.services.mcp_client.errors import MisconfigError, NeedsReauthError
from src.services.mcp_client.oauth_state import browser_proof, encode_state, generate_pkce_verifier
from src.services.mcp_client.personal import personal_client_for_user
from src.services.oauth_provider import build_token_refresh_context
from src.services.solutions.connection_requirements import inspect_connection_requirements

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def catalog(db_session):
    from types import SimpleNamespace

    provider = OAuthProvider(
        provider_name=f"private-{uuid4()}", oauth_flow_type="authorization_code",
        client_id="__mcp_per_connection__", encrypted_client_secret=b"",
        authorization_url="https://example.com/authorize", token_url="https://example.com/token",
        scopes=["read"],
    )
    server = MCPServer(
        name=f"private-{uuid4()}", server_url="https://example.com/mcp",
        allow_personal_connections=True, oauth_provider=provider,
        discovery_metadata={"client_id_metadata_document_supported": True},
    )
    db_session.add(server)
    await db_session.flush()
    with patch("src.services.mcp_client.destination.client_metadata_url", return_value="https://bifrost.example/client"):
        for _ in range(2):
            await _configure_private_catalog(SimpleNamespace(db=db_session), server)
    return (await db_session.execute(
        select(MCPConnection).where(MCPConnection.server_id == server.id)
    )).scalar_one()


async def test_direct_catalog_and_solution_need_no_organization(db_session, catalog):
    assert is_private_catalog(catalog)
    assert catalog.client_id == "https://bifrost.example/client"
    exported = ManifestMCPConnection.from_row(catalog)
    assert exported.organization_id is None
    assert exported.token_endpoint_auth_method == "none"
    assert "secret" not in exported.model_dump_json()
    for org in (None, uuid4()):
        [requirement] = await inspect_connection_requirements(db_session, [{
            "integration_name": catalog.server.name, "kind": "mcp_server", "personal_required": True,
        }], org)
        assert not requirement.needs_admin_setup


async def test_personal_grant_is_bound_to_caller_template_and_current_destination(db_session, catalog, seed_user):
    provider = catalog.server.oauth_provider
    target = await destination(db_session, catalog, provider)
    token = OAuthToken(
        user_id=seed_user.id, provider_id=provider.id, organization_id=None, status="connected",
        encrypted_access_token=encrypt_secret("private-test").encode(), mcp_destination=target.fingerprint,
    )
    db_session.add(token)
    await db_session.flush()
    db_session.add(UserMCPCredential(
        user_id=seed_user.id, connection_id=catalog.id, oauth_token_id=token.id,
    ))
    await db_session.flush()

    assert (await resolve_token(catalog, seed_user.id, db_session))[1] == ResolutionPath.USER_TOKEN
    context = await build_token_refresh_context(db=db_session, provider=provider, token=token, org_id=None)
    assert not context["context_error"]
    assert context["client_id"] == catalog.client_id
    assert context["organization_id"] is None
    with pytest.raises(NeedsReauthError):
        await resolve_token(catalog, uuid4(), db_session)
    with pytest.raises(MisconfigError):
        await resolve_token(catalog, None, db_session)
    catalog.server.server_url = "https://other.example/mcp"
    with pytest.raises(NeedsReauthError):
        await resolve_token(catalog, seed_user.id, db_session)
    assert (await build_token_refresh_context(
        db=db_session, provider=provider, token=token, org_id=None
    ))["context_error"]


async def test_deleting_user_does_not_convert_private_grant_into_service_token(db_session, catalog):
    user = User(id=uuid4(), email=f"{uuid4()}@example.com", name="Private user", organization_id=PROVIDER_ORG_ID)
    db_session.add(user)
    await db_session.flush()
    token = OAuthToken(
        user_id=user.id, provider_id=catalog.server.oauth_provider_id,
        encrypted_access_token=b"fixture", mcp_destination="a" * 64,
    )
    db_session.add(token)
    await db_session.flush()
    await db_session.execute(delete(User).where(User.id == user.id))
    assert await db_session.scalar(select(OAuthToken.id).where(OAuthToken.id == token.id)) is None


@pytest.mark.parametrize("entire_server", [True, False])
async def test_deleting_client_removes_only_its_private_tokens(db_session, catalog, seed_user, entire_server):
    def grant():
        return OAuthToken(
            user_id=seed_user.id, provider_id=catalog.server.oauth_provider_id,
            encrypted_access_token=b"fixture", mcp_destination="a" * 64,
        )

    token, unrelated = grant(), grant()
    db_session.add_all([token, unrelated])
    await db_session.flush()
    db_session.add(UserMCPCredential(
        user_id=seed_user.id, connection_id=catalog.id, oauth_token_id=token.id,
    ))
    await db_session.flush()
    await delete_personal_tokens(
        db_session, server_id=catalog.server_id, connection_id=None if entire_server else catalog.id,
    )
    assert await db_session.scalar(select(OAuthToken.id).where(OAuthToken.id == token.id)) is None
    assert await db_session.scalar(select(OAuthToken.id).where(OAuthToken.id == unrelated.id)) == unrelated.id


@pytest.fixture
async def scoped_client(db_session, catalog):
    org = Organization(id=uuid4(), name=f"tenant-{uuid4()}", created_by="test@example.com")
    connection = MCPConnection(
        server=catalog.server, organization=org, client_id="organization-service-client",
        encrypted_client_secret="", token_endpoint_auth_method="client_secret_post",
    )
    db_session.add(connection)
    await db_session.flush()
    return connection


async def test_scoped_tool_uses_template_grant_and_rejects_it_only_for_its_owner(
    db_session, catalog, scoped_client, seed_user,
):
    provider = catalog.server.oauth_provider
    token = OAuthToken(
        user_id=seed_user.id, provider_id=provider.id, status="connected",
        encrypted_access_token=encrypt_secret("personal").encode(),
        mcp_destination=(await destination(db_session, catalog, provider)).fingerprint,
    )
    db_session.add(token)
    await db_session.flush()
    db_session.add(UserMCPCredential(
        user_id=seed_user.id, connection_id=catalog.id, oauth_token_id=token.id,
    ))
    await db_session.flush()
    with pytest.raises(NeedsReauthError) as error:
        await resolve_token(scoped_client, uuid4(), db_session)
    assert error.value.connection_id == catalog.id
    assert await resolve_token(scoped_client, seed_user.id, db_session) == (
        "personal", ResolutionPath.USER_TOKEN, catalog.server.server_url,
    )
    scoped_client.server_url_override = "https://tenant.example.com/mcp"
    with pytest.raises(NeedsReauthError) as error:
        await resolve_token(scoped_client, seed_user.id, db_session)
    assert error.value.connection_id == scoped_client.id
    scoped_client.server_url_override = None
    assert await _mark_rejected(db_session, scoped_client, seed_user.id, "personal") == catalog.id
    assert token.status == "failed"


async def test_scoped_grant_remains_bound_to_original_client(db_session, catalog, scoped_client, seed_user):
    token = OAuthToken(
        user_id=seed_user.id, provider_id=catalog.server.oauth_provider_id,
        organization_id=scoped_client.organization_id, encrypted_access_token=b"fixture",
    )
    db_session.add(token)
    await db_session.flush()
    db_session.add(UserMCPCredential(
        user_id=seed_user.id, connection_id=scoped_client.id, oauth_token_id=token.id,
    ))
    await db_session.flush()
    assert await personal_client_for_user(db_session, scoped_client, seed_user.id) is scoped_client
    assert await personal_client_for_user(db_session, scoped_client, uuid4()) is catalog


async def test_solution_uses_template_client_unless_org_supplies_tenant(db_session, catalog, scoped_client):
    async def admin_needed():
        [requirement] = await inspect_connection_requirements(db_session, [{
            "integration_name": catalog.server.name, "kind": "mcp_server", "personal_required": True,
        }], scoped_client.organization_id)
        return requirement.needs_admin_setup

    assert not await admin_needed()
    catalog.server.connection_fields = [{"key": "tenant", "label": "Tenant"}]
    catalog.server.server_url = "https://example.com/{tenant}/mcp"
    scoped_client.connection_field_overrides = {"tenant": "org-one"}
    await db_session.flush()
    assert await personal_client_for_user(db_session, scoped_client, uuid4()) is scoped_client
    assert await admin_needed()
    scoped_client.token_endpoint_auth_method = "none"
    assert not await admin_needed()


async def test_pending_scoped_sign_in_stops_before_exchange_if_override_removed(db_session, scoped_client):
    scoped_client.server_url_override = "https://tenant.example.com/mcp"
    verifier = generate_pkce_verifier()
    user_id = uuid4()
    assert await personal_client_for_user(db_session, scoped_client, user_id) is scoped_client
    state, nonce = encode_state(
        connection_id=scoped_client.id, flow_type="user", user_id=user_id, pkce_verifier=verifier,
    )
    scoped_client.server_url_override = None
    with (
        patch("src.routers.mcp_oauth_callback.consume_nonce", return_value=True),
        patch("src.routers.mcp_oauth_callback._exchange_code_for_token") as exchange,
    ):
        response = await mcp_oauth_callback(
            request=MagicMock(cookies={f"mcp_connect_{nonce}": browser_proof(verifier, nonce)}),
            db=db_session, state=state, code="unused",
        )
    assert response.status_code == 400
    assert b"Connection settings changed" in response.body
    exchange.assert_not_awaited()
