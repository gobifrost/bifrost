"""Installation-owned Cloudflare Authorization Code with PKCE."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import Settings
from src.core.principal import UserPrincipal
from src.core.security import decrypt_secret, encrypt_secret
from src.core.cache.redis_client import get_shared_redis
from src.services.oauth_state_core import StateDecodeError, decode_state_jwt, encode_state_jwt
from src.services.worker_pool.cloudflare_setup import public_api_origin
from src.services.worker_pool.connection import (
    CapacityConnectionError,
    CloudflareConnection,
    CloudflareOAuthClient,
    CloudflareOAuthGrant,
    load_cloudflare_connection,
    lock_connection,
    update_cloudflare_oauth_grant,
)

AUTHORIZE_URL = "https://dash.cloudflare.com/oauth2/auth"
TOKEN_URL = "https://dash.cloudflare.com/oauth2/token"
CALLBACK_PATH = "/settings/kubernetes-executions"
STATE_AUDIENCE = "bifrost-cloudflare-capacity-oauth"
STATE_TTL = timedelta(minutes=10)
SCOPES = "account-settings.read workers-scripts.write containers.write offline_access"


class _TokenResponse(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    access_token: SecretStr = Field(min_length=1, max_length=8192)
    refresh_token: SecretStr | None = Field(default=None, min_length=1, max_length=8192)
    expires_in: int = Field(gt=0, le=365 * 24 * 60 * 60)


def legacy_oauth_client(settings: Settings) -> CloudflareOAuthClient | None:
    if settings.cloudflare_oauth_client_id and settings.cloudflare_oauth_client_secret:
        return CloudflareOAuthClient(
            settings.cloudflare_oauth_client_id, settings.cloudflare_oauth_client_secret.get_secret_value(),
        )
    return None


def oauth_redirect_uri(settings: Settings) -> str:
    return public_api_origin(settings.public_url) + CALLBACK_PATH


async def start_cloudflare_oauth(
    settings: Settings, user: UserPrincipal, *, max_workers: int | None,
    client: CloudflareOAuthClient,
) -> str:
    if settings.worker_capacity_url or settings.worker_capacity_token:
        raise CapacityConnectionError("Remove deployment capacity credentials before connecting Cloudflare in Settings")
    uri = oauth_redirect_uri(settings)
    if user.auth_session_id is None or user.impersonation_session_id is not None:
        raise CapacityConnectionError("Use your own Bifrost browser session to connect Cloudflare")
    state, nonce = encode_state_jwt(
        audience=STATE_AUDIENCE,
        claims={"session_id": str(user.auth_session_id), "user_id": str(user.user_id),
                "redirect_uri": uri, "client_id": client.client_id, "max_workers": max_workers},
        ttl=STATE_TTL,
    )
    verifier = secrets.token_urlsafe(32)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    try:
        redis = await get_shared_redis()
        pending = encrypt_secret(json.dumps({
            "verifier": verifier, "client_id": client.client_id, "client_secret": client.client_secret,
        }))
        await redis.setex(f"{STATE_AUDIENCE}:{nonce}", int(STATE_TTL.total_seconds()), pending)
    except Exception:
        raise CapacityConnectionError("Cloudflare sign-in could not be started") from None
    query = urlencode({
        "client_id": client.client_id, "redirect_uri": uri, "response_type": "code",
        "state": state, "scope": SCOPES, "code_challenge": challenge, "code_challenge_method": "S256",
    })
    return f"{AUTHORIZE_URL}?{query}"


async def exchange_cloudflare_code(
    settings: Settings, user: UserPrincipal, *, code: str, state: str,
) -> tuple[CloudflareOAuthGrant, int | None]:
    uri = oauth_redirect_uri(settings)
    try:
        claims = decode_state_jwt(state, audience=STATE_AUDIENCE)
    except StateDecodeError:
        raise CapacityConnectionError("Cloudflare sign-in expired. Start again from Workers settings.") from None
    if (user.auth_session_id is None or user.impersonation_session_id is not None
            or claims.get("session_id") != str(user.auth_session_id)
            or claims.get("user_id") != str(user.user_id) or claims.get("redirect_uri") != uri
            or not isinstance(claims.get("nonce"), str)):
        raise CapacityConnectionError("Cloudflare sign-in does not match this Bifrost session")
    try:
        redis = await get_shared_redis()
        pending = await redis.getdel(f"{STATE_AUDIENCE}:{claims['nonce']}")
    except Exception:
        raise CapacityConnectionError("Cloudflare sign-in could not be verified") from None
    if not pending:
        raise CapacityConnectionError("Cloudflare sign-in was already used or expired. Start again from Workers settings.")
    try:
        data = json.loads(decrypt_secret(pending.decode("ascii") if isinstance(pending, bytes) else pending))
        client = CloudflareOAuthClient(data["client_id"], data["client_secret"])
        if client.client_id != claims.get("client_id"):
            raise ValueError
        verifier = data["verifier"]
    except Exception:
        raise CapacityConnectionError("Cloudflare sign-in expired. Start again from Workers settings.") from None
    grant = await _exchange(client, {
        "grant_type": "authorization_code", "code": code, "redirect_uri": uri, "code_verifier": verifier,
    })
    return grant, claims.get("max_workers")


async def _exchange(
    client: CloudflareOAuthClient, form: dict[str, str], *, previous_refresh: str | None = None,
) -> CloudflareOAuthGrant:
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=False) as http:
            response = await http.post(TOKEN_URL, auth=(client.client_id, client.client_secret), data=form)
            response.raise_for_status()
            token = _TokenResponse.model_validate(response.json())
    except (httpx.HTTPError, ValidationError, ValueError):
        raise CapacityConnectionError("Cloudflare sign-in was refused. Reconnect from Workers settings.") from None
    refresh = token.refresh_token.get_secret_value() if token.refresh_token is not None else previous_refresh
    if not refresh:
        raise CapacityConnectionError("Cloudflare did not grant offline access for worker setup")
    return CloudflareOAuthGrant(
        token.access_token.get_secret_value(), refresh,
        datetime.now(timezone.utc) + timedelta(seconds=token.expires_in), client,
    )


async def renew_cloudflare_grant(
    db: AsyncSession, settings: Settings, connection: CloudflareConnection,
) -> CloudflareConnection:
    """Serialize refresh and persist any rotated refresh credential before use."""
    if connection.oauth_grant is None or _fresh(connection.oauth_grant):
        return connection
    await lock_connection(db)
    current = await load_cloudflare_connection(db)
    if current is None or current.generation != connection.generation or current.oauth_grant is None:
        raise CapacityConnectionError("Cloudflare connection changed during authorization")
    if _fresh(current.oauth_grant):
        return current
    refresh = current.oauth_grant.refresh_token
    client = current.oauth_grant.client or legacy_oauth_client(settings)
    if client is None:
        raise CapacityConnectionError("Reconnect Cloudflare to save its OAuth client")
    grant = await _exchange(client, {"grant_type": "refresh_token", "refresh_token": refresh}, previous_refresh=refresh)
    await update_cloudflare_oauth_grant(db, connection.generation, grant)
    return replace(current, api_key=grant.access_token, oauth_grant=grant)


def _fresh(grant: CloudflareOAuthGrant) -> bool:
    return grant.expires_at > datetime.now(timezone.utc) + timedelta(minutes=2)
