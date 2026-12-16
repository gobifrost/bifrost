"""Unit tests for ``src.services.oauth_state`` — the per-mapping OAuth state wrapper.

The underlying JWT primitives are tested separately in
``test_oauth_state_core.py``; this file only covers the per-mapping payload
shape and audience-isolation behaviour.
"""

from datetime import timedelta
from uuid import uuid4

import pytest

from src.core.principal import UserPrincipal

from src.services.oauth_state import (
    OAuthStateError,
    decode_state,
    encode_state,
)

USER = UserPrincipal(user_id=uuid4(), email="test@example.com", organization_id=None)
REDIRECT = "https://example.com/callback"


def test_round_trip_carries_provider_and_mapping():
    provider_id = uuid4()
    mapping_id = uuid4()
    token, nonce = encode_state(provider_id=provider_id, mapping_id=mapping_id, user=USER, redirect_uri=REDIRECT)

    payload = decode_state(token)
    assert payload["provider_id"] == str(provider_id)
    assert payload["mapping_id"] == str(mapping_id)
    assert payload["nonce"] == nonce
    assert payload["caller"]["user_id"] == str(USER.user_id)
    assert payload["redirect_uri"] == REDIRECT


def test_nonce_is_unique_per_call():
    """Each encode call generates a fresh nonce so replay detection has something to bite on."""
    p, m = uuid4(), uuid4()
    _, n1 = encode_state(provider_id=p, mapping_id=m, user=USER, redirect_uri=REDIRECT)
    _, n2 = encode_state(provider_id=p, mapping_id=m, user=USER, redirect_uri=REDIRECT)
    assert n1 != n2


def test_tampered_token_rejected():
    token, _ = encode_state(provider_id=uuid4(), mapping_id=uuid4(), user=USER, redirect_uri=REDIRECT)
    # Flip a char inside the JWT body (not the signature segment)
    parts = token.split(".")
    parts[1] = parts[1][:-1] + ("A" if parts[1][-1] != "A" else "B")
    with pytest.raises(OAuthStateError):
        decode_state(".".join(parts))


def test_garbage_token_rejected():
    with pytest.raises(OAuthStateError):
        decode_state("not-a-real-jwt")


def test_audience_isolation_mcp_token_rejected_here():
    """An MCP-audience state token must not decode as a per-mapping state token."""
    from src.services.mcp_client.oauth_state import encode_state as mcp_encode_state

    mcp_token, _ = mcp_encode_state(
        connection_id=uuid4(),
        flow_type="service",
        pkce_verifier="x" * 64,
    )
    with pytest.raises(OAuthStateError):
        decode_state(mcp_token)


def test_expired_token_rejected():
    """A token whose exp is in the past must be rejected even with a valid signature."""
    from src.services.oauth_state_core import encode_state_jwt

    # Encode directly via the core so we can set a negative TTL — the wrapper's default
    # arg captures the module constant at definition time, so monkeypatching it doesn't help.
    token, _ = encode_state_jwt(
        audience="bifrost-integration-oauth-state",
        claims={"provider_id": "p", "mapping_id": "m"},
        ttl=timedelta(seconds=-60),
    )
    with pytest.raises(OAuthStateError):
        decode_state(token)


@pytest.mark.asyncio
async def test_nonce_store_unavailable_fails_closed():
    from unittest.mock import patch
    from src.services.oauth_state import consume_nonce, remember_nonce

    with patch("src.core.redis_client.get_redis_client", side_effect=ConnectionError("fixture unavailable")):
        await remember_nonce("fixture-nonce")
        consumed = await consume_nonce("fixture-nonce")
        assert consumed is False


def test_personal_state_keeps_pkce_verifier_and_user_values_out_of_the_browser():
    from src.services.oauth_state_core import decode_state_jwt, generate_pkce_verifier

    verifier = generate_pkce_verifier()
    personal = {"verifier": verifier, "field_values": {"tenant": "personal-tenant"}}
    state, _ = encode_state(provider_id=uuid4(), user=USER, redirect_uri=REDIRECT, personal=personal)
    visible = decode_state_jwt(state, audience="bifrost-integration-oauth-state")
    assert "personal" not in visible
    assert verifier not in str(visible)
    assert "personal-tenant" not in str(visible)
    assert decode_state(state)["personal"] == personal
