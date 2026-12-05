"""Projected assertions authenticate outbound OAuth without exposing their contents."""

import asyncio
import base64
import json
import logging
import time
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import aiohttp
import pytest

from src.config import OutboundOAuthAssertion
from src.services.oauth_assertion import AssertionExchangeError, exchange_assertion
from src.services.oauth_provider import refresh_oauth_token_http


def _jwt(label, *, expires_at=None):
    claims = json.dumps({
        "exp": expires_at if expires_at is not None else int(time.time()) + 300,
        "jti": label,
    })
    encoded = base64.urlsafe_b64encode(claims.encode()).decode().rstrip("=")
    return f"test.{encoded}.signature"


@pytest.fixture
def binding(tmp_path):
    return OutboundOAuthAssertion(
        organization_id=uuid4(),
        client_id="existing-oauth-client",
        token_url="https://oauth.example.test/tenant/token",
        token_file=tmp_path / "assertion.jwt",
        scopes=("test.scope",),
    )


@pytest.fixture
def session(monkeypatch):
    session = MagicMock()
    manager = MagicMock()
    manager.__aenter__.return_value = session
    monkeypatch.setattr("src.services.oauth_assertion.aiohttp.ClientSession", lambda **_: manager)
    return session


def _response(status, body=None):
    response = MagicMock(status=status)
    response.content.readexactly = AsyncMock(
        side_effect=asyncio.IncompleteReadError(
            json.dumps(body or {}).encode(), 65_537,
        )
    )
    manager = MagicMock()
    manager.__aenter__.return_value = response
    return manager, response


def _context(binding, **overrides):
    return {
        "token_id": uuid4(),
        "provider_id": uuid4(),
        "provider_name": "TestProvider",
        "organization_id": binding.organization_id,
        "oauth_flow_type": "client_credentials",
        "client_id": binding.client_id,
        "encrypted_client_secret": b"previous-ciphertext",
        "token_url": binding.token_url,
        "token_url_defaults": {},
        "scopes": list(binding.scopes),
        "audience": binding.audience,
        "encrypted_refresh_token": None,
        **overrides,
    }


async def test_shared_refresh_sends_only_the_assertion(binding, session, monkeypatch):
    assertion = _jwt("first")
    binding.token_file.write_text(assertion)
    session.post.return_value, _ = _response(200, {
        "access_token": "issued-token", "token_type": "Bearer", "expires_in": 3600,
    })
    monkeypatch.setattr("src.services.oauth_provider.assertion_binding", lambda _: binding)
    decrypt = MagicMock(side_effect=AssertionError("No client secret should be decrypted"))
    monkeypatch.setattr("src.services.oauth_provider.decrypt_secret", decrypt)
    monkeypatch.setattr("src.services.oauth_provider.encrypt_secret", lambda _: "ciphertext")

    result = await refresh_oauth_token_http(_context(binding))

    assert result["success"] and result["encrypted_access_token"] == b"ciphertext"
    assert "refresh_token" not in result
    session.post.assert_called_once_with(
        binding.token_url,
        allow_redirects=False,
        data={
            "grant_type": "client_credentials",
            "client_id": binding.client_id,
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
            "client_assertion": assertion,
            "scope": "test.scope",
        },
    )
    decrypt.assert_not_called()


@pytest.mark.parametrize("changes", [
    {"organization_id": None},
    {"client_id": "other-client"},
    {"token_url": "https://other.example.test/token"},
    {"scopes": ["broader.scope"]},
    {"audience": "other-resource"},
])
async def test_shared_refresh_enforces_exact_binding(binding, session, monkeypatch, changes):
    monkeypatch.setattr("src.services.oauth_provider.assertion_binding", lambda _: binding)
    result = await refresh_oauth_token_http(_context(binding, **changes))

    assert not result["success"]
    assert result["error"] == "OAuth request does not match the deployed assertion binding"
    session.post.assert_not_called()


@pytest.mark.parametrize("contents,error", [
    (None, "file is unavailable"),
    ("invalid-jwt", "invalid JWT"),
    (_jwt("expired", expires_at=1), "has expired"),
])
async def test_unusable_assertions_fail_before_http(binding, session, contents, error):
    if contents is not None:
        binding.token_file.write_text(contents)

    with pytest.raises(AssertionExchangeError, match=error):
        await exchange_assertion(binding, timeout=aiohttp.ClientTimeout(), max_attempts=3)

    session.post.assert_not_called()


