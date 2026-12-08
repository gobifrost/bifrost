"""
OAuth SSO Router

Provides endpoints for OAuth/SSO authentication:
- Get available providers
- Initialize OAuth flow
- Handle OAuth callback
- Link/unlink OAuth accounts
"""

import json
import logging
import secrets
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel

from src.core.cache import get_shared_redis
from src.core.cache.keys import (
    oauth_state_key,
    TTL_OAUTH_STATE,
)
from src.core.log_safety import log_safe, log_safe_exception
from src.core.auth import CurrentActiveUser, get_current_user_from_db
from src.core.db_deps import DbSession
from src.models import User
from src.config import get_settings
from src.services.events.builtins import emit_user_signed_in
from src.services.oauth_sso import InvalidSSOTokenResponse, OAuthError, OAuthService
from src.services.user_provisioning import ensure_user_provisioned
from shared.auth_cookies import set_auth_cookies
from shared.human_sessions import issue_human_session
from shared.identities import refuse_identity_sign_in

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth/oauth", tags=["oauth"])

# Bumped when the Redis state payload changes shape. v2 added the OIDC nonce.
OAUTH_STATE_VERSION = 2

_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin(value: str) -> tuple[str, str, int] | None:
    """Return a canonical ``(scheme, host, port)`` origin, or None.

    Canonicalising the origin means a configured ``https://Example.com`` also
    matches the browser's ``https://example.com:443`` while still refusing a
    different host, scheme or port. Malformed input returns None instead of
    raising.
    """
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return None

    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        scheme not in _DEFAULT_PORTS
        or not host
        or parsed.username is not None
        or parsed.password is not None
    ):
        return None
    return scheme, host, port if port is not None else _DEFAULT_PORTS[scheme]


def _invalid_redirect_uri() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Invalid OAuth redirect URI",
    )


def _validate_redirect_uri(request: Request, provider: str, redirect_uri: str) -> None:
    """Allow only this provider's frontend callback on a trusted origin."""
    try:
        parsed = urlsplit(redirect_uri)
        # Validating the port here turns malformed authorities into a 400
        # instead of an uncaught ValueError.
        parsed.port
    except ValueError as exc:
        raise _invalid_redirect_uri() from exc

    if (
        parsed.scheme.lower() not in _DEFAULT_PORTS
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path != f"/auth/callback/{provider}"
    ):
        raise _invalid_redirect_uri()

    requested = _origin(redirect_uri)
    if requested is None:
        raise _invalid_redirect_uri()

    configured = get_settings().public_url.strip()
    public = _origin(configured) if configured else None
    request_origin = _origin(str(request.url))
    request_host = (request.url.hostname or "").lower()
    request_is_loopback = request_host in _LOOPBACK_HOSTS

    trusted: set[tuple[str, str, int]] = set()
    if configured:
        # A configured deployment origin is authoritative. If it is malformed,
        # fail closed rather than trusting an attacker-controlled Host header.
        if public is not None:
            trusted.add(public)
            if (
                public[1] in _LOOPBACK_HOSTS
                and request_is_loopback
                and request_origin is not None
            ):
                # Local deployments may reach the API on a different loopback
                # origin (for example the Vite dev server) than PUBLIC_URL.
                trusted.add(request_origin)
    elif request_is_loopback and request_origin is not None:
        # With no deployment origin configured, only a loopback request
        # origin is trusted so local development works without accepting an
        # arbitrary Host header.
        trusted.add(request_origin)

    if requested not in trusted:
        raise _invalid_redirect_uri()


async def _save_microsoft_profile_photo(
    oauth_service: OAuthService,
    user: User,
    provider: str,
    access_token: str,
) -> None:
    """Store an Entra profile photo without letting photo errors fail login."""
    if provider != "microsoft":
        return
    try:
        await oauth_service.apply_microsoft_profile_photo(user, access_token)
    except Exception:
        logger.warning("Microsoft profile photo was not saved", exc_info=True)


# =============================================================================
# Request/Response Models
# =============================================================================

