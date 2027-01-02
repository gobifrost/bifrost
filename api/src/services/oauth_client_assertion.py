"""OAuth token-endpoint client assertions (RFC 7523).

This is **not** a Bifrost access-token minter. It signs the short-lived
``client_assertion`` used for ``private_key_jwt`` client authentication at an
identity provider's token endpoint, including EC keys (Authlib's client
assertion signer is RSA-only).

It is listed in the reviewed JWT allowlist in
``api/tests/unit/authorization/test_one_minter.py`` so the one-minter tripwire
stays accurate: access tokens are still minted only by
``src.services.authorization.tokens``.
"""

from __future__ import annotations

import secrets
import time

import jwt


def encode_client_assertion(
    *,
    client_id: str,
    token_endpoint: str,
    private_key: str,
    alg: str,
    kid: str | None = None,
    certificate_thumbprint: str | None = None,
    lifetime_seconds: int = 300,
) -> str:
    """Sign a short-lived RFC 7523 ``private_key_jwt`` assertion."""
    now = int(time.time())
    headers: dict[str, str] = {"alg": alg, "typ": "JWT"}
    if kid:
        headers["kid"] = kid
    if certificate_thumbprint:
        headers["x5t#S256"] = certificate_thumbprint
    claims = {
        "iss": client_id,
        "sub": client_id,
        "aud": token_endpoint,
        "jti": secrets.token_urlsafe(32),
        "iat": now,
        "exp": now + lifetime_seconds,
    }
    return jwt.encode(claims, private_key, algorithm=alg, headers=headers)


def encode_rollover_proof(object_id: str, private_key: str, thumbprint: str) -> str:
    """Microsoft Graph proof of possession for application addKey/removeKey."""
    now = int(time.time())
    return jwt.encode(
        {"iss": object_id, "aud": "00000002-0000-0000-c000-000000000000",
         "nbf": now, "exp": now + 300, "jti": secrets.token_urlsafe(32)},
        private_key, algorithm="RS256", headers={"x5t": thumbprint},
    )
