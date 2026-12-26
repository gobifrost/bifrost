"""
CSRF Protection Middleware

Provides Cross-Site Request Forgery protection for cookie-based authentication.
Uses the double-submit cookie pattern where:
1. A CSRF token is stored in a non-httpOnly cookie (JS readable)
2. The same token must be sent in the X-CSRF-Token header
3. Both values must match for the request to proceed

Note: Bearer token authentication (Authorization header) does NOT require
CSRF protection since the token is not automatically included by browsers.
"""

import hmac
import logging

from fastapi import Request, Response, status
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from shared.auth_cookies import read_access_cookie
from shared.browser_impersonation import IMPERSONATION_COOKIE_NAME
from src.core.auth import bearer_scheme, select_http_auth_token
from src.core.client_address import client_address
from src.core.security import validate_csrf_token

logger = logging.getLogger(__name__)

# Methods that require CSRF protection
UNSAFE_METHODS = {"POST", "PUT", "DELETE", "PATCH"}

# Endpoints exempt from CSRF (auth endpoints that set cookies)
# Note: Auth routes use /auth prefix (no /api prefix)
CSRF_EXEMPT_PATHS = {
    "/auth/login",
    "/auth/magic-link/redeem",  # Strict Origin and one-use proof.
    "/auth/magic-link/presentation",  # Read-only, with strict Origin checking.

    "/auth/register",
    "/auth/refresh",
    "/auth/app-frame-signin/exchange",  # Explicit one-use proof in request body.
    "/auth/app-frame-signin/refresh",  # Explicit refresh credential in request body.
    "/auth/oauth/callback",
    "/auth/mfa/login",
    "/auth/mfa/login/setup",
    "/auth/mfa/login/verify",
    "/auth/passkeys/authenticate/options",
    "/auth/passkeys/authenticate/verify",
    "/auth/setup/passkey/options",  # First-time passkey setup (no auth)
    "/auth/setup/passkey/verify",  # First-time passkey setup (no auth)
    "/auth/register-from-invite",  # Invite-based registration (token-gated, no cookies yet)
    "/auth/device/code",  # Device flow: request code (no auth)
    "/auth/device/token",  # Device flow: exchange code for token (no auth)
    "/health",
    "/ready",
    "/",
    # MCP OAuth endpoints (called by external MCP clients)
    "/authorize",
    "/token",
    "/register",
    "/mcp/callback",
}

# Path prefixes that are exempt from CSRF (public webhook endpoints)
CSRF_EXEMPT_PREFIXES = (
    "/api/hooks/",  # Webhook receiver - called by external services, no auth
    "/api/endpoints/",  # API key auth - called with X-Bifrost-Key header
    "/api/scim/",  # SCIM provisioning - bearer token from an identity provider
    "/embed/",  # Embed entry points - HMAC-verified, no cookie auth
)


class CSRFMiddleware:
    """
    CSRF protection middleware for cookie-based authentication.

    Only enforces CSRF for requests that:
    1. Use an unsafe HTTP method (POST, PUT, DELETE, PATCH)
    2. Select a browser access or impersonation cookie as their credential,
       without presenting that same credential as a bearer
    3. Are NOT exempt paths (login, register, etc.)

    This allows API clients using Bearer tokens to work without CSRF,
    while protecting browser sessions that use cookies.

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
        """The 403 for a request that needs a CSRF proof and lacks it."""

        # Only check unsafe methods
        if request.method not in UNSAFE_METHODS:
            return None

        # Check if path is exempt
        path = request.url.path
        if path in CSRF_EXEMPT_PATHS:
            return None

        # Check if path matches an exempt prefix
        if path.startswith(CSRF_EXEMPT_PREFIXES):
            return None

        # No cookie, no ambient authority: SDK and API clients send none.
        if "cookie" not in request.headers:
            return None

        # Match the authentication dependency's parser and precedence. An
        # impersonation marker can override an ordinary bearer credential;
        # an embed cookie cannot override an access cookie.
        credentials = await bearer_scheme(request)
        bearer = credentials.credentials if credentials else None
        selected = select_http_auth_token(request, bearer)
        marker = request.cookies.get(IMPERSONATION_COOKIE_NAME)
        access_cookie = read_access_cookie(request.cookies)
        # A bearer that itself presents the marker is not ambient cookie
        # authority: a cross-site page cannot set Authorization. App SDKs send
        # the impersonation token as their bearer on same-origin requests, so
        # the browser attaches the marker cookie with the same value.
        bearer_presents_marker = (
            marker is not None
            and bearer is not None
            and hmac.compare_digest(bearer.encode(), marker.encode())
        )
        uses_browser_cookie = bool(selected) and (
            (bool(marker) and selected == marker and not bearer_presents_marker)
            or (selected != bearer and selected == access_cookie)
        )

        if uses_browser_cookie:
            csrf_cookie = request.cookies.get("csrf_token")
            csrf_header = request.headers.get("X-CSRF-Token")

            if not csrf_cookie or not csrf_header:
                logger.warning(
                    f"CSRF token missing for {request.method} {path}",
                    extra={
                        "has_cookie": bool(csrf_cookie),
                        "has_header": bool(csrf_header),
                        "client_ip": client_address(request),
                    },
                )
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "CSRF token missing"},
                )

            if not validate_csrf_token(csrf_cookie, csrf_header):
                logger.warning(
                    f"CSRF token mismatch for {request.method} {path}",
                    extra={
                        "client_ip": client_address(request),
                    },
                )
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "CSRF token mismatch"},
                )

        return None