class OAuthProviderInfo(BaseModel):
    """OAuth provider information."""
    name: str
    display_name: str
    icon: str | None = None


class OAuthProvidersResponse(BaseModel):
    """Available OAuth providers."""
    providers: list[OAuthProviderInfo]


class OAuthInitResponse(BaseModel):
    """OAuth initialization response."""
    authorization_url: str
    state: str


class OAuthCallbackRequest(BaseModel):
    """OAuth callback request (for when frontend handles callback)."""
    provider: str
    code: str
    state: str
    # Note: code_verifier is no longer sent by frontend - it's stored server-side in Redis


class OAuthTokenResponse(BaseModel):
    """OAuth login token response."""
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class LinkedAccountResponse(BaseModel):
    """Linked OAuth account info."""
    provider: str
    provider_email: str
    linked_at: str
    last_used_at: str | None = None


class LinkedAccountsResponse(BaseModel):
    """List of linked OAuth accounts."""
    accounts: list[LinkedAccountResponse]


# Provider display names and icons
PROVIDER_INFO = {
    "microsoft": {"display_name": "Microsoft", "icon": "microsoft"},
    "google": {"display_name": "Google", "icon": "google"},
    "oidc": {"display_name": "SSO", "icon": "key"},
}


# =============================================================================
# Endpoints
# =============================================================================

@router.get("/providers", response_model=OAuthProvidersResponse)
async def get_oauth_providers(db: DbSession) -> OAuthProvidersResponse:
    """
    Get available OAuth providers.

    Returns list of configured OAuth providers that can be used for login.

    Returns:
        List of available OAuth providers with display info
    """
    oauth_service = OAuthService(db)
    available = await oauth_service.get_available_providers()

    providers = []
    for name in available:
        info = PROVIDER_INFO.get(name, {"display_name": name.title(), "icon": None})
        providers.append(OAuthProviderInfo(
            name=name,
            display_name=info.get("display_name") or name.title(),
            icon=info.get("icon"),
        ))

    return OAuthProvidersResponse(providers=providers)


@router.get("/init/{provider}", response_model=OAuthInitResponse)
async def init_oauth(
    provider: str,
    request: Request,
    db: DbSession,
    redirect_uri: str = Query(..., description="Frontend callback URL"),
) -> OAuthInitResponse:
    """
    Initialize OAuth login flow.

    Generates authorization URL with PKCE challenge for secure OAuth flow.
    The PKCE code_verifier is stored server-side in Redis, bound to the state.

    Args:
        provider: OAuth provider name (microsoft, google, oidc)
        redirect_uri: Frontend callback URL

    Returns:
        Authorization URL and state for CSRF protection

    Security:
        - State is used for CSRF protection
        - PKCE verifier is stored server-side (never sent to client)
        - State can only be used once and expires after 10 minutes
    """
    _validate_redirect_uri(request, provider, redirect_uri)
    oauth_service = OAuthService(db)

    try:
        # Generate PKCE values, state and the OIDC nonce
        code_verifier = OAuthService.generate_code_verifier()
        state = OAuthService.generate_state()
        nonce = secrets.token_urlsafe(32)

        authorization_url = await oauth_service.get_authorization_url(
            provider=provider,
            redirect_uri=redirect_uri,
            state=state,
            code_verifier=code_verifier,
            nonce=nonce,
        )

        # Store state -> {code_verifier, redirect_uri, nonce} in Redis
        # (server-side PKCE). This prevents the client from ever seeing the
        # verifier and ensures we use the same redirect_uri in the callback
        # that was used in the init. The nonce is single-use with the state.
        r = await get_shared_redis()
        state_data = json.dumps({
            "version": OAUTH_STATE_VERSION,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
            "nonce": nonce,
        })
        await r.setex(
            oauth_state_key(state),
            TTL_OAUTH_STATE,
            state_data,
        )

        logger.info(
            f"OAuth flow initiated for provider: {log_safe(provider)}",
            extra={"provider": log_safe(provider), "state": log_safe(state[:8]) + "..."}
        )

        return OAuthInitResponse(
            authorization_url=authorization_url,
            state=state,
        )

    except OAuthError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@router.post("/callback", response_model=OAuthTokenResponse)
