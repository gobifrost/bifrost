"""Cloudflare OAuth binds consent and credential refresh to the installation."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from pydantic import SecretStr

from src.config import Settings
from src.core.principal import UserPrincipal
from src.services.worker_pool import cloudflare_oauth as oauth
from src.services.worker_pool.connection import (
    CapacityConnectionError, CloudflareOAuthGrant, load_cloudflare_connection,
    stage_cloudflare_api_key,
)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        public_url="https://install.example.com",
        cloudflare_oauth_client_id="test-client",
        cloudflare_oauth_client_secret=SecretStr("test-oauth-secret"),
    )


async def test_oauth_state_requires_the_starting_session_and_is_consumed_once(settings, monkeypatch):
    user = UserPrincipal(uuid4(), "ops@example.com", None, auth_session_id=uuid4())
    candidate = CloudflareOAuthGrant("oauth-access", "oauth-refresh", datetime.now(timezone.utc))
    exchange = AsyncMock(return_value=candidate)
    monkeypatch.setattr(oauth, "_exchange", exchange)
    address = await oauth.start_cloudflare_oauth(settings, user, max_workers=3)
    url = urlsplit(address)
    query = parse_qs(url.query)
    assert url.hostname == "dash.cloudflare.com"
    assert query["redirect_uri"] == ["https://install.example.com/settings/kubernetes-executions"]
    assert query["response_type"] == ["code"]
    assert query["code_challenge_method"] == ["S256"]
    assert "test-oauth-secret" not in address
    state = query["state"][0]

    with pytest.raises(CapacityConnectionError, match="does not match"):
        await oauth.exchange_cloudflare_code(
            settings, replace(user, auth_session_id=uuid4()), code="fixture-code", state=state,
        )
    exchange.assert_not_awaited()
    grant, maximum = await oauth.exchange_cloudflare_code(settings, user, code="fixture-code", state=state)
    assert grant == candidate and maximum == 3
    assert exchange.await_args.args[1]["code_verifier"]

    with pytest.raises(CapacityConnectionError, match="already used"):
        await oauth.exchange_cloudflare_code(settings, user, code="fixture-code", state=state)
    exchange.assert_awaited_once()


async def test_expired_grant_rotates_without_replacing_worker_credentials(db_session, settings, monkeypatch):
    now = datetime.now(timezone.utc)
    before = CloudflareOAuthGrant("old-access", "old-refresh", now - timedelta(seconds=1))
    after = CloudflareOAuthGrant("new-access", "new-refresh", now + timedelta(hours=1))
    exchange = AsyncMock(return_value=after)
    monkeypatch.setattr(oauth, "_exchange", exchange)
    connection = await stage_cloudflare_api_key(
        db_session, before.access_token, updated_by="ops@example.com", oauth_grant=before,
    )
    renewed = await oauth.renew_cloudflare_grant(db_session, settings, connection)
    await db_session.flush()

    stored = await load_cloudflare_connection(db_session)
    assert stored is not None
    assert stored.oauth_grant == after
    assert renewed.generation == connection.generation
    assert renewed.capacity_token == connection.capacity_token
    assert "new-refresh" not in repr(stored) and "new-refresh" not in str(stored.metadata)
    assert (await oauth.renew_cloudflare_grant(db_session, settings, connection)).oauth_grant == after
    exchange.assert_awaited_once()