@pytest.mark.parametrize("status,expected", [(307, "returned a redirect"), (400, "rejected the request")])
async def test_failure_does_not_read_or_log_provider_body(binding, session, caplog, status, expected):
    assertion = _jwt("sensitive")
    binding.token_file.write_text(assertion)
    session.post.return_value, response = _response(status, {"error_description": assertion})
    with caplog.at_level(logging.DEBUG), pytest.raises(AssertionExchangeError, match=expected) as error:
        await exchange_assertion(binding, timeout=aiohttp.ClientTimeout(), max_attempts=3)

    assert assertion not in str(error.value)
    assert assertion not in caplog.text
    response.content.readexactly.assert_not_called()
    assert session.post.call_count == 1


@pytest.mark.parametrize("rotate", [False, True])
async def test_retry_reads_a_distinct_assertion(binding, session, monkeypatch, rotate):
    first = _jwt("first")
    second = _jwt("second")
    binding.token_file.write_text(first)
    retry, _ = _response(503)
    success, _ = _response(200, {
        "access_token": "issued-token", "token_type": "Bearer", "expires_in": 3600,
    })
    session.post.side_effect = [retry, success]

    async def backoff(_seconds):
        if rotate:
            binding.token_file.write_text(second)

    monkeypatch.setattr("src.services.oauth_assertion.sleep", backoff)
    if rotate:
        result = await exchange_assertion(binding, timeout=aiohttp.ClientTimeout(), max_attempts=3)
        assert result["access_token"] == "issued-token"
        assert [call.kwargs["data"]["client_assertion"] for call in session.post.call_args_list] == [
            first, second,
        ]
    else:
        with pytest.raises(AssertionExchangeError, match="fresh OAuth assertion is unavailable"):
            await exchange_assertion(binding, timeout=aiohttp.ClientTimeout(), max_attempts=3)
        assert session.post.call_count == 1


def test_settings_loads_bindings_by_provider_uuid(binding, monkeypatch):
    from src.config import Settings

    provider_id = uuid4()
    monkeypatch.setenv("BIFROST_OUTBOUND_OAUTH_ASSERTIONS", json.dumps({
        str(provider_id): binding.model_dump(mode="json"),
    }))
    settings = Settings()

    assert settings.outbound_oauth_assertions == {provider_id: binding}
    assert "outbound_oauth_assertions" not in settings.model_dump()


@pytest.mark.parametrize("token_scope", ["organization", "global", "different-provider"])
async def test_sdk_read_enforces_assertion_token_scope(binding, monkeypatch, token_scope):
    from types import SimpleNamespace

    from shared.sdk_integrations import IntegrationServiceError, build_oauth_data
    from src.services.oauth_provider import resolve_url_template

    provider = SimpleNamespace(
        id=uuid4(),
        provider_name="Test connection",
        oauth_flow_type="client_credentials",
        client_id=binding.client_id,
        encrypted_client_secret=b"previous-ciphertext",
        token_url="https://oauth.example.test/{entity_id}/token",
        token_url_defaults={},
        authorization_url=None,
        scopes=list(binding.scopes),
        audience=None,
    )
    if token_scope == "global":
        binding = binding.model_copy(update={"organization_id": None})
    token = SimpleNamespace(
        provider_id=uuid4() if token_scope == "different-provider" else provider.id,
        user_id=None,
        organization_id=binding.organization_id,
        encrypted_access_token=b"stored-ciphertext",
        encrypted_refresh_token=None,
        expires_at=None,
    )
    monkeypatch.setattr("src.services.oauth_assertion.assertion_binding", lambda _: binding)
    decrypt = MagicMock(return_value="stored-token")

    result = await build_oauth_data(
        provider, token, "tenant", resolve_url_template, decrypt, can_read_secrets=True,
        organization_id=binding.organization_id or uuid4(),
    )

    assert result["client_secret"] is None
    if token_scope == "organization":
        assert result["access_token"] == "stored-token"
        decrypt.assert_called_once_with("stored-ciphertext")
    else:
        assert result["access_token"] is None
        decrypt.assert_not_called()
    decrypt.reset_mock()

    with pytest.raises(IntegrationServiceError, match="do not support scope overrides"):
        await build_oauth_data(
            provider, token, "tenant", resolve_url_template, decrypt,
            oauth_scope="unapproved.scope", can_read_secrets=True,
        )
    decrypt.assert_not_called()


async def test_mcp_activation_rejects_legacy_exchange_for_bound_provider(binding, monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException

    from src.routers.mcp_connections import _activate_client_credentials

    provider_id = uuid4()
    monkeypatch.setattr(
        "src.routers.mcp_connections.assertion_binding",
        lambda requested_id: binding if requested_id == provider_id else None,
    )
    with pytest.raises(HTTPException) as error:
        await _activate_client_credentials(
            MagicMock(), MagicMock(), SimpleNamespace(id=provider_id),
        )

    assert error.value.status_code == 400
    assert error.value.detail == (
        "Use scoped OAuth refresh for assertion-bound MCP service credentials"
    )