async def oauth_callback(
    callback_data: OAuthCallbackRequest,
    request: Request,
    response: Response,
    db: DbSession,
) -> OAuthTokenResponse:
    """
    Complete OAuth login flow.

    Called by frontend after receiving callback from OAuth provider.
    Validates state, retrieves PKCE verifier from Redis, exchanges code for tokens.

    OAuth users bypass MFA - the OAuth provider is trusted for authentication.
    (This can be changed via oauth_require_mfa config option.)

    Sets HttpOnly cookies for browser clients in addition to returning tokens in
    the response body. This provides defense-in-depth: browser clients get XSS
    protection from HttpOnly cookies, while API clients can use the response body.

    Args:
        callback_data: OAuth callback data with code and state
        response: FastAPI response for setting cookies

    Returns:
        JWT access and refresh tokens (also sets cookies)

    Raises:
        HTTPException: If OAuth flow fails or user cannot be provisioned

    Security:
        - State is validated against Redis (CSRF protection)
        - PKCE verifier is retrieved from Redis (never sent by client)
        - State is single-use (deleted after retrieval)
    """
    oauth_service = OAuthService(db)

    # Validate state and retrieve PKCE verifier + redirect_uri from Redis.
    # GETDEL keeps the state single-use atomically.
    r = await get_shared_redis()
    state_key = oauth_state_key(callback_data.state)
    state_data_raw = await r.getdel(state_key)

    if not state_data_raw:
        logger.warning(
            "OAuth callback with invalid or expired state",
            extra={"state": log_safe(callback_data.state[:8]) + "..." if callback_data.state else "none"}
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid or expired OAuth state",
        )

    if isinstance(state_data_raw, bytes):
        state_data_raw = state_data_raw.decode("utf-8")

    try:
        state_data = json.loads(state_data_raw)
    except json.JSONDecodeError as e:
        log_safe_exception(logger, f"Invalid OAuth state data format: {log_safe(e)}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid OAuth state data",
        )

    code_verifier = state_data.get("code_verifier")
    redirect_uri = state_data.get("redirect_uri")
    nonce = state_data.get("nonce")
    if not code_verifier or not redirect_uri:
        logger.error("OAuth state data is missing code_verifier or redirect_uri")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid OAuth state data",
        )
    if state_data.get("version") != OAUTH_STATE_VERSION or not isinstance(nonce, str) or not nonce:
        # A state written before this deploy has no nonce/version. Rejecting it
        # is safer than continuing without nonce validation.
        logger.warning("OAuth state is missing the expected nonce/version")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Your sign-in session expired before it completed. Please try again.",
        )

    try:

        # Exchange code for tokens using server-side verifier, then verify the
        # id_token against the nonce stored with this state.
        tokens = await oauth_service.exchange_code_for_tokens(
            provider=callback_data.provider,
            code=callback_data.code,
            redirect_uri=redirect_uri,
            code_verifier=code_verifier,
            nonce=nonce,
        )

        # Get user info from provider
        user_info = await oauth_service.get_user_info(
            provider=callback_data.provider,
            tokens=tokens,
        )

    except InvalidSSOTokenResponse as e:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(e)) from e
    except OAuthError as e:
        log_safe_exception(logger, f"OAuth callback error: {log_safe(e)}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    # Check if user already has an OAuth account linked
    existing_user = await oauth_service.find_user_by_oauth(
        provider=user_info.provider,
        provider_user_id=user_info.provider_user_id,
    )

    if existing_user:
        # Existing OAuth user - update last login
        user = existing_user
        user.last_login = datetime.now(timezone.utc)
        user.is_registered = True
        user.is_verified = True

        # Update OAuth account
        await oauth_service.link_oauth_account(user, user_info, tokens)
        await _save_microsoft_profile_photo(
            oauth_service, user, callback_data.provider, tokens.access_token
        )
        await db.commit()

    else:
        # New user or linking new OAuth account. Existing mappings authenticate
        # by stable provider ID; email authority is only required to create one.
        try:
            trust_provider_email = False
            if user_info.provider == "oidc":
                config = await oauth_service.get_provider_config("oidc")
                trust_provider_email = config["trust_email_for_linking"]
            oauth_service.validate_email_for_linking(
                user_info, tokens, trust_provider_email=trust_provider_email
            )
        except OAuthError as e:
            log_safe_exception(logger, f"OAuth callback linking error: {log_safe(e)}")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(e),
            )

        try:
            result = await ensure_user_provisioned(
                db=db,
                email=user_info.email,
                name=user_info.name,
                created_via="sso_provisioning",
                provider=user_info.provider,
            )
            user = result.user

            # Link OAuth account to user
            await oauth_service.link_oauth_account(user, user_info, tokens)

            user.last_login = datetime.now(timezone.utc)
            user.is_registered = True
            user.is_verified = True
            await _save_microsoft_profile_photo(
                oauth_service, user, callback_data.provider, tokens.access_token
            )
            await db.commit()

        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=str(e),
            )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive",
        )
    refuse_identity_sign_in(user)

    session_tokens = await issue_human_session(user.id)
    await emit_user_signed_in(
        user,
        method="sso",
        provider=user_info.provider,
        id_token_claims=tokens.id_token_claims,
    )

    logger.info(
        f"OAuth login successful: {log_safe(user.email)}",
        extra={
            "user_id": str(user.id),
            "provider": log_safe(callback_data.provider),
            "oauth_user_id": log_safe(user_info.provider_user_id),
        }
    )

    # Set HttpOnly cookies for browser clients (XSS protection)
    # Also sets CSRF token cookie for subsequent requests
    set_auth_cookies(response, session_tokens.access_token, session_tokens.refresh_token)

    return OAuthTokenResponse(
        access_token=session_tokens.access_token,
        refresh_token=session_tokens.refresh_token,
    )


