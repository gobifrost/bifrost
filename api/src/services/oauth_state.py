"""Signed, expiring and single-use state for integration OAuth callbacks.

State binds the provider, optional mapping, redirect URI and authenticated caller.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from src.core.principal import UserPrincipal
from src.core.security import decrypt_secret, encrypt_secret

from src.services.oauth_state_core import (
    StateDecodeError,
    consume_nonce as _consume_nonce,
    decode_state_jwt,
    encode_state_jwt,
    remember_nonce as _remember_nonce,
)

# Distinct from MCP state tokens AND from JWT access tokens so neither can
# masquerade as the other.
_STATE_AUDIENCE = "bifrost-integration-oauth-state"


# Backwards-compat alias for existing callers / tests that imported the old name.
OAuthStateError = StateDecodeError


def encode_state(
    *,
    provider_id: UUID,
    mapping_id: UUID | None = None,
    user: UserPrincipal,
    redirect_uri: str,
    personal: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Encode an integration OAuth ``state`` token and return ``(token, nonce)``.

    The caller is expected to record the nonce via :func:`remember_nonce`
    so the callback can reject replays.
    """
    claims: dict[str, Any] = {
        "provider_id": str(provider_id),
        "mapping_id": str(mapping_id) if mapping_id else None,
        "caller": caller_binding(user),
        "redirect_uri": redirect_uri,
    }
    if personal is not None:
        claims["sealed_personal"] = encrypt_secret(json.dumps(personal))
    return encode_state_jwt(audience=_STATE_AUDIENCE, claims=claims)


def caller_binding(user: UserPrincipal) -> dict[str, str | None]:
    """Bind a flow to the authenticated person or workload and its authority."""
    return {
        "user_id": str(user.user_id),
        "workload_credential_id": str(user.workload_credential_id) if user.workload_credential_id else None,
        "engine_execution_id": user.engine_execution_id,
        "service_id": user.service_id,
        "service_attempt_id": user.service_attempt_id,
        "impersonation_session_id": str(user.impersonation_session_id) if user.impersonation_session_id else None,
    }


def decode_state(token: str) -> dict[str, Any]:
    """Verify the integration ``state`` JWT and return its payload.

    Raises:
        OAuthStateError: any signature/expiry/format issue, or missing
        binding fields.
    """
    payload = decode_state_jwt(token, audience=_STATE_AUDIENCE)

    for required in ("provider_id", "mapping_id", "caller", "redirect_uri", "exp", "iat"):
        if required not in payload:
            raise OAuthStateError(f"state missing required field: {required}")

    if "sealed_personal" in payload:
        try:
            payload["personal"] = json.loads(decrypt_secret(payload.pop("sealed_personal")))
        except (TypeError, ValueError) as exc:
            raise OAuthStateError("Invalid personal OAuth state") from exc
    return payload


async def remember_nonce(nonce: str) -> None:
    """Persist a per-mapping state nonce in Redis. Best-effort."""
    await _remember_nonce(nonce, audience=_STATE_AUDIENCE)


async def consume_nonce(nonce: str) -> bool:
    """Atomically check-and-delete a per-mapping state nonce. See core docstring."""
    return await _consume_nonce(nonce, audience=_STATE_AUDIENCE)


__all__ = [
    "OAuthStateError",
    "consume_nonce",
    "decode_state",
    "encode_state",
    "remember_nonce",
]
