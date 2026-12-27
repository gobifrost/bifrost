"""Qualification of the shared issuer discovery and personal grant lifecycle."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from shared.connection_fields import destination_fingerprint
from src.services.oauth_client_metadata import client_document, integration_client_id, personal_callback_uri
from src.services.oauth_discovery import discover_public_client
from src.services.oauth_provider import build_token_refresh_context, refresh_oauth_token_http

ISSUER = "https://login.example.test/tenant"
RESOURCE = "https://profile.example.test"
DOCUMENT = {
    "issuer": ISSUER,
    "authorization_endpoint": ISSUER + "/authorize",
    "token_endpoint": ISSUER + "/token",
    "client_id_metadata_document_supported": True,
    "code_challenge_methods_supported": ["S256"],
    "token_endpoint_auth_methods_supported": ["client_secret_post", "private_key_jwt"],
}


@pytest.mark.asyncio
async def test_public_client_requires_matching_issuer_and_public_endpoints():
    with (
        patch("src.services.oauth_discovery.fetch_well_known", new=AsyncMock(return_value=DOCUMENT)) as fetch,
        patch("src.services.oauth_discovery.validate_public_https_url") as validate,
    ):
        assert await discover_public_client(ISSUER) == (ISSUER + "/authorize", ISSUER + "/token")
    assert fetch.await_args.args[1] == ISSUER + "/.well-known/openid-configuration"
    assert [call.args[0] for call in validate.call_args_list] == [ISSUER + "/authorize", ISSUER + "/token"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    {"issuer": ISSUER + "/other"},
    {"client_id_metadata_document_supported": False},
    {"code_challenge_methods_supported": ["plain"]},
    {"authorization_endpoint": "http://localhost/authorize"},
    {"authorization_endpoint": "https://user@example.test/authorize"},
])
async def test_incompatible_issuers_do_not_offer_a_public_identity(change):
    with (
        patch("src.services.oauth_discovery.fetch_well_known", new=AsyncMock(return_value={**DOCUMENT, **change})),
        pytest.raises(ValueError),
    ):
        await discover_public_client(ISSUER)


def test_each_integration_client_exposes_only_its_own_callback():
    one, two = uuid4(), uuid4()
    metadata = client_document(integration_client_id(one), personal_callback_uri(one))
    assert metadata["client_id"] != integration_client_id(two)
    assert metadata["redirect_uris"] == [personal_callback_uri(one)]
    assert metadata["token_endpoint_auth_method"] == "none"


@pytest.mark.asyncio
async def test_refresh_keeps_personal_resource_and_rejects_changed_destination():
    instance_id, provider_id, org = uuid4(), uuid4(), uuid4()
    provider = SimpleNamespace(
        id=provider_id, integration_id=instance_id, provider_name="Profile", client_id=integration_client_id(instance_id),
        oauth_flow_type="authorization_code", encrypted_client_secret=b"", provider_metadata={},
        authorization_url="https://login.example.test/{entity_id}/authorize",
        token_url="https://login.example.test/{entity_id}/token", token_url_defaults={},
        scopes=["profile.read"], audience=RESOURCE,
    )
    instance = SimpleNamespace(id=instance_id, name="Profile", oauth_provider=provider,
                               connection_fields=[], allow_personal_connections=True)
    mapping = SimpleNamespace(entity_id="tenant", connection_field_overrides={})
    token = SimpleNamespace(
        id=uuid4(), organization_id=org, user_id=uuid4(), provider_id=provider_id, updated_at=None,
        encrypted_refresh_token=b"fixture", personal_field_values={},
        personal_destination=destination_fingerprint(
            ISSUER + "/authorize", ISSUER + "/token", provider.client_id, RESOURCE, "profile.read",
        ),
    )
    with patch("src.repositories.integrations.IntegrationsRepository") as repo:
        repo.return_value.get_integration_by_id = AsyncMock(return_value=instance)
        repo.return_value.get_definition_by_id = AsyncMock(return_value=instance)
        repo.return_value.get_mapping_by_org = AsyncMock(return_value=mapping)
        context = await build_token_refresh_context(AsyncMock(), provider, token, org)
        assert context["context_error"] is None
        assert context["resource"] == RESOURCE and context["audience"] is None
        assert context["token_url"] == ISSUER + "/token"
        mapping.entity_id = "other"
        changed = await build_token_refresh_context(AsyncMock(), provider, token, org)
        assert changed["context_error"]
        with patch("src.services.oauth_provider.OAuthProviderClient.refresh_access_token") as send:
            assert not (await refresh_oauth_token_http(changed))["success"]
            send.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_revalidates_an_unscoped_personal_grant():
    """A private template can refresh without an org mapping or service token."""
    instance_id, provider_id = uuid4(), uuid4()
    provider = SimpleNamespace(
        id=provider_id, integration_id=instance_id, provider_name="Profile",
        client_id=integration_client_id(instance_id), oauth_flow_type="authorization_code",
        encrypted_client_secret=b"", provider_metadata={},
        authorization_url="https://login.example.test/authorize",
        token_url="https://login.example.test/token", token_url_defaults={},
        scopes=["profile.read"], audience=RESOURCE,
    )
    instance = SimpleNamespace(
        id=instance_id, name="Profile", oauth_provider=provider,
        connection_fields=[], allow_personal_connections=True,
        default_entity_id=None, entity_id=None,
    )
    token = SimpleNamespace(
        id=uuid4(), organization_id=None, user_id=uuid4(), provider_id=provider_id,
        updated_at=None, encrypted_refresh_token=b"fixture", personal_field_values={},
        personal_destination=destination_fingerprint(
            provider.authorization_url, provider.token_url, provider.client_id,
            RESOURCE, "profile.read",
        ),
    )

    with patch("src.repositories.integrations.IntegrationsRepository") as repo:
        repo.return_value.get_integration_by_id = AsyncMock(return_value=instance)
        repo.return_value.get_definition_by_id = AsyncMock(return_value=instance)

        context = await build_token_refresh_context(AsyncMock(), provider, token, None)

    assert context["context_error"] is None
    assert context["organization_id"] is None
    assert context["token_url"] == provider.token_url

@pytest.mark.parametrize("change", [
    {"code_challenge_methods_supported": ["plain"]},
    {"grant_types_supported": ["client_credentials"]},
    {"client_id_metadata_document_supported": False},
])
def test_mcp_uses_the_issuer_capabilities_and_the_configured_origin(change):
    from src.services.mcp_client.destination import public_client_id

    client_id = "https://platform.example/api/mcp/oauth/client-metadata.json"
    with patch("src.services.mcp_client.destination.client_metadata_url", return_value=client_id):
        assert public_client_id({"authorization_server_metadata": DOCUMENT}) == client_id
        assert public_client_id({**DOCUMENT, "authorization_server_metadata": {**DOCUMENT, **change}}) is None
    with patch("src.services.mcp_client.destination.client_metadata_url", return_value="http://localhost"):
        assert public_client_id(DOCUMENT) is None
