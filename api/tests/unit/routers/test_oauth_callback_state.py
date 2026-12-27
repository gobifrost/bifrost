"""OAuth callbacks reject invalid state before provider exchange or persistence."""
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from src.core.principal import UserPrincipal
from src.models.contracts.oauth import OAuthCallbackRequest
from src.routers.oauth_connections import oauth_callback
from src.services.oauth_state import encode_state


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["missing", "opaque", "wrong_caller", "wrong_redirect"])
async def test_invalid_state_stops_before_io(kind):
    user = UserPrincipal(user_id=uuid4(), email="user@example.test", organization_id=None)
    other = UserPrincipal(user_id=uuid4(), email="other@example.test", organization_id=None)
    state, _ = encode_state(provider_id=uuid4(), user=other if kind == "wrong_caller" else user,
                            redirect_uri="https://example.test/callback")
    if kind == "missing":
        state = None
    elif kind == "opaque":
        state = "legacy-opaque-state"
    redirect = "https://example.test/other" if kind == "wrong_redirect" else "https://example.test/callback"
    ctx = MagicMock()
    ctx.db.get = AsyncMock()
    request = OAuthCallbackRequest(code="fixture-code", state=state, redirect_uri=redirect)
    with patch("src.routers.oauth_connections.load_caller", new_callable=AsyncMock) as load:
        with pytest.raises(HTTPException) as exc:
            await oauth_callback("fixture", request, ctx, user)
    assert exc.value.status_code == 400
    load.assert_not_awaited()
    ctx.db.get.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mapping", [False, True])
async def test_valid_state_is_consumed_before_exchange_and_replay_rejected(mapping):
    user = UserPrincipal(user_id=uuid4(), email="user@example.test", organization_id=None)
    provider_id, integration_id, org_id = uuid4(), uuid4(), uuid4()
    mapping_id = uuid4() if mapping else None
    redirect = "https://example.test/callback"
    state, _ = encode_state(provider_id=provider_id, mapping_id=mapping_id, user=user, redirect_uri=redirect)
    request = OAuthCallbackRequest(code="fixture-code", state=state, redirect_uri=redirect)
    provider = MagicMock(id=provider_id, integration_id=integration_id, organization_id=None,
                         oauth_flow_type="authorization_code", provider_metadata={}, token_url="https://example.test/token",
                         encrypted_client_secret=None, scopes=[], entity_id_source=None, audience=None)
    row = MagicMock(organization_id=org_id, integration_id=integration_id)
    ctx = MagicMock()
    ctx.db.get = AsyncMock(return_value=row)
    ctx.db.refresh = AsyncMock()
    repo = MagicMock()
    repo.get_by_connection_name = AsyncMock(return_value=provider)
    repo.store_token = AsyncMock()
    repo.get_token = AsyncMock(return_value=MagicMock())
    reach = MagicMock()
    reach.covers.return_value = True
    exchange = AsyncMock(return_value=(True, {"access_token": "fixture-token"}))
    with (
        patch("src.routers.oauth_connections.load_caller", new_callable=AsyncMock),
        patch("src.routers.oauth_connections.user_reach", return_value=reach),
        patch("src.routers.oauth_connections.require_permission"),
        patch("src.routers.oauth_connections.resolve_effective_scope", return_value=None),
        patch("src.routers.oauth_connections.OAuthProviderRepository", return_value=repo),
        patch("src.routers.oauth_connections.consume_nonce", new=AsyncMock(side_effect=[True, False])) as consume,
        patch("src.routers.oauth_connections.get_url_resolution_defaults", new=AsyncMock(return_value={})),
        patch("src.services.oauth_provider.OAuthProviderClient.exchange_code_for_token", new=exchange),
        patch("src.routers.oauth_connections._apply_callback_to_mapping", new=AsyncMock(return_value=None)) as apply_mapping,
        patch("src.services.events.builtins.emit_integration_connected", new=AsyncMock()),
        patch("src.routers.oauth_connections.CACHE_INVALIDATION_AVAILABLE", False),
    ):
        response = await oauth_callback("fixture", request, ctx, user)
        assert response.success
        assert consume.await_count == 1
        assert exchange.await_count == 1
        assert repo.store_token.await_count == 1
        assert apply_mapping.await_count == int(mapping)
        with pytest.raises(HTTPException) as exc:
            await oauth_callback("fixture", request, ctx, user)
        assert exc.value.status_code == 400
        assert exchange.await_count == 1
        assert repo.store_token.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["workload_credential_id", "engine_execution_id", "service_id", "service_attempt_id", "impersonation_session_id"])
async def test_workload_and_session_binding_rejects_changed_authority(field):
    from dataclasses import replace

    user = UserPrincipal(user_id=uuid4(), email="user@example.test", organization_id=None)
    value = uuid4() if field in {"workload_credential_id", "impersonation_session_id"} else "fixture-authority"
    originating_user = replace(user, **{field: value})
    redirect = "https://example.test/callback"
    state, _ = encode_state(provider_id=uuid4(), user=originating_user, redirect_uri=redirect)
    ctx = MagicMock()
    ctx.db.get = AsyncMock()
    with patch("src.routers.oauth_connections.load_caller", new_callable=AsyncMock) as load:
        with pytest.raises(HTTPException) as exc:
            await oauth_callback("fixture", OAuthCallbackRequest(code="fixture", state=state, redirect_uri=redirect), ctx, user)
    assert exc.value.status_code == 400
    load.assert_not_awaited()
    ctx.db.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_provider_mismatch_rejected_before_nonce_and_exchange():
    user = UserPrincipal(user_id=uuid4(), email="user@example.test", organization_id=None)
    redirect = "https://example.test/callback"
    state, _ = encode_state(provider_id=uuid4(), user=user, redirect_uri=redirect)
    provider = MagicMock(id=uuid4(), organization_id=None)
    repo = MagicMock()
    repo.get_by_connection_name = AsyncMock(return_value=provider)
    reach = MagicMock()
    reach.covers.return_value = True
    ctx = MagicMock()
    with (
        patch("src.routers.oauth_connections.load_caller", new_callable=AsyncMock),
        patch("src.routers.oauth_connections.user_reach", return_value=reach),
        patch("src.routers.oauth_connections.require_permission"),
        patch("src.routers.oauth_connections.resolve_effective_scope", return_value=None),
        patch("src.routers.oauth_connections.OAuthProviderRepository", return_value=repo),
        patch("src.routers.oauth_connections.consume_nonce", new_callable=AsyncMock) as consume,
        patch("src.services.oauth_provider.OAuthProviderClient.exchange_code_for_token", new_callable=AsyncMock) as exchange,
    ):
        with pytest.raises(HTTPException) as exc:
            await oauth_callback("fixture", OAuthCallbackRequest(code="fixture", state=state, redirect_uri=redirect), ctx, user)
    assert exc.value.status_code == 400
    consume.assert_not_awaited()
    exchange.assert_not_awaited()
    repo.store_token.assert_not_called()
