"""GitHub App setup and credentials for the platform's existing Git connection."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode, urlsplit
from uuid import UUID, uuid4

import httpx
import jwt
from cryptography.fernet import InvalidToken
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import GitAppReplacementCredentials, GitAppSetupHistory, GitAppConnectionRequest, GitAppManifestRequest, GitAppSetupResponse, SolutionGitSource
from src.config import get_settings
from src.core.cache.redis_client import get_shared_redis
from src.models.orm.config import SystemConfig
from src.services.github_config import GitHubConfig, _get_fernet, get_github_config, lock_github_config
from src.services.oauth_state_core import (
    StateDecodeError, consume_nonce, decode_state_jwt, encode_state_jwt, remember_nonce,
)

SETUP_TTL = timedelta(minutes=30)
# An expired ``ready`` setup may still be used by an admitted connect job.
SETUP_READY_SECRET_GRACE = timedelta(hours=24)
SETUP_DELETE_GRACE = timedelta(days=7)
STATE_AUDIENCE = "bifrost-git-app"
GITHUB_WEBHOOK_PATH = "/api/github/webhook"
_NAME = re.compile(r"[A-Za-z0-9_.-]+\Z")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GitHubWebhookDelivery:
    app_id: int
    installation_id: int | None
    repository_id: int | None
    allowed_source_ids: set[UUID]
    payload: dict[str, Any]


class _ManifestCodeLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # HTTPX logs request URLs at INFO; manifest conversion codes are secrets.
        record.msg = re.sub(r"(https://api\.github\.com/app-manifests/)[^/\s]+(/conversions)",
                            r"\1[redacted]\2", record.getMessage())
        record.args = ()
        return True


logging.getLogger("httpx").addFilter(_ManifestCodeLogFilter())


def http_client() -> httpx.AsyncClient:
    """Transport seam for provider fixtures; production always uses verified TLS."""
    return httpx.AsyncClient(timeout=20, follow_redirects=False)


def fail(message: str, status: int = 400) -> HTTPException:
    return HTTPException(status_code=status, detail=message)


def _json(response: httpx.Response, *, installations: bool = False) -> dict:
    try:
        result = response.json()
    except ValueError as exc:
        raise fail("GitHub returned an invalid response. Resume setup after checking GitHub.", 502) from exc
    if installations and isinstance(result, list):
        return {"installations": result}
    if not isinstance(result, dict) or installations:
        raise fail("GitHub returned an invalid response.", 502)
    return result


def app_jwt(app: dict[str, Any]) -> str:
    try:
        pem = app["private_key"].encode()
        key = serialization.load_pem_private_key(pem, password=None)
        if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
            raise ValueError("invalid key")
        now = int(time.time())
        return jwt.encode({"iss": str(app["id"]), "iat": now - 60, "exp": now + 540}, key, algorithm="RS256")
    except (KeyError, TypeError, ValueError) as exc:
        raise fail("A valid RSA private key of at least 2048 bits is required.") from exc


def external_origin() -> str:
    origin = get_settings().public_url.rstrip("/")
    parsed = urlsplit(origin)
    if not parsed.hostname or (parsed.scheme != "https" and not (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"})) or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path:
        raise fail("Configure BIFROST_PUBLIC_URL as the external HTTPS origin before setting up GitHub.")
    return origin


def github_webhook_url() -> str:
    return external_origin() + GITHUB_WEBHOOK_PATH


async def _request(method: str, path: str, token: str, *, data: dict | None = None, params: dict | None = None) -> dict:
    """Only fixed App endpoints and numeric installation IDs reach this transport."""
    if method not in {"GET", "POST", "PATCH"}:
        raise fail("Invalid GitHub App operation.")
    pattern = (r"/(?:app|user/installations|installation/repositories|app/installations|app/installations/[1-9][0-9]*|user/installations/[1-9][0-9]*/repositories)"
               if method == "GET" else r"/app/installations/[1-9][0-9]*/access_tokens")
    if method == "PATCH" or path == "/app/hook/config":
        if path != "/app/hook/config" or method not in {"GET", "PATCH"}:
            raise fail("Invalid GitHub App operation.")
    elif not re.fullmatch(pattern, path):
        raise fail("Invalid GitHub App operation.")
    # Keep the endpoint allowlist, then encode input before URL construction.
    url = "https://api.github.com" + quote(path, safe="/")
    async with http_client() as client:
        try:
            response = await client.request(method, url, headers={
                "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }, json=data, params=params)
        except httpx.HTTPError as exc:
            raise fail("GitHub could not be reached. Resume setup after checking GitHub.", 502) from exc
    if response.status_code == 429 or (response.status_code == 403 and (response.headers.get("X-RateLimit-Remaining") == "0" or "Retry-After" in response.headers)):
        retry_after = response.headers.get("Retry-After", "")
        reset_at = response.headers.get("X-RateLimit-Reset", "")
        seconds = int(retry_after) if retry_after.isascii() and retry_after.isdecimal() else (
            int(reset_at) - int(time.time()) if reset_at.isascii() and reset_at.isdecimal() else 60
        )
        raise HTTPException(429, "GitHub rate limit reached. Wait before retrying.", headers={"Retry-After": str(min(3600, max(1, seconds)))})
    if response.status_code in {401, 403, 404, 422}:
        raise fail("GitHub App access was denied. Check installation, repository access and permissions.", 403)
    if not response.is_success:
        raise fail("GitHub App request failed.", 502)
    return _json(response, installations=path == "/app/installations")


async def _row(db: AsyncSession, setup_id: UUID, user_id: str, scope: UUID | None, *, expired_ok: bool = False, for_update: bool = False) -> tuple[SystemConfig, dict]:
    query = select(SystemConfig).where(
        SystemConfig.category == "github_setup", SystemConfig.key == str(setup_id),
        SystemConfig.organization_id == scope,
    ).execution_options(populate_existing=True)
    row = (await db.execute(query.with_for_update() if for_update else query)).scalar_one_or_none()
    if row is None or row.created_by != str(user_id):
        raise fail("GitHub setup was not found.", 404)
    payload = json.loads(_get_fernet().decrypt(row.value_bytes or b""))
    if not expired_ok and datetime.fromisoformat(payload["expires_at"]) <= datetime.now(timezone.utc):
        raise fail("GitHub authorization expired. Return to Settings to continue.", 410)
    return row, payload


async def _save(db: AsyncSession, row: SystemConfig, payload: dict) -> None:
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    row.value_json = {"stage": payload["stage"]}
    row.updated_at = datetime.now(timezone.utc)
    await db.commit()


def _strip_app_secrets(payload: dict) -> bool:
    stripped = payload.pop("webhook_secret", None) is not None
    app = payload.get("app")
    secret_keys = {"private_key", "client_secret", "webhook_secret"}
    if not isinstance(app, dict) or not (secret_keys & app.keys()):
        return stripped
    payload["app"] = {key: value for key, value in app.items() if key not in secret_keys}
    return True


def _positive_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def matching_github_webhook_sources(
    sources: list[tuple[UUID, dict]], *, installation_id: int | None
) -> list[tuple[UUID, int, str]]:
    """Return active, installation-bound App credentials for one delivery."""
    matching: list[tuple[UUID, int, str]] = []
    for source_id, source in sources:
        if source.get("auth_kind", "app") != "app" or not source.get("enabled"):
            continue
        app = source.get("app")
        if not isinstance(app, dict):
            continue
        secret = app.get("webhook_secret")
        app_id = _positive_int(app.get("id"))
        if (
            app_id is None
            or (installation_id is not None and _positive_int(source.get("installation_id")) != installation_id)
            or not isinstance(secret, str)
            or not secret
        ):
            continue
        matching.append((source_id, app_id, secret))
    return matching


def verify_github_webhook_signature(
    raw_body: bytes, signature: str | None, secrets: list[str]
) -> bool:
    if not isinstance(signature, str) or not signature.startswith("sha256="):
        return False
    supplied = signature.removeprefix("sha256=")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", supplied):
        return False
    return any(
        hmac.compare_digest(
            hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest(), supplied
        )
        for secret in secrets
    )


def _github_webhook_payload(raw_body: bytes) -> tuple[dict[str, Any], int | None, int | None]:
    try:
        payload = json.loads(raw_body)
    except (ValueError, RecursionError) as exc:
        raise fail("Invalid GitHub webhook payload.", 400) from exc
    if not isinstance(payload, dict):
        raise fail("Invalid GitHub webhook payload.", 400)
    installation = payload.get("installation")
    repository = payload.get("repository")
    installation_id = _positive_int(installation.get("id")) if isinstance(installation, dict) else None
    repository_id = _positive_int(repository.get("id")) if isinstance(repository, dict) else None
    return payload, installation_id, repository_id


async def verify_github_webhook(
    db: AsyncSession, raw_body: bytes, signature: str | None, *, require_repository: bool
) -> GitHubWebhookDelivery:
    """Authenticate a GitHub delivery against all matching stored App bindings."""
    if not signature or not re.fullmatch(r"sha256=[0-9a-f]{64}", signature):
        raise fail("Invalid GitHub webhook signature.", 401)
    payload, installation_id, repository_id = _github_webhook_payload(raw_body)
    if require_repository and (installation_id is None or repository_id is None):
        raise fail("Invalid GitHub webhook payload.", 400)
    source_query = select(SystemConfig).where(
        SystemConfig.category == "github_solution_source",
        SystemConfig.key.like(f"%:{installation_id}")
        if installation_id is not None else SystemConfig.key.not_like("pat:%"),
    )
    rows = (await db.execute(source_query)).scalars().all()
    sources: list[tuple[UUID, dict]] = []
    for row in rows:
        try:
            encrypted = row.value_bytes or b""
            source_payload = json.loads(_get_fernet().decrypt(encrypted))
        except (InvalidToken, UnicodeDecodeError, json.JSONDecodeError, TypeError):
            continue
        if isinstance(source_payload, dict):
            sources.append((row.id, source_payload))
    candidates = matching_github_webhook_sources(
        sources,
        installation_id=installation_id,
    )
    signed = [
        candidate for candidate in candidates
        if verify_github_webhook_signature(raw_body, signature, [candidate[2]])
    ]
    app_ids = {candidate[1] for candidate in signed}
    if len(app_ids) != 1:
        raise fail("Invalid GitHub webhook signature.", 401)
    # Authenticate before asking GitHub for a token limited to the signed repository.
    if repository_id is not None and installation_id is not None:
        from shared.solution_git_sources import verify_installation_repository

        name = payload["repository"].get("full_name")
        if not isinstance(name, str) or not name:
            raise fail("Invalid GitHub webhook repository.", 400)
        await verify_installation_repository(
            dict(sources)[signed[0][0]]["app"], installation_id, repository_id, name,
        )
    return GitHubWebhookDelivery(
        app_id=app_ids.pop(),
        installation_id=installation_id,
        repository_id=repository_id,
        allowed_source_ids={candidate[0] for candidate in signed},
        payload=payload,
    )


async def _repair_app_webhook(db: AsyncSession, app: dict, scope: UUID | None) -> None:
    """Only an explicit administrator callback may repair the App-wide signing key."""
    from shared.solution_git_sources import CATEGORY, _payload

    app_id = int(app["id"])
    rows = (await db.execute(select(SystemConfig).where(
        SystemConfig.category == CATEGORY, SystemConfig.key.like(f"{app_id}:%"),
    ).order_by(SystemConfig.id).with_for_update().execution_options(populate_existing=True))).scalars().all()
    if not rows or any(row.organization_id != scope for row in rows):
        raise fail("This App spans multiple scopes. Review webhook settings before replacing its secret.", 409)
    records = [(row, _payload(row)) for row in rows]
    if any(value["app"]["id"] != app_id for _, value in records):
        raise fail("The saved GitHub App identity changed.", 409)
    known = {value["app"]["webhook_secret"] for _, value in records if value["app"].get("webhook_secret")}
    if len(known) > 1:
        raise fail("Saved webhook credentials disagree. Review the App settings.", 409)
    token = app_jwt(app)
    config = await _request("GET", "/app/hook/config", token)
    if config.get("url") != github_webhook_url():
        raise fail("The GitHub App webhook points elsewhere. Its settings were left unchanged.", 409)
    secret = next(iter(known)) if known else secrets.token_urlsafe(32)
    for row, value in records:
        if value["app"].get("webhook_secret") != secret:
            value["app"]["webhook_secret"] = secret
            row.value_bytes = _get_fernet().encrypt(json.dumps(value).encode())
    await db.flush()
    if not known or not config.get("secret"):
        await _request("PATCH", "/app/hook/config", token, data={"secret": secret})


async def configure_source_webhook(
    db: AsyncSession, source_id: UUID, scope: UUID | None, webhook_secret: str
) -> tuple[SolutionGitSource, str]:
    """Store an explicitly supplied App webhook secret without changing GitHub."""
    from shared.solution_git_sources import _public, load_source

    callback_url = github_webhook_url()
    row, payload = await load_source(db, source_id, scope)
    if payload.get("auth_kind", "app") != "app" or not isinstance(payload.get("app"), dict):
        raise fail("Webhooks require a GitHub App connection.", 409)
    payload["app"]["webhook_secret"] = webhook_secret
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    await db.commit()
    return _public(row, payload), callback_url


def _expires_at(payload: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(payload["expires_at"])
    except (KeyError, TypeError, ValueError):
        return None


async def _clear_user_token(setup_id: UUID) -> None:
    try:
        redis = await get_shared_redis()
        await redis.delete(f"github:setup-user-token:{setup_id}")
    except Exception:
        # A Redis outage must not hide the stored setup from Settings.
        logger.warning("GitHub setup user token could not be cleared", exc_info=True)


def _registration_saved(payload: dict) -> bool:
    """Only a completed manifest or verified restoration owns credentials here."""
    app = payload.get("app") or {}
    return bool(
        (payload.get("registered_here") or payload.get("restored_registration"))
        and not payload.get("connection_source_id")
        and payload.get("stage") in {"authorization", "installation", "repository", "ready"}
        and all(app.get(key) for key in ("id", "client_id", "private_key", "client_secret"))
    )


def _reset_authorization(payload: dict) -> None:
    for key in ("installation_id", "repository", "repository_id", "source_id", "connection_name",
                "repositories", "installations", "prior_generation"):
        payload.pop(key, None)
    payload["stage"] = "authorization"


def _retire_session(row: SystemConfig, payload: dict, now: datetime) -> bool:
    if _registration_saved(payload):
        if (row.value_json or {}).get("awaiting_authorization"):
            return False
        _reset_authorization(payload)
        # A fresh authorization resets this marker through _save.
        row.value_json = {"stage": "authorization", "awaiting_authorization": True}
    elif _strip_app_secrets(payload):
        row.value_json = {"stage": payload["stage"]}
    else:
        return False
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    row.updated_at = now
    return True


async def _scrub_expired_setup(
    db: AsyncSession, row: SystemConfig, payload: dict, *, now: datetime | None = None
) -> dict:
    """Retire expired access without erasing a managed registration."""
    current = now or datetime.now(timezone.utc)
    expires_at = _expires_at(payload)
    if payload.get("stage") == "connected" or expires_at is None or expires_at > current:
        return payload
    if payload.get("stage") == "ready" and expires_at > current - SETUP_READY_SECRET_GRACE:
        return payload
    if _retire_session(row, payload, current):
        await db.commit()
    await _clear_user_token(UUID(row.key))
    return payload


async def delete_setup(
    db: AsyncSession,
    setup_id: UUID,
    *,
    user_id: str,
    scope: UUID | None,
) -> None:
    """Remove an unfinished setup and its cached user token."""
    row, payload = await _row(db, setup_id, user_id, scope, expired_ok=True, for_update=True)
    if payload.get("stage") == "connected":
        raise fail("This setup is already connected. Disconnect the workspace instead.", 409)
    await db.delete(row)
    await db.commit()
    await _clear_user_token(setup_id)


async def scrub_expired_setups(
    db: AsyncSession, *, now: datetime | None = None
) -> dict[str, int]:
    """Retire expired sessions and delete temporary drafts past their grace period."""
    current = now or datetime.now(timezone.utc)
    rows = (await db.execute(select(SystemConfig).where(
        SystemConfig.category == "github_setup",
        SystemConfig.value_json["awaiting_authorization"].as_boolean().is_not(True),
    ).with_for_update(skip_locked=True).limit(1000))).scalars().all()
    scrubbed = deleted = 0
    for row in rows:
        try:
            payload = json.loads(_get_fernet().decrypt(row.value_bytes or b""))
        except (InvalidToken, ValueError, TypeError):
            logger.warning("Unreadable GitHub setup row skipped: %s", row.id)
            continue
        expires_at = _expires_at(payload)
        if (payload.get("stage") == "connected" and not payload.get("saved_installation")) or expires_at is None or expires_at > current:
            continue
        setup_id = UUID(row.key)
        if payload.get("saved_installation") or (expires_at <= current - SETUP_DELETE_GRACE and not _registration_saved(payload)):
            await db.delete(row)
            deleted += 1
        elif payload.get("stage") != "ready" or expires_at <= current - SETUP_READY_SECRET_GRACE:
            if _retire_session(row, payload, current):
                scrubbed += 1
        else:
            continue
        await _clear_user_token(setup_id)
    await db.commit()
    return {"scrubbed": scrubbed, "deleted": deleted}


async def get_setup(db: AsyncSession, setup_id: UUID, user_id: str, scope: UUID | None) -> GitAppSetupResponse:
    row, payload = await _row(db, setup_id, user_id, scope, expired_ok=True, for_update=True)
    payload = await _scrub_expired_setup(db, row, payload)
    return setup_response(setup_id, payload)


async def latest_setup(db: AsyncSession, user_id: str, scope: UUID | None, purpose: str = "workspace") -> GitAppSetupHistory | None:
    rows = (await db.execute(select(SystemConfig).where(
        SystemConfig.category == "github_setup", SystemConfig.organization_id == scope,
        SystemConfig.created_by == str(user_id),
    ).order_by(SystemConfig.created_at.desc()))).scalars().all()
    attempts: list[GitAppSetupResponse] = []
    for row in rows:
        try:
            candidate = json.loads(_get_fernet().decrypt(row.value_bytes or b""))
        except (InvalidToken, ValueError, TypeError):
            logger.warning("Unreadable GitHub setup row skipped: %s", row.id)
            continue
        if candidate.get("connection_source_id") or candidate.get("purpose", "workspace") != purpose:
            continue
        if candidate["stage"] == "connected":
            if not attempts:
                attempts.append(setup_response(UUID(row.key), candidate))
            continue
        if candidate["stage"] == "registration":
            candidate["stage"] = "registration_needs_review"
        attempts.append(setup_response(UUID(row.key), candidate))
    if not attempts:
        return None
    # Clean up the latest expired attempt under a lock. Background cleanup
    # handles older attempts. Never return secrets or stale repository grants.
    latest = attempts[0]
    if latest.expires_at <= datetime.now(timezone.utc) and latest.stage != "connected":
        row, payload = await _row(db, latest.setup_id, user_id, scope, expired_ok=True, for_update=True)
        await _scrub_expired_setup(db, row, payload)
    return GitAppSetupHistory(**latest.model_dump(), other_setups=attempts[1:])


def setup_response(setup_id: UUID, payload: dict) -> GitAppSetupResponse:
    app = payload.get("app", {})
    slug = app.get("slug")
    if slug and not _NAME.fullmatch(slug):
        raise fail("GitHub returned an invalid App identity.", 502)
    now = datetime.now(timezone.utc)
    expired = datetime.fromisoformat(payload["expires_at"]) <= now and payload["stage"] != "connected"
    recovery = None
    if expired and app.get("id") and app.get("client_id") and not payload.get("connection_source_id") and (
        payload["stage"] != "ready" or datetime.fromisoformat(payload["expires_at"]) <= now - SETUP_READY_SECRET_GRACE
    ):
        recovery = "reauthorize" if _registration_saved(payload) else "replace_credentials"
    owner = payload.get("registration_owner")
    settings_url = None
    if slug and slug not in {".", ".."} and owner:
        if owner == "personal":
            settings_url = f"https://github.com/settings/apps/{slug}"
        elif re.fullmatch(r"org:[A-Za-z0-9][A-Za-z0-9-]{0,38}", owner):
            settings_url = f"https://github.com/organizations/{owner[4:]}/settings/apps/{slug}"
    return GitAppSetupResponse(
        registration_saved=_registration_saved(payload), app_settings_url=settings_url, app_id=app.get("id"), recovery=recovery,
        purpose=payload.get("purpose", "workspace"), source_id=payload.get("source_id"), source_organization_id=payload.get("source_scope"),
        setup_id=setup_id, stage=payload["stage"], expires_at=payload["expires_at"],
        allow_workspace_write=bool(payload.get("allow_workspace_write", payload.get("purpose", "workspace") == "workspace")),
        app_name=app.get("name"), install_url=f"https://github.com/apps/{slug}/installations/new" if slug else None,
        installations=[] if expired else payload.get("installations", []), repositories=[] if expired else payload.get("repositories", []),
    )


async def _state(setup_id: UUID, user_id: str, scope: UUID | None, step: str) -> str:
    token, nonce = encode_state_jwt(audience=STATE_AUDIENCE, claims={
        "setup_id": str(setup_id), "user_id": str(user_id), "scope": str(scope) if scope else None, "step": step,
    })
    await remember_nonce(nonce, audience=STATE_AUDIENCE)
    return f"{step}.{token}"


def _decode_state(state: str, user_id: str, scope: UUID | None, step: str) -> dict:
    try:
        prefix, token = state.split(".", 1)
        payload = decode_state_jwt(token, audience=STATE_AUDIENCE)
        if prefix != step or payload.get("step") != step or payload.get("user_id") != str(user_id) or payload.get("scope") != (str(scope) if scope else None):
            raise ValueError("wrong caller")
        UUID(payload["setup_id"])
        return payload
    except (StateDecodeError, ValueError, KeyError) as exc:
        raise fail("GitHub callback is invalid, expired or belongs to another session.", 403) from exc


async def start_manifest(db: AsyncSession, request: GitAppManifestRequest, user_id: str, scope: UUID | None) -> dict:
    origin = external_origin()
    setup_id = uuid4()
    config = await get_github_config(db, scope)
    allow_workspace_write = request.purpose == "workspace" or request.allow_workspace_write
    payload = {"stage": "registration", "expires_at": (datetime.now(timezone.utc) + SETUP_TTL).isoformat(),
               "purpose": request.purpose, "workflows": request.workflows if allow_workspace_write else False,
               "allow_workspace_write": allow_workspace_write,
               "prior_generation": config.generation if config else None}
    payload["registration_owner"] = "personal" if request.owner_type == "user" else "org:" + request.owner
    if request.connect_installations:
        payload["connect_installations"] = True
    target_scope = request.organization_id if "organization_id" in request.model_fields_set else scope
    payload["source_scope"] = str(target_scope) if target_scope is not None else None
    row = SystemConfig(category="github_setup", key=str(setup_id), organization_id=scope, created_by=str(user_id))
    db.add(row)
    await _save(db, row, payload)
    state = await _state(setup_id, user_id, scope, "manifest")
    action = "https://github.com/settings/apps/new" if request.owner_type == "user" else f"https://github.com/organizations/{request.owner}/settings/apps/new"
    permissions = {"contents": "write" if allow_workspace_write else "read"}
    if payload["workflows"]:
        permissions["workflows"] = "write"
    return {**setup_response(setup_id, payload).model_dump(mode="json"),
            "registration_url": action + "?" + urlencode({"state": state}),
            "manifest": {"name": request.name, "url": origin, "public": request.public,
                         "redirect_url": origin + "/settings/github", "callback_urls": [origin + "/settings/github"],
                         "request_oauth_on_install": True,
                         "hook_attributes": {"active": True, "url": github_webhook_url()},
                         "default_events": ["push", "release"], "default_permissions": permissions}}


async def complete_manifest(db: AsyncSession, code: str, state: str, user_id: str, scope: UUID | None) -> GitAppSetupResponse:
    unconfirmed = "Registration may have completed. Review the App in GitHub; do not create another App."
    claims = _decode_state(state, user_id, scope, "manifest")
    setup_id = UUID(claims["setup_id"])
    redis = await get_shared_redis()
    async with redis.lock(f"github:setup:{setup_id}", timeout=60, blocking_timeout=2):
        row, payload = await _row(db, setup_id, user_id, scope)
        if payload.get("app"):
            return setup_response(setup_id, payload)
        if payload["stage"] != "registration" or not await consume_nonce(claims["nonce"], audience=STATE_AUDIENCE):
            raise fail("Registration needs review in GitHub before continuing.", 409)
        payload["stage"] = "registration_needs_review"
        await _save(db, row, payload)
        # The one-use code is never retried after an uncertain provider response.
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,1024}", code):
            raise fail("Invalid GitHub registration code.")
        async with http_client() as client:
            try:
                response = await client.post(f"https://api.github.com/app-manifests/{quote(code, safe='')}/conversions", headers={"Accept": "application/vnd.github+json"})
            except httpx.HTTPError as exc:
                raise fail(unconfirmed, 502) from exc
        if not response.is_success:
            raise fail("Registration could not be confirmed. Review the App in GitHub before continuing.", 409)
        result = _json(response)
        try:
            app = {"id": result["id"], "client_id": result["client_id"], "client_secret": result["client_secret"],
                   "private_key": result["pem"], "slug": result["slug"], "name": result["name"]}
            if isinstance(result.get("webhook_secret"), str) and result["webhook_secret"]:
                app["webhook_secret"] = result["webhook_secret"]
        except KeyError as exc:
            raise fail(unconfirmed, 502) from exc
        app_jwt(app)
        payload.update(app=app, stage="authorization", registered_here=True)
        await _save(db, row, payload)
        return setup_response(setup_id, payload)


async def existing_app(db: AsyncSession, app: dict, user_id: str, scope: UUID | None, purpose: str = "workspace", *, source_scope: UUID | None = None, allow_workspace_write: bool = False, connect_installations: bool = False, reuse_installation_id: int | None = None, sync_installed_accounts: bool = False, repair_webhook: bool = False) -> GitAppSetupResponse:
    identity = await _request("GET", "/app", app_jwt(app))
    if int(identity["id"]) != int(app["id"]):
        raise fail("The private key does not belong to this App.", 403)
    setup_id = uuid4()
    config = await get_github_config(db, scope)
    app.update(slug=identity["slug"], name=identity["name"])
    workspace_write = purpose == "workspace" or allow_workspace_write
    payload = {"app": app, "purpose": purpose, "stage": "authorization", "allow_workspace_write": workspace_write,
               "workflows": workspace_write and identity.get("permissions", {}).get("workflows") == "write",
               "expires_at": (datetime.now(timezone.utc) + SETUP_TTL).isoformat(), "prior_generation": config.generation if config else None}
    if sync_installed_accounts:
        payload.update(sync_installed_accounts=True, connect_installations=True, repair_webhook=repair_webhook)
    elif reuse_installation_id is not None:
        payload["reuse_installation_id"] = reuse_installation_id
    if connect_installations:
        payload["connect_installations"] = True
    payload["source_scope"] = str(source_scope) if source_scope is not None else None
    row = SystemConfig(category="github_setup", key=str(setup_id), organization_id=scope, created_by=str(user_id))
    db.add(row)
    await _save(db, row, payload)
    return setup_response(setup_id, payload)


async def authorize_setup(
    db: AsyncSession, setup_id: UUID, user_id: str, scope: UUID | None, *,
    replacement: GitAppReplacementCredentials | None = None,
    connect_installations: bool = False,
    installation_state: str | None = None,
    authorize_connection_scope: Callable[[UUID | None], Awaitable[None]] | None = None,
) -> str:
    row, payload = await _row(db, setup_id, user_id, scope, expired_ok=True, for_update=True)
    now = datetime.now(timezone.utc)
    expired = datetime.fromisoformat(payload["expires_at"]) <= now
    if installation_state is not None:
        # Older registrations return to the setup URL before GitHub consent.
        # Rotate the original nonce without extending or resetting the setup.
        claims = _decode_state(installation_state, user_id, scope, "oauth")
        if replacement is not None or claims["setup_id"] != str(setup_id) or payload["stage"] != "authorization" or expired:
            raise fail("GitHub installation does not match an active authorization.", 403)
        if payload.get("purpose") == "solution":
            if authorize_connection_scope is None:
                raise fail("Check connection permissions before continuing.", 403)
            await authorize_connection_scope(_connection_intent_scope(payload))
        if not await consume_nonce(claims["nonce"], audience=STATE_AUDIENCE):
            raise fail("Authorization callback has already been used.", 409)
        return await _authorization_url(payload, setup_id, user_id, scope)
    if expired or replacement is not None:
        if payload["stage"] == "connected" or payload.get("connection_source_id"):
            raise fail("Use the saved GitHub connection.", 409)
        if payload.get("purpose") == "solution":
            if authorize_connection_scope is None:
                raise fail("Check connection permissions before reconnecting.", 403)
            await authorize_connection_scope(_connection_intent_scope(payload))
        if replacement is not None:
            app = payload.get("app", {})
            if setup_response(setup_id, payload).recovery != "replace_credentials" and not payload.get("replacing_credentials"):
                raise fail("This registration does not need replacement credentials.", 409)
            restored = {"id": app["id"], "client_id": app["client_id"],
                        "private_key": replacement.private_key.get_secret_value(),
                        "client_secret": replacement.client_secret.get_secret_value()}
            identity = await _request("GET", "/app", app_jwt(restored))
            if identity.get("id") != app["id"] or identity.get("client_id", app["client_id"]) != app["client_id"]:
                raise fail("The key does not match this GitHub App.", 403)
            restored.update(name=identity["name"], slug=identity["slug"])
            payload.update(app=restored, replacing_credentials=True)
        elif setup_response(setup_id, payload).recovery != "reauthorize":
            raise fail("This setup expired. Recover the existing App in GitHub settings.", 410)
    if not payload.get("app"):
        raise fail("Finish App registration or use an existing App first.", 409)
    if payload["stage"] == "connected":
        raise fail("This setup has already connected the App.", 409)
    if connect_installations:
        if not (replacement or payload.get("reuse_installation_id") or _registration_saved(payload)):
            raise fail("Select a managed installation before authorizing access.", 409)
        if authorize_connection_scope is None:
            raise fail("Check connection permissions before continuing.", 403)
        target = _connection_intent_scope(payload) if payload.get("purpose") == "solution" else scope
        await authorize_connection_scope(target)
        if target != scope and payload.get("allow_workspace_write"):
            raise fail("Workspace write access requires the current organization.", 403)
        if payload.get("purpose", "workspace") == "workspace":
            payload.update(purpose="solution", source_scope=str(scope) if scope else None,
                           allow_workspace_write=False, workflows=False)
        payload["connect_installations"] = True
    _reset_authorization(payload)
    current = await get_github_config(db, scope)
    payload["prior_generation"] = current.generation if current else None
    payload.update(stage="authorization", expires_at=(datetime.now(timezone.utc) + SETUP_TTL).isoformat())
    redis = await get_shared_redis()
    await redis.delete(f"github:setup-user-token:{setup_id}")
    await _save(db, row, payload)
    return await _authorization_url(payload, setup_id, user_id, scope)


async def _authorization_url(payload: dict, setup_id: UUID, user_id: str, scope: UUID | None) -> str:
    return "https://github.com/login/oauth/authorize?" + urlencode({
        "client_id": payload["app"]["client_id"], "redirect_uri": external_origin() + "/settings/github",
        "state": await _state(setup_id, user_id, scope, "oauth"),
    })


async def complete_authorization(
    db: AsyncSession,
    code: str,
    state: str,
    user_id: str,
    scope: UUID | None,
    *,
    authorize_connection_scope: Callable[[UUID | None], Awaitable[None]] | None = None,
    updated_by: str | None = None,
    can_repair_webhook: bool = False,
) -> GitAppSetupResponse:
    claims = _decode_state(state, user_id, scope, "oauth")
    if not await consume_nonce(claims["nonce"], audience=STATE_AUDIENCE):
        raise fail("Authorization callback has already been used.", 409)
    setup_id = UUID(claims["setup_id"])
    row, payload = await _row(db, setup_id, user_id, scope, for_update=True)
    if payload["stage"] != "authorization":
        raise fail("GitHub setup changed. Refresh before continuing.", 409)
    if payload.get("replacing_credentials") and payload.get("purpose", "workspace") == "workspace":
        # A legacy registration has no consent to bind Workspace or grant writes.
        # Resume as an unbound draft in the setup owner's existing scope.
        if authorize_connection_scope is None:
            raise fail("GitHub connection authorization could not be confirmed.", 403)
        await authorize_connection_scope(scope)
        payload.update(purpose="solution", source_scope=str(scope) if scope else None,
                       allow_workspace_write=False, connect_installations=False, workflows=False)
    async with http_client() as client:
        try:
            response = await client.post("https://github.com/login/oauth/access_token", headers={"Accept": "application/json"}, data={
                "client_id": payload["app"]["client_id"], "client_secret": payload["app"]["client_secret"],
                "code": code, "redirect_uri": external_origin() + "/settings/github",
            })
        except httpx.HTTPError as exc:
            raise fail("GitHub authorization could not be confirmed. Authorize again to resume.", 502) from exc
    result = _json(response)
    if not response.is_success or not isinstance(result.get("access_token"), str):
        raise fail("GitHub authorization was denied. Authorize again to resume.", 403)
    redis = await get_shared_redis()
    remaining = int((datetime.fromisoformat(payload["expires_at"]) - datetime.now(timezone.utc)).total_seconds())
    if remaining <= 0:
        raise fail("GitHub authorization expired. Return to Settings to continue.", 410)
    await redis.setex(f"github:setup-user-token:{setup_id}", remaining,
                     _get_fernet().encrypt(result["access_token"].encode()).decode())
    if payload.pop("replacing_credentials", None):
        payload["restored_registration"] = True
    payload["stage"] = "installation"
    await _save(db, row, payload)
    return await refresh_installations(
        db, setup_id, user_id, scope,
        authorize_connection_scope=authorize_connection_scope,
        updated_by=updated_by, can_repair_webhook=can_repair_webhook,
    )


async def _pages(path: str, token: str, key: str) -> list[dict]:
    entries: list[dict] = []
    for page in range(1, 11):
        result = await _request("GET", path, token, params={"page": page, "per_page": 100})
        batch = result.get(key, [])
        entries.extend(batch)
        if len(batch) < 100:
            return entries
    raise fail("Too many GitHub results. Narrow App repository access before continuing.", 422)


async def _user_token(setup_id: UUID) -> str:
    redis = await get_shared_redis()
    encrypted = await redis.get(f"github:setup-user-token:{setup_id}")
    if not encrypted:
        raise fail("Authorize with GitHub again to continue setup.", 409)
    return _get_fernet().decrypt(encrypted.encode()).decode()


async def _visible_installations(setup_id: UUID, payload: dict) -> list[dict]:
    result = await _pages("/user/installations", await _user_token(setup_id), "installations")
    return _installation_accounts(result, payload["app"]["id"])


def _installation_accounts(result: list[dict], app_id: int) -> list[dict]:
    try:
        return [
            {"id": item["id"], "account": item["account"]["login"]}
            for item in result
            if item["app_id"] == app_id and not item.get("suspended_at")
        ]
    except (KeyError, TypeError) as exc:
        raise fail("GitHub returned incomplete installation details. Refresh installations to resume.", 502) from exc


def _connection_intent_scope(payload: dict) -> UUID | None:
    source_scope = payload.get("source_scope")
    try:
        return UUID(source_scope) if source_scope else None
    except (TypeError, ValueError) as exc:
        raise fail("GitHub setup has an invalid connection scope.", 409) from exc


async def _save_connection_intent_installations(
    db: AsyncSession,
    row: SystemConfig,
    setup_id: UUID,
    payload: dict,
    *,
    authorize_connection_scope: Callable[[UUID | None], Awaitable[None]] | None,
    updated_by: str | None,
    can_repair_webhook: bool = False,
) -> GitAppSetupResponse | None:
    """Save consented installation-only sources and replace the draft with a receipt."""
    if not payload.get("connect_installations"):
        return None
    if authorize_connection_scope is None or updated_by is None:
        raise fail("GitHub connection authorization could not be confirmed.", 403)
    if payload.get("purpose") != "solution":
        raise fail("GitHub connection intent is only available for Solution sources.", 409)

    target_scope = _connection_intent_scope(payload)
    await authorize_connection_scope(target_scope)
    installations = payload.get("installations", [])
    if not isinstance(installations, list):
        raise fail("GitHub returned invalid installation details. Refresh installations to resume.", 502)
    if not installations:
        return None
    if payload.get("reuse_installation_id"):
        installations = [item for item in installations if item.get("id") == payload["reuse_installation_id"]]
        if len(installations) != 1:
            raise fail("GitHub did not authorize this installation. Check the account on GitHub.", 403)
    elif not (payload.get("registered_here") or payload.get("restored_registration")
              or payload.get("sync_installed_accounts")) and len(installations) != 1:
        # Imported registrations require one unambiguous installation choice.
        # Do not let a later refresh silently promote a different account.
        payload.pop("connect_installations", None)
        return None
    from shared.solution_git_sources import save_installation_source

    requires_write = bool(payload.get("allow_workspace_write"))
    sources: list[SolutionGitSource] = []
    for installation in installations:
        installation_id = _positive_int(installation.get("id")) if isinstance(installation, dict) else None
        account = installation.get("account") if isinstance(installation, dict) else None
        if installation_id is None or not isinstance(account, str) or not account:
            raise fail("GitHub returned incomplete installation details. Refresh installations to resume.", 502)
        await _verify_installation(payload, installation_id, requires_write)
        source_payload = {
            **payload,
            "installation_id": installation_id,
            "connection_name": account,
        }
        sources.append(await save_installation_source(db, source_payload, target_scope, updated_by))

    # Source writes and this non-secret receipt share the same database commit.
    if datetime.fromisoformat(payload["expires_at"]) <= datetime.now(timezone.utc):
        raise fail("GitHub authorization expired. Return to Settings to continue.", 410)
    if payload.get("repair_webhook"):
        if not can_repair_webhook or not payload.get("sync_installed_accounts"):
            raise fail("Authorize webhook recovery again as a platform administrator.", 403)
        await _repair_app_webhook(db, payload["app"], target_scope)
    primary = sources[0]
    receipt = {
        "stage": "connected", "saved_installation": True, "purpose": "solution",
        "expires_at": payload["expires_at"], "source_id": str(primary.id),
        "source_scope": str(target_scope) if target_scope else None,
        "installation_id": primary.installation_id,
    }
    await _save(db, row, receipt)
    await _clear_user_token(setup_id)
    return setup_response(setup_id, receipt)


async def refresh_installations(
    db: AsyncSession,
    setup_id: UUID,
    user_id: str,
    scope: UUID | None,
    *,
    authorize_connection_scope: Callable[[UUID | None], Awaitable[None]] | None = None,
    updated_by: str | None = None,
    can_repair_webhook: bool = False,
) -> GitAppSetupResponse:
    row, payload = await _row(db, setup_id, user_id, scope, for_update=True)
    if payload["stage"] == "connected":
        raise fail("This installation has already been saved.", 409)
    if payload["stage"] == "authorization":
        # Only a registration created by this caller may enumerate App-level
        # metadata. Reusing a scoped source never exposes other installations.
        if payload.get("registered_here"):
            entries = await _pages("/app/installations", app_jwt(payload["app"]), "installations")
            payload["installations"] = _installation_accounts(entries, payload["app"]["id"])
        return setup_response(setup_id, payload)
    payload["installations"] = await _visible_installations(setup_id, payload)
    payload.pop("repositories", None)
    payload["stage"] = "repository" if payload["installations"] else "installation"
    connected = await _save_connection_intent_installations(
        db, row, setup_id, payload,
        authorize_connection_scope=authorize_connection_scope,
        updated_by=updated_by, can_repair_webhook=can_repair_webhook,
    )
    if connected is not None:
        return connected
    await _save(db, row, payload)
    return setup_response(setup_id, payload)


async def _verify_installation(payload: dict, installation_id: int, requires_write: bool) -> bool:
    if installation_id not in {item["id"] for item in payload["installations"]}:
        raise fail("This installation is not accessible to the authorizing user.", 403)
    installation = await _request("GET", f"/app/installations/{installation_id}", app_jwt(payload["app"]))
    contents = installation["permissions"].get("contents")
    allowed = {"write"} if requires_write else {"read", "write"}
    if installation.get("suspended_at") or contents not in allowed:
        raise fail("The installation does not grant the required Contents access.", 403)
    return contents == "write"


async def save_installation(
    db: AsyncSession, body: GitAppConnectionRequest, user_id: str, scope: UUID | None, updated_by: str,
) -> SolutionGitSource:
    """Consume a live, user-owned draft. Never promote its cached repository list."""
    from shared.solution_git_sources import _public, load_source, save_installation_source

    row, payload = await _row(db, body.setup_id, user_id, scope, for_update=True)
    if payload.get("stage") == "connected" and payload.get("saved_installation"):
        if payload.get("installation_id") != body.installation_id or payload.get("source_scope") != (
            str(body.organization_id) if body.organization_id else None
        ):
            raise fail("This setup already saved a different connection.", 409)
        source_row, source = await load_source(db, UUID(payload["source_id"]), body.organization_id)
        return _public(source_row, source)
    if payload.get("stage") != "repository" or payload.get("connection_source_id"):
        raise fail("Authorize the App and choose an installation before saving.", 409)
    if body.allow_workspace_write and body.organization_id != scope:
        raise fail("Workspace Sync requires a connection in the current organization.", 403)
    if payload.get("purpose", "workspace") == "solution":
        if payload.get("source_scope") != (str(body.organization_id) if body.organization_id else None):
            raise fail("Choose the organization used for this setup.", 403)
        if body.allow_workspace_write and not payload.get("allow_workspace_write"):
            raise fail("Workspace write access was not approved for this setup.", 403)
    if not all(payload.get("app", {}).get(key) for key in ("id", "name", "private_key", "client_id", "client_secret")):
        raise fail("This App setup is incomplete. Resume registration before saving.", 409)
    payload["installations"] = await _visible_installations(body.setup_id, payload)
    await _verify_installation(payload, body.installation_id, body.allow_workspace_write)
    if datetime.fromisoformat(payload["expires_at"]) <= datetime.now(timezone.utc):
        raise fail("GitHub authorization expired. Return to Settings to continue.", 410)
    payload.update(installation_id=body.installation_id, connection_name=body.name,
                   allow_workspace_write=body.allow_workspace_write)
    source = await save_installation_source(db, payload, body.organization_id, updated_by)
    # Commit a non-secret receipt with the new connection. A repeated submit
    # can return its ID but cannot provision another scope or installation.
    await _save(db, row, {
        "stage": "connected", "saved_installation": True, "purpose": payload.get("purpose", "workspace"),
        "expires_at": payload["expires_at"], "source_id": str(source.id),
        "source_scope": str(body.organization_id) if body.organization_id else None,
        "installation_id": body.installation_id,
    })
    await _clear_user_token(body.setup_id)
    return source


async def setup_repositories(db: AsyncSession, setup_id: UUID, installation_id: int, user_id: str, scope: UUID | None) -> GitAppSetupResponse:
    await refresh_installations(db, setup_id, user_id, scope)
    row, payload = await _row(db, setup_id, user_id, scope, for_update=True)
    if payload["stage"] != "repository":
        raise fail("GitHub setup changed. Refresh before continuing.", 409)
    requires_write = payload.get("purpose", "workspace") == "workspace" or bool(payload.get("allow_workspace_write"))
    can_write = await _verify_installation(payload, installation_id, requires_write)
    repos = await _pages(f"/user/installations/{installation_id}/repositories", await _user_token(setup_id), "repositories")
    payload.update(installation_id=installation_id, can_write=can_write,
                   repositories=[{key: repo[key] for key in ("id", "full_name", "private", "default_branch")} for repo in repos])
    await _save(db, row, payload)
    return setup_response(setup_id, payload)


async def selected_config(db: AsyncSession, setup_id: UUID, installation_id: int, repository_id: int, user_id: str, scope: UUID | None) -> GitHubConfig:
    await setup_repositories(db, setup_id, installation_id, user_id, scope)
    row, payload = await _row(db, setup_id, user_id, scope, for_update=True)
    if payload["stage"] != "repository":
        raise fail("GitHub setup changed. Refresh before continuing.", 409)
    repository = next((repo for repo in payload["repositories"] if repo["id"] == repository_id), None)
    if repository is None:
        raise fail("This repository is not accessible to the authorizing user.", 403)
    if payload.get("purpose", "workspace") == "workspace":
        _check_connected_repository(await get_github_config(db, scope), "https://github.com/" + repository["full_name"])
    payload.update(repository=repository, stage="ready")
    await _save(db, row, payload)
    config = _selected_config(setup_id, payload, user_id, scope)
    await GitAppCredentials(db, config, contents="read" if payload.get("purpose") == "solution" else "write").get_token()
    return config


def _selected_config(setup_id: UUID, payload: dict, user_id: str, scope: UUID | None) -> GitHubConfig:
    repository = payload["repository"]
    return GitHubConfig(repo_url="https://github.com/" + repository["full_name"], token=None, branch=repository["default_branch"], status="pending",
                         auth_kind="app", generation=str(setup_id), app={**payload["app"], "installation_id": payload["installation_id"],
                         "repository_id": repository["id"], "workflows": payload["workflows"]}, setup_id=setup_id, setup_user_id=str(user_id), scope=scope)


async def pending_config(db: AsyncSession, setup_id: UUID, user_id: str, scope: UUID | None, *, executing: bool = False) -> GitHubConfig:
    """Resolve a verified setup; only admitted PlatformJobs use ``executing``."""
    _, payload = await _row(db, setup_id, user_id, scope, expired_ok=executing)
    if payload.get("purpose", "workspace") != "workspace":
        raise fail("This setup is for Solution repositories.", 409)
    if payload["stage"] != "ready":
        raise fail("Select and verify a repository before connecting.", 409)
    # Selection already verified the user's access. Queued work must use the
    # installation binding, independently of the temporary OAuth user token.
    config = _selected_config(setup_id, payload, user_id, scope)
    config.setup_executing = executing
    await GitAppCredentials(db, config).get_token()
    return config


def _check_connected_repository(current: GitHubConfig | None, repository_url: str | None) -> None:
    if current and current.repo_url and current.repo_url.removesuffix(".git").rstrip("/") != repository_url:
        raise fail("Select the connected repository to migrate authentication, or disconnect before changing repositories.", 409)


async def select_repository(db: AsyncSession, setup_id: UUID, installation_id: int, repository_id: int, user_id: str, scope: UUID | None, updated_by: str, name: str | None = None) -> GitAppSetupResponse:
    _, previous = await _row(db, setup_id, user_id, scope)
    if previous.get("saved_installation"):
        raise fail("This installation has already been saved. Manage repositories on the connection.", 409)
    if previous.get("purpose") == "solution" and previous["stage"] == "connected":
        if previous["installation_id"] != installation_id or previous["repository"]["id"] != repository_id:
            raise fail("This setup has already saved a different Solution repository.", 409)
        return setup_response(setup_id, previous)
    candidate = await selected_config(db, setup_id, installation_id, repository_id, user_id, scope)
    row, payload = await _row(db, setup_id, user_id, scope)
    if payload.get("purpose") == "solution":
        from shared.solution_git_sources import save_verified_source
        target_scope = UUID(payload["source_scope"]) if payload.get("source_scope") else None
        if name is not None:
            payload["connection_name"] = name
        source = await save_verified_source(db, payload, target_scope, updated_by)
        payload.update(source_id=str(source.id), stage="connected")
        _strip_app_secrets(payload)
        await _save(db, row, payload)
        redis = await get_shared_redis()
        await redis.delete(f"github:setup-user-token:{setup_id}")
        return setup_response(setup_id, payload)
    current = await get_github_config(db, scope)
    if current and current.repo_url:
        _check_connected_repository(current, candidate.repo_url)
        from src.services.github_api import GitHubAPIClient
        assert candidate.repo_url is not None
        client = GitHubAPIClient(token_provider=GitAppCredentials(db, candidate).get_token, installation_auth=True)
        await client.list_branches(candidate.repo_url.removeprefix("https://github.com/"))
        # Credential migration preserves the existing workspace and Git history.
        await activate(db, candidate, current.branch, updated_by)
    return await get_setup(db, setup_id, user_id, scope)


async def activate(db: AsyncSession, config: GitHubConfig, branch: str, updated_by: str) -> None:
    assert config.setup_id is not None
    row, payload = await _row(db, config.setup_id, config.setup_user_id or "", config.scope, expired_ok=config.setup_executing)
    await lock_github_config(db, config.scope)
    if payload.get("connection_source_id"):
        await GitAppCredentials(db, config)._current()
    current = await get_github_config(db, config.scope)
    if (current.generation if current else None) != payload["prior_generation"]:
        raise fail("The GitHub connection changed during setup. Review it before connecting.", 409)
    _check_connected_repository(current, config.repo_url)
    from src.services.github_config import save_app_github_config
    await save_app_github_config(db, config, branch, updated_by, commit=False)
    payload["stage"] = "connected"
    _strip_app_secrets(payload)
    await _save(db, row, payload)
    redis = await get_shared_redis()
    await redis.delete(f"github:setup-user-token:{config.setup_id}")


class GitAppCredentials:
    def __init__(self, db: AsyncSession, config: GitHubConfig, *, contents: str = "write"):
        self.contents = contents
        self.db, self.config = db, config

    async def _current(self) -> None:
        if self.config.setup_id:
            _, payload = await _row(self.db, self.config.setup_id, self.config.setup_user_id or "", self.config.scope, expired_ok=self.config.setup_executing)
            if payload["stage"] != "ready" or payload["repository"]["id"] != self.config.app["repository_id"]:
                raise fail("The pending GitHub connection changed.", 409)
            if payload.get("connection_source_id"):
                from shared.solution_git_sources import load_source

                source_scope = UUID(payload["connection_source_scope"]) if payload.get("connection_source_scope") else None
                _, source = await load_source(self.db, UUID(payload["connection_source_id"]), source_scope)
                if source.get("generation") != payload.get("connection_source_generation") or not source.get("can_write"):
                    raise fail("The saved GitHub connection changed. Create a new Workspace setup.", 409)
            if payload.get("purpose", "workspace") == "workspace":
                current = await get_github_config(self.db, self.config.scope)
                if (current.generation if current else None) != payload["prior_generation"]:
                    raise fail("The GitHub connection changed during setup.", 409)
                _check_connected_repository(current, self.config.repo_url)
        else:
            current = await get_github_config(self.db, self.config.scope)
            if not current or current.generation != self.config.generation or current.auth_kind != "app":
                raise fail("The GitHub connection changed. Retry with the current connection.", 409)

    async def get_token(self) -> str:
        await self._current()
        app = self.config.app
        identity = f"{self.config.generation}:{app['installation_id']}:{app['repository_id']}:{self.contents}:{app.get('workflows', False)}"
        cache_key = "github:git-token:" + hashlib.sha256(identity.encode()).hexdigest()
        cooldown_key = f"github:git-cooldown:{app['id']}:{app['installation_id']}"
        redis = await get_shared_redis()
        async with redis.lock(cache_key + ":lock", timeout=45, blocking_timeout=5):
            await self._current()
            if await redis.get(cooldown_key):
                raise fail("GitHub installation is rate limited. Wait before retrying.", 429)
            cached = await redis.get(cache_key)
            if cached:
                return _get_fernet().decrypt(cached.encode()).decode()
            permissions = {"contents": self.contents}
            if self.contents == "write" and app.get("workflows"):
                permissions["workflows"] = "write"
            try:
                result = await _request("POST", f"/app/installations/{app['installation_id']}/access_tokens", app_jwt(app),
                                        data={"repository_ids": [app["repository_id"]], "permissions": permissions})
            except HTTPException as exc:
                if exc.status_code == 429:
                    await redis.setex(cooldown_key, int((exc.headers or {}).get("Retry-After", "60")), "1")
                raise
            ttl = int((datetime.fromisoformat(result["expires_at"].replace("Z", "+00:00")) - datetime.now(timezone.utc)).total_seconds()) - 300
            if ttl <= 0:
                raise fail("GitHub returned a token too close to expiry.", 502)
            await self._current()
            await redis.setex(cache_key, ttl, _get_fernet().encrypt(result["token"].encode()).decode())
            return result["token"]


def credential_provider(db: AsyncSession, config: GitHubConfig):
    if config.auth_kind == "app":
        return GitAppCredentials(db, config).get_token

    async def personal_token() -> str:
        current = await get_github_config(db, config.scope)
        if not current or current.auth_kind != "pat" or current.generation != config.generation or not current.token:
            raise fail("The GitHub connection changed. Retry with the current connection.", 409)
        return current.token

    return personal_token
