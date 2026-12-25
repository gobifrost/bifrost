"""Deny-by-default HTTP capability policy for typed embed sessions."""

import logging
import re
from typing import Any

from fastapi import Request, Response
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from src.core.security import decode_token
from shared.auth_cookies import read_access_cookie

logger = logging.getLogger(__name__)

_COMMON_RULES = {
    ("GET", "/auth/status"),
    ("GET", "/api/branding"),
    ("GET", "/health"),
}

_APP_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("GET", re.compile(r"^/api/applications/[^/]+$")),
    ("GET", re.compile(r"^/api/applications/[^/]+/render$")),
    ("GET", re.compile(r"^/api/applications/[^/]+/files(?:/.*)?$")),
    ("GET", re.compile(r"^/api/applications/[^/]+/dependencies$")),
    ("POST", re.compile(r"^/api/workflows/execute$")),
    ("GET", re.compile(r"^/api/executions/[0-9a-f-]{36}(?:/.*)?$")),
)

_FORM_RUNTIME_RE = re.compile(
    r"^/api/forms/(?P<form_id>[0-9a-f-]{36})/"
    r"(?P<action>runtime|startup|upload|submissions|captcha/challenge|fields/[^/]+/options)$"
)
_FORM_METHODS = {
    "runtime": "GET",
    "startup": "POST",
    "upload": "POST",
    "submissions": "POST",
    "captcha/challenge": "POST",
}
_EXECUTION_PATH_RE = re.compile(r"^/api/executions/([0-9a-f-]{36})")
_MAX_FORM_SESSION_BODY_BYTES = 512 * 1024


def _get_embed_payload(request: Request) -> dict[str, Any] | None:
    """Decode an embed JWT from every credential location accepted by auth."""

    token = None
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:]
    elif "access_token" in request.cookies:
        token = read_access_cookie(request.cookies)
    elif "embed_token" in request.cookies:
        token = request.cookies["embed_token"]

    if not token:
        return None

    payload = decode_token(token, expected_type="access")
    if payload is None or payload.get("embed") is not True:
        return None
    return payload


def _matches_rules(
    method: str,
    path: str,
    rules: tuple[tuple[str, re.Pattern[str]], ...],
) -> bool:
    return any(rule_method == method and pattern.fullmatch(path) for rule_method, pattern in rules)


def embed_request_allowed(method: str, path: str, payload: dict[str, Any]) -> bool:
    """Return whether a typed embed claim authorizes this HTTP request."""

    method = method.upper()
    if (method, path) in _COMMON_RULES:
        return True

    embed_kind = payload.get("embed_kind")
    if embed_kind == "app":
        return _matches_rules(method, path, _APP_RULES)
    if embed_kind != "form":
        return False

    if payload.get("grant") == "hmac" and _EXECUTION_PATH_RE.fullmatch(path):
        return method == "GET"

    match = _FORM_RUNTIME_RE.fullmatch(path)
    if match is None or match.group("form_id") != payload.get("form_id"):
        return False

    action = match.group("action")
    if action == "captcha/challenge" and payload.get("grant") != "public":
        return False
    expected_method = (
        "POST" if action.startswith("fields/") else _FORM_METHODS.get(action)
    )
    return method == expected_method


async def register_embed_execution(jti: str, execution_id: str) -> None:
    """Link an embed session (jti) to an execution it created.

    Writes the same Redis key this middleware checks on
    ``GET /api/executions/{id}...`` and the WebSocket execution subscription,
    so an embed session can read back the executions it started. Shared by
    every embed-authorized execution entry point (form submission, app
    workflow-execute) to avoid each one re-deriving the key.
    """
    from src.core.cache.keys import TTL_EMBED_EXECUTION, embed_execution_key
    from src.core.cache.redis_client import get_redis

    async with get_redis() as redis:
        await redis.setex(
            embed_execution_key(jti, execution_id),
            TTL_EMBED_EXECUTION,
            "1",
        )


async def embed_session_owns_execution(jti: str, execution_id: str) -> bool:
    """Return whether this embed session created this exact execution.

    The mapping is server-owned and short lived. It is a capability binding,
    not a substitute for the resource's persisted organization check.
    """
    from src.core.cache.keys import embed_execution_key
    from src.core.cache.redis_client import get_redis

    async with get_redis() as redis:
        return bool(await redis.exists(embed_execution_key(jti, execution_id)))


class EmbedScopeMiddleware:
    """Apply the typed embed capability policy before router authorization.

    Plain ASGI: ``BaseHTTPMiddleware`` would run every request in a second
    task and copy its response through a memory stream.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            refusal = await self._refusal(Request(scope))
            if refusal is not None:
                await refusal(scope, receive, send)
                return
        await self.app(scope, receive, send)

    async def _refusal(self, request: Request) -> Response | None:
        """The response that refuses an embed session's request, if any."""
        payload = _get_embed_payload(request)
        if payload is None:
            return None

        if not embed_request_allowed(request.method, request.url.path, payload):
            logger.warning(
                "Embed token denied access to %s %s",
                request.method,
                request.url.path,
            )
            return JSONResponse(
                status_code=403,
                content={"detail": "Embed tokens cannot access this endpoint"},
            )

        if payload.get("embed_kind") == "form" and request.method == "POST":
            content_length = request.headers.get("content-length")
            if (
                content_length is not None
                and content_length.isdigit()
                and int(content_length) > _MAX_FORM_SESSION_BODY_BYTES
            ):
                return JSONResponse(
                    status_code=413,
                    content={"detail": "Form request is too large"},
                )

        match = _EXECUTION_PATH_RE.match(request.url.path)
        if match:
            execution_id = match.group(1)
            jti = payload.get("jti")
            if not jti:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Embed token missing session identifier"},
                )

            if not await embed_session_owns_execution(jti, execution_id):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Access denied to this execution"},
                )

        return None