# =============================================================================
# Account Linking (for authenticated users)
# =============================================================================

@router.get("/accounts", response_model=LinkedAccountsResponse)
async def get_linked_accounts(
    current_user: CurrentActiveUser,
    db: DbSession,
) -> LinkedAccountsResponse:
    """
    Get OAuth accounts linked to current user.

    Returns:
        List of linked OAuth accounts
    """
    oauth_service = OAuthService(db)
    accounts = await oauth_service.get_user_oauth_accounts(current_user.user_id)

    return LinkedAccountsResponse(
        accounts=[
            LinkedAccountResponse(
                provider=acc.provider_id,
                provider_email=acc.email,
                linked_at=acc.created_at.isoformat(),
                last_used_at=acc.last_login.isoformat() if acc.last_login else None,
            )
            for acc in accounts
        ]
    )


@router.delete("/accounts/{provider}")
async def unlink_oauth_account(
    provider: str,
    current_user: CurrentActiveUser,
    db: DbSession,
) -> dict:
    """
    Unlink an OAuth account from current user.

    User must have password set or another OAuth account to unlink.

    Args:
        provider: OAuth provider to unlink

    Returns:
        Success message

    Raises:
        HTTPException: If account not found or user would be locked out
    """
    user = await get_current_user_from_db(current_user, db)
    oauth_service = OAuthService(db)

    # Check if user would be locked out
    accounts = await oauth_service.get_user_oauth_accounts(user.id)
    has_password = user.hashed_password is not None
    other_oauth = [a for a in accounts if a.provider_id != provider]

    if not has_password and not other_oauth:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot unlink: You need a password or another OAuth account to log in",
        )

    # Unlink account
    unlinked = await oauth_service.unlink_oauth_account(user.id, provider)
    if not unlinked:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No {provider} account linked",
        )

    await db.commit()

    logger.info(
        f"OAuth account unlinked: {log_safe(provider)}",
        extra={"user_id": str(user.id), "provider": log_safe(provider)}
    )

    return {"message": f"{provider.title()} account unlinked"}
