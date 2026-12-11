"""
Authentication Router

Provides endpoints for user authentication:
- Login (JWT token generation with user provisioning)
- Token refresh with rotation
- Token revocation (logout, revoke-all)
- Current user info

Key Features:
- First user login auto-promotes to PlatformAdmin
- Subsequent users auto-join organizations by email domain
- JWT tokens include is_superuser, org_id, and roles
- Refresh tokens use JTI for revocation support
"""

import logging
import secrets
from dataclasses import replace
from datetime import datetime, timezone
from typing import Annotated, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import OAuth2PasswordRequestForm
from pydantic import BaseModel, EmailStr
from sqlalchemy.ext.asyncio import AsyncSession

from shared.app_frame_signin import (
    consume_app_frame_signin_code,
    get_app_frame_signin_settings,
    issue_app_frame_signin_code,
    save_app_frame_signin_settings,
)
from shared.app_connections import decide_app_connection, preview_mcp_connection, require_browser_app_approver
from shared.models import (
    AppConnectionDecision, AppConnectionDetails, AppConnectionResult,
    AppFrameSigninCode, AppFrameSigninSettings,
    BrowserImpersonationTokenResponse, DeviceAuthorizeRequest,
)
from src.core.cache import get_shared_redis
from src.core.cache.keys import (
    device_code_key,
    device_user_code_index_key,
    TTL_DEVICE_CODE,
)
from src.models import (
    AuthStatusResponse,
    DeviceCodeResponse,
    DeviceTokenErrorResponse,
    DeviceTokenRequest,
    DeviceTokenResponse,
    OAuthProviderInfo,
)
from src.models.contracts.passkeys import (
    InvitePasskeyOptionsRequest,
    InvitePasskeyVerifyRequest,
    SetupPasskeyOptionsRequest,
    SetupPasskeyOptionsResponse,
    SetupPasskeyVerifyRequest,
    SetupPasskeyVerifyResponse,
)
from src.config import get_settings
from src.core.auth import CurrentActiveUser, get_original_human_user
from src.core.db_deps import DbSession
from src.core.log_safety import log_safe
from src.core.principal import UserPrincipal
from src.core.rate_limit import auth_limiter, device_token_limiter, mfa_limiter, get_client_ip
from src.services.audit import emit_audit
from src.services.events.builtins import (
    SignInMethod,
    emit_user_created,
    emit_user_signed_in,
)
from src.services.audit_context import ActorContext, current_actor
from src.services.oauth_config_service import (
    PASSWORD_SSO_ONLY_DETAIL,
    PASSKEY_SSO_ONLY_DETAIL,
    OAuthConfigService,
)
from shared.browser_impersonation import (
    BrowserImpersonationError,
    IMPERSONATION_COOKIE_NAME,
    IMPERSONATION_MARKER_MAX_AGE_SECONDS,
    create_browser_impersonation,
    decode_browser_impersonation_marker,
    is_browser_impersonation,
    revoke_browser_impersonation_marker,
    revoke_browser_impersonation,
)
from src.services.authorization.impersonation import RunAsError
from src.services.authorization.tokens import TokenSubjectUnavailable, redeem_run_refresh_token
from src.core.security import (
    create_mfa_token,
    decode_mfa_token,
    decode_token,
    get_password_hash,
    verify_password,
)
from src.repositories.users import UserRepository
from src.services.user_provisioning import ensure_user_provisioned
from shared.auth_cookies import (
    clear_auth_cookies, clear_frame_transport_cookies, set_auth_cookies,
    set_frame_transport_cookies, set_trusted_device_cookie, trusted_device_cookie_name,
)
from shared.human_sessions import (
    HumanSessionUnavailable,
    has_live_refresh_token_jti,
    issue_human_session,
    revoke_all_human_sessions,
    revoke_human_session,
    rotate_human_session,
)
from shared.identities import is_identity, refuse_identity_sign_in
from shared.magic_login import (
    MagicLoginUnavailable,
    get_magic_login_settings,
    is_magic_login_enabled,
    read_magic_login_presentation,
    redeem_magic_login,
    save_magic_login_settings,
)
from shared.models import (
    MagicLoginPresentation,
    MagicLoginRedeemRequest,
    MagicLoginRedeemResponse,
    MagicLoginSettings,
    MagicLoginSettingsUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])


def set_browser_impersonation_cookie(response: Response, token: str) -> None:
    """Set the opaque browser-wide impersonation marker."""
    response.set_cookie(
        key=IMPERSONATION_COOKIE_NAME,
        value=token,
        httponly=True,
        secure=get_settings().is_production,
        samesite="lax",
        # Deliberately longer than the signed token: expiry must fail closed
        # instead of revealing the ordinary administrator session.
        max_age=IMPERSONATION_MARKER_MAX_AGE_SECONDS,
        path="/",
    )


def clear_browser_impersonation_cookie(response: Response) -> None:
    """Clear an active, expired, or revoked impersonation marker."""
    response.delete_cookie(key=IMPERSONATION_COOKIE_NAME, path="/")


# =============================================================================
# Request/Response Models
# =============================================================================

class Token(BaseModel):
    """Token response model."""
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class MFARequiredResponse(BaseModel):
    """Response when MFA verification is required."""
    mfa_required: bool = True
    mfa_token: str
    available_methods: list[str]
    expires_in: int = 300  # 5 minutes


class MFASetupRequiredResponse(BaseModel):
    """Response when MFA enrollment is required."""
    mfa_setup_required: bool = True
    mfa_token: str
    expires_in: int = 300  # 5 minutes


class MFAVerifyRequest(BaseModel):
    """Request to verify MFA code during login."""
    mfa_token: str
    code: str
    trust_device: bool = False
    device_name: str | None = None


class LoginResponse(BaseModel):
    """Unified login response that can be Token or MFA response."""
    # Token fields (when MFA not required or after MFA verification)
    access_token: str | None = None
    refresh_token: str | None = None
    token_type: str = "bearer"
    # MFA fields (when MFA required)
    mfa_required: bool = False
    mfa_setup_required: bool = False
    mfa_token: str | None = None
    available_methods: list[str] | None = None
    expires_in: int | None = None


class TokenRefresh(BaseModel):
    """Token refresh request model."""
    refresh_token: str


class UserResponse(BaseModel):
    """User response model."""
    id: str
    email: str
    name: str
    is_active: bool
    is_superuser: bool
    is_verified: bool
    organization_id: str | None
    roles: list[str] = []


class UserCreate(BaseModel):
    """User creation request model."""
    email: EmailStr
    password: str
    name: str | None = None


async def _refuse_login(
    db: AsyncSession,
    *,
    email: str,
    reason: str,
    user=None,
    status_code: int = status.HTTP_401_UNAUTHORIZED,
    detail: str = "Incorrect email or password",
) -> NoReturn:
    """Record a refused sign-in, then refuse it.

    The record is committed before raising: the request's session rolls back
    when the refusal propagates, which would otherwise take the record with it.
    """
    await emit_audit(
        db,
        "auth.login.failed",
        resource_type="user" if user is not None else None,
        resource_id=user.id if user is not None else None,
        outcome="failure",
        details={"email": email, "reason": reason},
    )
    await db.commit()
    raise HTTPException(
        status_code=status_code,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"} if status_code == status.HTTP_401_UNAUTHORIZED else None,
    )


async def _password_allowed_for(db: AsyncSession, user=None) -> bool:
    """Whether password login/creation is allowed under the SSO-only policy."""
    return await OAuthConfigService(db).is_password_allowed_for(user)


# =============================================================================
# Endpoints
# =============================================================================

@router.post("/login", response_model=LoginResponse)
async def login(
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(),
    request: Request = None,
    db: DbSession = None,
) -> LoginResponse:
    """
    Login with email and password.

    For email/password authentication, MFA is REQUIRED:
    - If user has MFA enrolled: returns mfa_required=True with mfa_token
    - If user has no MFA: returns mfa_setup_required=True to redirect to enrollment

    Performs user provisioning on each login:
    - First user in system becomes PlatformAdmin
    - Subsequent users are matched to organizations by email domain
    - JWT tokens include is_superuser, org_id, and roles for authorization

    Rate limited: 10 requests per minute per IP address.

    Args:
        form_data: OAuth2 password form with username (email) and password
        request: FastAPI request object
        db: Database session

    Returns:
        LoginResponse with either tokens (MFA bypass for trusted device) or MFA requirements

    Raises:
        HTTPException: If credentials are invalid or provisioning fails
    """
    from src.services.mfa_service import MFAService

    # Rate limiting
    client_ip = get_client_ip(request)
    await auth_limiter.check("login", client_ip)

    user_repo = UserRepository(db)
    user = await user_repo.get_by_email(form_data.username)

    if not user:
        await _refuse_login(db, email=form_data.username, reason="user_not_found")
    if is_identity(user):
        await _refuse_login(db, email=user.email, reason="identity", user=user)
    if not user.hashed_password:
        await _refuse_login(
            db,
            email=user.email,
            reason="no_password",
            user=user,
        )
    if not verify_password(form_data.password, user.hashed_password):
        await _refuse_login(db, email=user.email, reason="wrong_password", user=user)
    if not await _password_allowed_for(db, user):
        await _refuse_login(
            db,
            email=user.email,
            reason="sso_only_password_disabled",
            user=user,
            status_code=status.HTTP_403_FORBIDDEN,
            detail=PASSWORD_SSO_ONLY_DETAIL,
        )
    if not user.is_active:
        await _refuse_login(
            db,
            email=user.email,
            reason="inactive",
            user=user,
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive",
        )

    # Check MFA status. MFA is required for password login when the global
    # BIFROST_MFA_ENABLED setting is true (default). When it's disabled (dev
    # environments), password login skips MFA setup and verification entirely.
    settings = get_settings()
    mfa_service = MFAService(db)
    mfa_status = await mfa_service.get_mfa_status(user)

    if not settings.mfa_enabled:
        # MFA disabled globally — issue tokens directly.
        return await _generate_login_tokens(user, db, response, sign_in_method="password")

    if not user.mfa_enabled or not mfa_status["enrolled_methods"]:
        # User has no MFA enrolled - require setup
        mfa_token = create_mfa_token(str(user.id), purpose="mfa_setup")

        logger.info(
            f"MFA setup required for user: {user.email}",
            extra={"user_id": str(user.id)}
        )

        return LoginResponse(
            mfa_setup_required=True,
            mfa_token=mfa_token,
            expires_in=300,
        )

    # User has MFA - check for trusted device
    if request:
        proof = request.cookies.get(trusted_device_cookie_name(user.id))
        fingerprint = MFAService.trusted_device_fingerprint(proof)
        client_ip = request.client.host if request.client else None

        if fingerprint and await mfa_service.is_device_trusted(user.id, fingerprint, client_ip):
            # Trusted device - skip MFA verification
            logger.info(
                f"Trusted device login for user: {user.email}",
                extra={"user_id": str(user.id)}
            )
            return await _generate_login_tokens(user, db, response, sign_in_method="password")

    # MFA verification required
    mfa_token = create_mfa_token(str(user.id), purpose="mfa_verify")

    logger.info(
        f"MFA verification required for user: {user.email}",
        extra={"user_id": str(user.id)}
    )

    return LoginResponse(
        mfa_required=True,
        mfa_token=mfa_token,
        available_methods=mfa_status["enrolled_methods"],
        expires_in=300,
    )


class MFASetupTokenRequest(BaseModel):
    """Request with MFA token for initial setup."""
    mfa_token: str


class MFASetupResponse(BaseModel):
    """MFA setup response with secret."""
    secret: str
    qr_code_uri: str
    provisioning_uri: str
    issuer: str
    account_name: str
    is_existing: bool = False


class MFAEnrollVerifyRequest(BaseModel):
    """Request to verify MFA during initial enrollment."""
    mfa_token: str
    code: str


class MFASetupRequest(BaseModel):
    """Optional request body for MFA setup."""
    force_new: bool = False


class MFAEnrollVerifyResponse(BaseModel):
    """Response after completing MFA enrollment."""
    success: bool
    recovery_codes: list[str]
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


@router.post("/mfa/setup", response_model=MFASetupResponse)
async def mfa_initial_setup(
    setup_request: MFASetupRequest | None = None,
    db: DbSession = None,
    request: Request = None,
) -> MFASetupResponse:
    """
    Initialize MFA enrollment during first-time setup.

    This endpoint is for users who just logged in with password for the first time
    and need to enroll in MFA. Requires an mfa_token with purpose "mfa_setup"
    in the Authorization header.

    By default, returns an existing pending setup if valid (to prevent QR invalidation
    on page refresh). Set force_new=true to generate a new secret.

    Returns:
        MFA setup data including secret and QR code URI

    Raises:
        HTTPException: If MFA token is invalid or expired
    """
    from src.services.mfa_service import MFAService

    # Get mfa_token from Authorization header
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header",
        )

    mfa_token = auth_header.replace("Bearer ", "")

    # Validate MFA token with purpose "mfa_setup"
    payload = decode_mfa_token(mfa_token, "mfa_setup")
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired MFA setup token",
        )

    user_id = UUID(payload["sub"])

    # Get user from database
    user_repo = UserRepository(db)
    user = await user_repo.get_by_id(user_id)

    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )
    refuse_identity_sign_in(user)

    force_new = setup_request.force_new if setup_request else False

    mfa_service = MFAService(db)
    setup_data = await mfa_service.setup_totp(user, force_new=force_new)
    await db.commit()

    logger.info(
        f"MFA setup initiated for user: {user.email} (force_new={force_new})",
        extra={"user_id": str(user.id)}
    )

    return MFASetupResponse(**setup_data)


@router.post("/mfa/verify", response_model=MFAEnrollVerifyResponse)
async def mfa_initial_verify(
    response: Response,
    db: DbSession = None,
    request: Request = None,
) -> MFAEnrollVerifyResponse:
    """
    Verify MFA code to complete initial enrollment.

    This endpoint is for users completing their first MFA setup after password login.
    Requires an mfa_token with purpose "mfa_setup" in the Authorization header.

    On success:
    - Activates the MFA method
    - Generates recovery codes (shown only once!)
    - Returns access tokens for auto-login

    Returns:
        Success status, recovery codes, and access tokens

    Raises:
        HTTPException: If MFA token is invalid or code verification fails
    """
    from src.services.mfa_service import MFAService

    logger.info("MFA initial verify endpoint called")

    # Get mfa_token from Authorization header
    auth_header = request.headers.get("Authorization", "")
    logger.info(f"Auth header present: {bool(auth_header)}, starts with Bearer: {auth_header.startswith('Bearer ')}")

    if not auth_header.startswith("Bearer "):
        logger.warning("Missing or invalid Authorization header")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header",
        )

    mfa_token = auth_header.replace("Bearer ", "")
    logger.info(f"MFA token length: {len(mfa_token)}")

    # Validate MFA token with purpose "mfa_setup"
    payload = decode_mfa_token(mfa_token, "mfa_setup")
    logger.info(f"MFA token decode result: {payload is not None}")
    if not payload:
        logger.warning("Invalid or expired MFA setup token")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired MFA setup token",
        )

    user_id = UUID(payload["sub"])

    # Get code from request body
    body = await request.json()
    code = body.get("code", "")

    if not code or len(code) != 6:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid MFA code format",
        )

    # Get user from database
    user_repo = UserRepository(db)
    user = await user_repo.get_by_id(user_id)

    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )
    refuse_identity_sign_in(user)
    if not await _password_allowed_for(db, user):
        await _refuse_login(
            db,
            email=user.email,
            reason="sso_only_password_disabled",
            user=user,
            status_code=status.HTTP_403_FORBIDDEN,
            detail=PASSWORD_SSO_ONLY_DETAIL,
        )

    mfa_service = MFAService(db)

    try:
        recovery_codes = await mfa_service.verify_totp_enrollment(user, code)
        await db.commit()
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    logger.info(
        f"MFA enrollment completed for user: {user.email}",
        extra={"user_id": str(user.id)}
    )

    tokens = await issue_human_session(user.id)
    await emit_user_signed_in(user, method="password")

    # Set cookies for browser clients
    set_auth_cookies(response, tokens.access_token, tokens.refresh_token)

    return MFAEnrollVerifyResponse(
        success=True,
        recovery_codes=recovery_codes,
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
    )


@router.post("/mfa/login", response_model=LoginResponse)
async def verify_mfa_login(
    response: Response,
    mfa_request: MFAVerifyRequest,
    request: Request = None,
    db: DbSession = None,
) -> LoginResponse:
    """
    Complete MFA verification during login to get access tokens.

    This is used when an existing user with MFA logs in and needs to verify their code.
    For initial MFA enrollment verification, use POST /auth/mfa/verify.

    Rate limited: 5 requests per minute per IP address.

    Args:
        mfa_request: MFA verification request with token, code, and trust options
        request: FastAPI request object
        db: Database session

    Returns:
        LoginResponse with access and refresh tokens

    Raises:
        HTTPException: If MFA token is invalid or code verification fails
    """
    from src.services.mfa_service import MFAService

    # Rate limiting (stricter for MFA to prevent brute force)
    client_ip = get_client_ip(request)
    await mfa_limiter.check("mfa_verify", client_ip)

    # Validate MFA token
    payload = decode_mfa_token(mfa_request.mfa_token, "mfa_verify")
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired MFA token",
        )

    user_id = UUID(payload["sub"])

    # Get user from database
    user_repo = UserRepository(db)
    user = await user_repo.get_by_id(user_id)

    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )
    refuse_identity_sign_in(user)
    if not await _password_allowed_for(db, user):
        await _refuse_login(
            db,
            email=user.email,
            reason="sso_only_password_disabled",
            user=user,
            status_code=status.HTTP_403_FORBIDDEN,
            detail=PASSWORD_SSO_ONLY_DETAIL,
        )

    mfa_service = MFAService(db)

    # Check if code is a recovery code (longer format)
    code = mfa_request.code.replace("-", "").upper()
    is_recovery = len(code) == 8

    if is_recovery:
        # Verify recovery code
        client_ip = request.client.host if request and request.client else None
        if not await mfa_service.verify_recovery_code(user.id, mfa_request.code, client_ip):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid recovery code",
            )
    else:
        # Verify TOTP code
        if not await mfa_service.verify_totp_code(user.id, mfa_request.code):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid MFA code",
            )

    # Optionally trust this device
    if mfa_request.trust_device and request and response:
        proof = secrets.token_urlsafe(32)
        fingerprint = MFAService.trusted_device_fingerprint(proof)
        assert fingerprint is not None
        client_ip = request.client.host if request.client else None

        await mfa_service.create_trusted_device(
            user_id=user.id,
            fingerprint=fingerprint,
            device_name=mfa_request.device_name,
            ip_address=client_ip,
        )
        set_trusted_device_cookie(response, user.id, proof)

    await db.commit()

    logger.info(
        f"MFA verification successful for user: {user.email}",
        extra={"user_id": str(user.id)}
    )

    return await _generate_login_tokens(user, db, response, sign_in_method="password")


async def _generate_login_tokens(
    user,
    db,
    response: Response | None = None,
    *,
    sign_in_method: SignInMethod | None,
) -> LoginResponse:
    """
    Generate login response with access and refresh tokens.

    Sets HttpOnly cookies for browser clients when response is provided.
    Also returns tokens in response body for service-to-service auth.

    Args:
        user: User model
        db: Database session
        response: FastAPI Response object (optional, for setting cookies)
        sign_in_method: How the user authenticated, published as
            ``user.signed_in``. None for a device-code exchange, which an
            already signed-in user authorized.

    Returns:
        LoginResponse with tokens
    """
    refuse_identity_sign_in(user)
    # Update last login (use naive datetime for DB compatibility)
    user.last_login = datetime.now(timezone.utc)
    await db.commit()

    tokens = await issue_human_session(user.id)

    # Set cookies for browser clients
    if response:
        set_auth_cookies(response, tokens.access_token, tokens.refresh_token)

    logger.info(
        f"User logged in: {user.email}",
        extra={
            "user_id": str(user.id),
                "is_superuser": user.is_superuser,
            "org_id": str(user.organization_id) if user.organization_id else None,
        }
    )

    # Emit with an actor_override built from the freshly-authenticated user,
    # since the middleware couldn't populate the contextvar (no token yet).
    base_actor = current_actor()
    login_actor = ActorContext(
        user_id=user.id,
        organization_id=user.organization_id,
        email=user.email,
        name=user.name,
        ip_address=base_actor.ip_address if base_actor else None,
        user_agent=base_actor.user_agent if base_actor else None,
        source="http",
        # Same request as the middleware's pre-auth actor — carry over its
        # already-resolved surface rather than defaulting. operation_id is
        # resolved separately, at emit time, from the request scope.
        surface=base_actor.surface if base_actor else "web",
    )
    await emit_audit(
        db,
        "auth.login.success",
        resource_type="user",
        resource_id=user.id,
        details={"email": user.email, "is_superuser": user.is_superuser},
        actor_override=login_actor,
    )
    if sign_in_method is not None:
        await emit_user_signed_in(user, method=sign_in_method)

    return LoginResponse(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
    )


@router.post("/impersonate/{user_id}", response_model=BrowserImpersonationTokenResponse)
async def start_browser_impersonation(
    user_id: UUID,
    request: Request,
    response: Response,
    current_user: CurrentActiveUser,
    db: DbSession,
) -> BrowserImpersonationTokenResponse:
    """Mint a browser-wide, original-session-bound impersonation marker."""
    if (
        current_user.embed
        or current_user.workload_credential_id is not None
        or current_user.runtime_authority is not None
        or is_browser_impersonation(current_user)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Browser impersonation requires an original human session",
        )

    refresh_token = request.cookies.get("refresh_token")
    refresh_payload = decode_token(refresh_token, expected_type="refresh") if refresh_token else None
    refresh_jti = refresh_payload.get("jti") if refresh_payload else None
    if (
        not isinstance(refresh_jti, str)
        or refresh_payload.get("sub") != str(current_user.user_id)
        or not await has_live_refresh_token_jti(db, current_user.user_id, refresh_jti)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Browser impersonation requires the original browser refresh session",
        )
    try:
        credential = await create_browser_impersonation(
            db,
            current_user,
            user_id,
            initiator_refresh_jti=refresh_jti,
        )
    except RunAsError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except BrowserImpersonationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    start_actor = current_actor()
    await emit_audit(
        db,
        "auth.impersonation.started",
        resource_type="user",
        resource_id=user_id,
        details={
            "impersonated_by_user_id": str(current_user.user_id),
            "impersonation_session_id": str(credential.session_id),
        },
        actor_override=(
            replace(
                start_actor,
                impersonated_by_user_id=current_user.user_id,
                impersonation_session_id=credential.session_id,
            )
            if start_actor is not None
            else None
        ),
    )
    set_browser_impersonation_cookie(response, credential.access_token)
    return BrowserImpersonationTokenResponse(access_token=credential.access_token)


@router.post("/impersonation/end", status_code=status.HTTP_204_NO_CONTENT)
async def end_browser_impersonation(
    request: Request,
    response: Response,
    original_operator: Annotated[UserPrincipal, Depends(get_original_human_user)],
    db: DbSession,
) -> None:
    """Exit using the original operator, even after marker expiry or revocation."""
    marker = request.cookies.get(IMPERSONATION_COOKIE_NAME)
    marker_payload = decode_browser_impersonation_marker(marker) if marker is not None else None
    target_user_id = (
        await revoke_browser_impersonation_marker(marker, original_operator.user_id)
        if marker is not None
        else None
    )
    clear_browser_impersonation_cookie(response)
    if target_user_id is not None:
        end_actor = current_actor()
        session_id = None
        if marker_payload is not None:
            # Revocation above only accepts a marker with a valid session UUID.
            session_id = UUID(str(marker_payload["impersonation_session_id"]))
        await emit_audit(
            db,
            "auth.impersonation.ended",
            resource_type="user",
            resource_id=target_user_id,
            details={"impersonated_by_user_id": str(original_operator.user_id)},
            actor_override=(
                replace(
                    end_actor,
                    user_id=original_operator.user_id,
                    organization_id=original_operator.organization_id,
                    email=original_operator.email,
                    name=original_operator.name,
                    impersonated_by_user_id=original_operator.user_id,
                    impersonation_session_id=session_id,
                )
                if end_actor is not None
                else None
            ),
        )
    return None


@router.post("/refresh", response_model=Token)
async def refresh_token(
    request: Request,
    response: Response,
    token_data: TokenRefresh | None = None,
    db: DbSession = None,
) -> Token:
    """
    Refresh access token using refresh token with rotation.

    Implements refresh token rotation: the old token is invalidated
    and a new one is issued. This limits the window for token theft.

    Fetches fresh user data and roles from database to ensure
    the new token has up-to-date claims.

    The refresh token can be provided in two ways:
    1. Request body (API clients): {"refresh_token": "..."}
    2. HttpOnly cookie (browser clients): Automatically sent

    Rate limited: 10 requests per minute per IP address.

    A run refresh token (``type: run_refresh``, in the body) instead
    re-evaluates its run and returns a new access token with the same run
    refresh token: it is reusable and unrotated, sets no cookies, and is not
    rate limited per IP, since many runs share a worker's address.

    Args:
        request: FastAPI request object
        token_data: Optional refresh token in body (API clients)
        db: Database session

    Returns:
        New access and refresh tokens with updated claims

    Raises:
        HTTPException: If refresh token is invalid or revoked
    """
    if token_data and token_data.refresh_token:
        run_refresh = decode_token(token_data.refresh_token, expected_type="run_refresh")
        if run_refresh is not None:
            try:
                issued = await redeem_run_refresh_token(run_refresh)
            except TokenSubjectUnavailable:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Run is no longer live",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            return Token(access_token=issued.token, refresh_token=token_data.refresh_token)

    # Rate limiting
    client_ip = get_client_ip(request)
    await auth_limiter.check("refresh", client_ip)

    # Do not rotate the original browser session out from under an active or
    # expired marker. The operator must explicitly Exit before refreshing.
    if IMPERSONATION_COOKIE_NAME in request.cookies:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Exit browser impersonation before refreshing",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Get refresh token from body (API clients) or cookie (browser clients)
    refresh_token_value = None
    if token_data and token_data.refresh_token:
        refresh_token_value = token_data.refresh_token
    else:
        refresh_token_value = request.cookies.get("refresh_token")

    if not refresh_token_value:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        tokens = await rotate_human_session(refresh_token_value)
    except HumanSessionUnavailable:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Set cookies for browser clients
    set_auth_cookies(response, tokens.access_token, tokens.refresh_token)

    return Token(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
    )


@router.get("/app-frame-signin/settings", response_model=AppFrameSigninSettings)
async def get_frame_signin_settings(user: CurrentActiveUser, db: DbSession) -> AppFrameSigninSettings:
    if not user.is_platform_admin or is_browser_impersonation(user) or user.auth_session_id is None:
        raise HTTPException(status_code=403, detail="Platform admin sign-in required")
    return await get_app_frame_signin_settings(db)


@router.put("/app-frame-signin/settings", response_model=AppFrameSigninSettings)
async def update_frame_signin_settings(
    body: AppFrameSigninSettings, user: CurrentActiveUser, db: DbSession,
) -> AppFrameSigninSettings:
    before = await get_frame_signin_settings(user, db)
    await save_app_frame_signin_settings(db, body, user.email)
    await emit_audit(
        db,
        "settings.app_frame_signin.update",
        resource_type="system_config",
        details={"before": before.model_dump(), "after": body.model_dump()},
    )
    await db.commit()
    return body


@router.post("/app-frame-signin/code", status_code=204)
async def create_frame_signin_code(
    body: AppFrameSigninCode, request: Request, user: CurrentActiveUser, db: DbSession,
) -> None:
    await auth_limiter.check("app_frame_signin_code", get_client_ip(request))
    if (
        user.auth_session_id is None
        or is_browser_impersonation(user)
        or request.headers.get("authorization")
        or request.headers.get("sec-fetch-site") != "same-origin"
        or not (await get_app_frame_signin_settings(db)).allowed_origins
    ):
        raise HTTPException(status_code=403, detail="App frame sign-in is unavailable")
    await issue_app_frame_signin_code(body.code, user.user_id, user.auth_session_id)


@router.post("/app-frame-signin/exchange", response_model=Token)
async def exchange_frame_signin_code(
    body: AppFrameSigninCode, request: Request, response: Response, db: DbSession,
) -> Token | Response:
    if request.headers.get("sec-fetch-site") != "same-origin":
        raise HTTPException(status_code=403, detail="App frame sign-in is unavailable")
    if not (await get_app_frame_signin_settings(db)).allowed_origins:
        raise HTTPException(status_code=403, detail="App frame sign-in is unavailable")
    source = await consume_app_frame_signin_code(body.code)
    if source is None:
        return Response(status_code=202, headers={"Cache-Control": "no-store"})
    await auth_limiter.check("app_frame_signin_exchange", get_client_ip(request))
    user_id, source_session_id = source
    try:
        tokens = await issue_human_session(user_id, derived_from_session_id=source_session_id)
    except HumanSessionUnavailable as exc:
        raise HTTPException(status_code=401, detail="App frame sign-in expired") from exc
    set_frame_transport_cookies(response, tokens.access_token)
    return Token(access_token=tokens.access_token, refresh_token=tokens.refresh_token)


@router.post("/app-frame-signin/refresh", response_model=Token)
async def refresh_frame_signin(
    body: TokenRefresh, request: Request, response: Response, db: DbSession,
) -> Token:
    await auth_limiter.check("app_frame_signin_refresh", get_client_ip(request))
    if not (await get_app_frame_signin_settings(db)).allowed_origins:
        raise HTTPException(status_code=403, detail="App frame sign-in is unavailable")
    try:
        tokens = await rotate_human_session(body.refresh_token)
    except HumanSessionUnavailable as exc:
        raise HTTPException(status_code=401, detail="App frame sign-in expired") from exc
    set_frame_transport_cookies(response, tokens.access_token)
    return Token(access_token=tokens.access_token, refresh_token=tokens.refresh_token)


@router.get("/me", response_model=UserResponse)
async def get_current_user_info(
    current_user: CurrentActiveUser,
    db: DbSession,
) -> UserResponse:
    """
    Get current authenticated user information.

    Returns user info, including roles effective in the user's current organization.

    Args:
        current_user: Current authenticated user (from JWT)

    Returns:
        User information with roles
    """
    from shared.role_membership import effective_role_memberships

    roles = current_user.roles
    if not current_user.embed:
        _, effective_names = await effective_role_memberships(
            db, current_user.user_id, current_user.organization_id
        )
        roles = list(dict.fromkeys([*roles, *effective_names]))
    return UserResponse(
        id=str(current_user.user_id),
        email=current_user.email,
        name=current_user.name,
        is_active=current_user.is_active,
        is_superuser=current_user.is_superuser,
        is_verified=current_user.is_verified,
        organization_id=str(current_user.organization_id) if current_user.organization_id else None,
        roles=roles,
    )


class LogoutResponse(BaseModel):
    """Logout response model."""
    message: str = "Logged out successfully"


class RevokeAllResponse(BaseModel):
    """Revoke all sessions response model."""
    message: str
    sessions_revoked: int


class LogoutRequest(BaseModel):
    """Logout request with optional refresh token."""
    refresh_token: str | None = None


@router.post("/logout", response_model=LogoutResponse)
async def logout(
    request: Request,
    response: Response,
    current_user: CurrentActiveUser,
    db: DbSession,
    body: LogoutRequest | None = None,
) -> LogoutResponse:
    """
    Logout current user and revoke refresh token.

    Clears authentication cookies and revokes the current durable session.
    Its epoch bump refuses prior access credentials on their next operation.

    For API clients using Bearer auth, the refresh_token should be passed
    in the request body. For browser clients using cookies, the token is
    read from the refresh_token cookie automatically.

    Args:
        request: FastAPI request (to get refresh token cookie)
        response: FastAPI response (to clear cookies)
        current_user: Current authenticated user
        body: Optional request body containing refresh_token for API clients

    Returns:
        Logout confirmation
    """
    session_id = current_user.auth_session_id
    refresh_token = None
    if body and body.refresh_token:
        refresh_token = body.refresh_token
    else:
        refresh_token = request.cookies.get("refresh_token")

    if refresh_token:
        payload = decode_token(refresh_token, expected_type="refresh")
        raw_session_id = payload.get("sid") if payload else None
        if payload and payload.get("sub") == str(current_user.user_id) and isinstance(raw_session_id, str):
            try:
                session_id = UUID(raw_session_id)
            except ValueError:
                # A malformed refresh SID cannot replace the validated access
                # token's session. Logout still revokes that proven family.
                pass

    if session_id is not None:
        await revoke_human_session(current_user.user_id, session_id)

    # Clear cookies
    if is_browser_impersonation(current_user):
        await revoke_browser_impersonation(current_user)
    clear_auth_cookies(response, request.cookies)

    logger.info(f"User logged out: {current_user.email}")
    await emit_audit(
        db,
        "auth.logout",
        resource_type="user",
        resource_id=current_user.user_id,
        details={"email": current_user.email},
    )

    return LogoutResponse()


@router.post("/app-frame-signin/logout", response_model=LogoutResponse)
async def logout_frame_signin(
    response: Response, user: CurrentActiveUser, db: DbSession,
) -> LogoutResponse:
    if user.auth_session_id is None or is_browser_impersonation(user):
        raise HTTPException(status_code=403, detail="App frame sign-in is unavailable")
    await revoke_human_session(user.user_id, user.auth_session_id)
    clear_frame_transport_cookies(response)
    await emit_audit(db, "auth.logout", resource_type="user", resource_id=user.user_id)
    return LogoutResponse()


@router.post("/revoke-all", response_model=RevokeAllResponse)
async def revoke_all_sessions(
    request: Request,
    response: Response,
    current_user: CurrentActiveUser,
) -> RevokeAllResponse:
    """
    Revoke all refresh tokens for the current user.

    This logs out all sessions across all devices. Useful when:
    - User suspects account compromise
    - User wants to sign out everywhere
    - Password has been changed

    Session revocation and the authority-epoch bump commit atomically, so
    existing access tokens are refused before their next protected operation.

    Args:
        response: FastAPI response (to clear current cookies)
        current_user: Current authenticated user

    Returns:
        Number of sessions revoked
    """
    count = await revoke_all_human_sessions(current_user.user_id)

    # Clear cookies for current session
    clear_auth_cookies(response, request.cookies)

    logger.info(
        f"User revoked all sessions: {current_user.email}",
        extra={"sessions_revoked": count}
    )

    return RevokeAllResponse(
        message="All sessions have been revoked",
        sessions_revoked=count,
    )


class AdminRevokeRequest(BaseModel):
    """Admin revocation request."""
    user_id: str


@router.post("/admin/revoke-user", response_model=RevokeAllResponse)
async def admin_revoke_user_sessions(
    revoke_data: AdminRevokeRequest,
    current_user: CurrentActiveUser,
    db: DbSession,
) -> RevokeAllResponse:
    """
    Revoke all refresh tokens for a specific user.

    Signs a user out of every device: users.readwrite at the user's
    organization, and only a Platform Admin for a privileged user. Useful
    for security incidents or account compromises.

    Args:
        revoke_data: Target user ID to revoke
        current_user: Current authenticated user
        db: Database session

    Returns:
        Number of sessions revoked

    Raises:
        HTTPException: If not permitted or user not found
    """
    from src.services.authorization.enforce import (
        load_caller,
        operation_reach,
        org_target,
        privileged_user_ids,
        require_operation,
        require_unprotected,
    )

    operation = "POST /auth/admin/revoke-user"
    caller = await load_caller(db, current_user)
    operation_reach(caller, operation)
    # Verify target user exists
    user_repo = UserRepository(db)
    target_user = await user_repo.get_by_id(revoke_data.user_id)
    if not target_user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    require_operation(caller, operation, org_target(target_user.organization_id))
    require_unprotected(caller, target_user.id in await privileged_user_ids(db, [target_user.id]), target_user.organization_id)

    # Revoke all sessions for target user
    count = await revoke_all_human_sessions(target_user.id)

    logger.warning(
        f"Admin revoked all sessions for user: {log_safe(target_user.email)}",
        extra={
            "admin_user": current_user.email,
            "target_user": log_safe(target_user.email),
            "target_user_id": log_safe(revoke_data.user_id),
            "sessions_revoked": count,
        }
    )

    return RevokeAllResponse(
        message=f"All sessions have been revoked for user {target_user.email}",
        sessions_revoked=count,
    )


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register_user(
    request: Request,
    user_data: UserCreate,
    db: DbSession = None,
) -> UserResponse:
    """
    Register a new user with auto-provisioning.

    Handles three scenarios:
    1. Pre-created user (is_registered=False): Admin created the user, user completes registration
    2. First user in system: Becomes PlatformAdmin
    3. New user with matching domain: Auto-joined to organization

    Note: In production, this should be restricted or require admin approval.

    Rate limited: 10 requests per minute per IP address.

    Args:
        request: FastAPI request object
        user_data: User registration data
        db: Database session

    Returns:
        Created user information with roles

    Raises:
        HTTPException: If email already registered or provisioning fails
    """
    # Rate limiting
    client_ip = get_client_ip(request)
    await auth_limiter.check("register", client_ip)

    settings = get_settings()
    user_repo = UserRepository(db)

    # Check if this is first-time setup (no users exist)
    has_users = await user_repo.has_any_users()

    # Allow registration if:
    # 1. First user (system bootstrap) - always allowed
    # 2. Development or testing mode - always allowed
    # 3. Production with existing users - disabled (use admin invite flow)
    if has_users and not (settings.is_development or settings.is_testing):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User registration is disabled. Contact an administrator for access.",
        )

    # Resolve existing invitees or the same domain-based organization used by
    # provisioning before applying the shared policy. Bootstrap stays reachable.
    if not await OAuthConfigService(db).is_password_registration_allowed(user_data.email):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=PASSWORD_SSO_ONLY_DETAIL,
        )

    # Check if email already exists
    existing_user = await user_repo.get_by_email(user_data.email)

    if existing_user:
        refuse_identity_sign_in(existing_user)
        # Check if this is a pre-created user completing registration
        if not existing_user.is_registered:
            # Pre-created user - complete their registration
            existing_user.hashed_password = get_password_hash(user_data.password)
            existing_user.is_registered = True
            if user_data.name:
                existing_user.name = user_data.name
            await db.commit()

            logger.info(
                f"Pre-created user completed registration: {existing_user.email}",
                extra={
                    "user_id": str(existing_user.id),
                    "is_superuser": existing_user.is_superuser,
                }
            )

            return UserResponse(
                id=str(existing_user.id),
                email=existing_user.email,
                name=existing_user.name or "",
                is_active=existing_user.is_active,
                is_superuser=existing_user.is_superuser,
                is_verified=existing_user.is_verified,
                organization_id=str(existing_user.organization_id) if existing_user.organization_id else None,
                roles=["authenticated"],
            )
        else:
            # Already registered user
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered",
            )

    # New user - use provisioning logic to determine user type and org assignment
    try:
        result = await ensure_user_provisioned(
            db=db,
            email=user_data.email,
            name=user_data.name,
            created_via="registration",
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    # Set password and mark as registered
    user = result.user
    user.hashed_password = get_password_hash(user_data.password)
    user.is_registered = True
    await db.commit()

    logger.info(
        f"User registered: {user.email}",
        extra={
            "user_id": str(user.id),
            "is_superuser": user.is_superuser,
            "was_created": result.was_created,
        }
    )

    return UserResponse(
        id=str(user.id),
        email=user.email,
        name=user.name or "",
        is_active=user.is_active,
        is_superuser=user.is_superuser,
        is_verified=user.is_verified,
        organization_id=str(user.organization_id) if user.organization_id else None,
        roles=result.roles,
    )


@router.get("/status", response_model=AuthStatusResponse)
async def get_auth_status(db: DbSession = None) -> AuthStatusResponse:
    """
    Get authentication system status for the login page.

    Public endpoint that returns everything needed to render the login UI:
    - Whether this is first-time setup (no users exist)
    - Available authentication methods (password, OAuth providers)
    - MFA requirements

    Returns:
        AuthStatusResponse with complete login page configuration
    """
    from src.services.oauth_config_service import OAuthConfigService

    settings = get_settings()
    user_repo = UserRepository(db)
    has_users = await user_repo.has_any_users()

    # Get available OAuth providers from database config
    oauth_config_service = OAuthConfigService(db)
    available_providers = await oauth_config_service.get_available_providers()
    login_preference = await oauth_config_service.get_login_preference()

    # Get OIDC display name if configured
    oidc_display_name = "SSO"
    if "oidc" in available_providers:
        oidc_config = await oauth_config_service.get_provider_config("oidc")
        if oidc_config and oidc_config.display_name:
            oidc_display_name = oidc_config.display_name

    # Provider display info
    provider_info_map = {
        "microsoft": {"display_name": "Microsoft", "icon": "microsoft"},
        "google": {"display_name": "Google", "icon": "google"},
        "oidc": {"display_name": oidc_display_name, "icon": "key"},
    }

    oauth_providers = [
        OAuthProviderInfo(
            name=name,
            display_name=provider_info_map.get(name, {}).get("display_name", name.title()),
            icon=provider_info_map.get(name, {}).get("icon"),
        )
        for name in available_providers
    ]

    return AuthStatusResponse(
        needs_setup=not has_users,
        password_login_enabled=await oauth_config_service.is_password_allowed_for(),
        passkey_login_enabled=await oauth_config_service.is_passkey_allowed_for(),
        mfa_required_for_password=settings.mfa_enabled,
        oauth_providers=oauth_providers,
        auto_redirect_to_sso=login_preference.auto_redirect_to_sso,
        default_sso_provider=login_preference.default_sso_provider,
    )


# NOTE: /auth/oauth/login endpoint was removed for security reasons.
# It accepted unverified email claims which allowed account takeover.
# Use /auth/oauth/callback flow instead which properly validates OAuth tokens.


# =============================================================================
# Device Authorization Flow (RFC 8628)
# =============================================================================


def _generate_user_code() -> str:
    """
    Generate a human-readable user code for device authorization.

    Format: XXXX-YYYY (8 uppercase letters/digits, no ambiguous chars)
    Avoids: O/0, I/1, S/5, Z/2 for better readability
    """
    import random
    import string

    # Remove ambiguous characters
    chars = string.ascii_uppercase.replace("O", "").replace("I", "").replace("S", "").replace("Z", "")
    chars += string.digits.replace("0", "").replace("1", "").replace("5", "").replace("2", "")

    # Generate 8 character code
    code_chars = [random.choice(chars) for _ in range(8)]

    # Format as XXXX-YYYY
    return f"{''.join(code_chars[:4])}-{''.join(code_chars[4:])}"


@router.post("/device/code", response_model=DeviceCodeResponse)
async def request_device_code(
    request: Request,
) -> DeviceCodeResponse:
    """
    Request a device authorization code for CLI login.

    This is the first step in the OAuth 2.0 Device Authorization Flow (RFC 8628).
    The CLI calls this endpoint to get a device_code and user_code.

    The user_code is displayed to the user who must enter it at the verification_url.
    The device_code is used by the CLI to poll for authorization.

    Rate limited: 10 requests per minute per IP address.

    Returns:
        DeviceCodeResponse with device_code, user_code, verification URL, and polling interval
    """
    import json
    import uuid

    # Rate limiting
    client_ip = get_client_ip(request)
    await auth_limiter.check("device_code", client_ip)

    r = await get_shared_redis()

    # Generate codes
    device_code = str(uuid.uuid4())
    user_code = _generate_user_code()

    # Store device code in Redis with pending status
    device_data = {
        "user_code": user_code,
        "status": "pending",
        "user_id": None,
    }

    await r.setex(
        device_code_key(device_code),
        TTL_DEVICE_CODE,
        json.dumps(device_data)
    )

    # Create reverse index from user_code to device_code for authorization lookup
    await r.setex(
        device_user_code_index_key(user_code),
        TTL_DEVICE_CODE,
        device_code
    )

    logger.info(
        f"Device authorization code requested: {user_code}",
        extra={"device_code": device_code, "user_code": user_code}
    )

    # Build verification URL
    # For now, use a simple path - frontend will construct full URL
    verification_url = "/device"

    return DeviceCodeResponse(
        device_code=device_code,
        user_code=user_code,
        verification_url=verification_url,
        expires_in=TTL_DEVICE_CODE,
        interval=5,
    )


@router.post("/device/token")
async def exchange_device_token(
    request: Request,
    token_request: DeviceTokenRequest,
    db: DbSession = None,
) -> DeviceTokenResponse | DeviceTokenErrorResponse:
    """
    Exchange device code for access token (polling endpoint).

    This is the second step in the Device Authorization Flow. The CLI polls this
    endpoint with the device_code until the user authorizes the request.

    Possible responses:
    - 200 + DeviceTokenResponse: Authorization granted, tokens issued
    - 200 + DeviceTokenErrorResponse: Still pending or denied/expired

    Rate limited: 20 requests per minute per IP address (allows polling).

    Args:
        request: FastAPI request
        token_request: Device token request with device_code
        db: Database session

    Returns:
        DeviceTokenResponse with tokens or DeviceTokenErrorResponse with error
    """
    import json

    # Rate limiting (more lenient for polling)
    client_ip = get_client_ip(request)
    await device_token_limiter.check("device_token", client_ip)

    r = await get_shared_redis()

    # Get device code data from Redis
    device_data_json = await r.get(device_code_key(token_request.device_code))

    if not device_data_json:
        logger.warning(
            "Device token request with expired/invalid device_code",
            extra={"device_code": log_safe(token_request.device_code[:8]) + "..."}
        )
        return DeviceTokenErrorResponse(error="expired_token")

    device_data = json.loads(device_data_json)
    status = device_data.get("status")

    if status == "pending":
        return DeviceTokenErrorResponse(error="authorization_pending")

    if status == "denied":
        # Delete the device code
        await r.delete(device_code_key(token_request.device_code))
        await r.delete(device_user_code_index_key(device_data["user_code"]))

        logger.info(
            "Device authorization denied",
            extra={"device_code": log_safe(token_request.device_code[:8]) + "...", "user_code": log_safe(device_data["user_code"])}
        )
        return DeviceTokenErrorResponse(error="access_denied")

    if status == "authorized":
        user_id = device_data.get("user_id")

        if not user_id:
            logger.error(
                "Device code authorized but missing user_id",
                extra={"device_code": log_safe(token_request.device_code[:8]) + "..."}
            )
            return DeviceTokenErrorResponse(error="expired_token")

        # Get user from database
        user_repo = UserRepository(db)
        user = await user_repo.get_by_id(UUID(user_id))

        if not user or not user.is_active:
            logger.warning(
                "Device token request for inactive/deleted user",
                extra={"user_id": user_id}
            )
            return DeviceTokenErrorResponse(error="access_denied")

        # Generate tokens using existing helper
        login_response = await _generate_login_tokens(
            user, db, response=None, sign_in_method=None
        )

        # Delete device code (one-time use)
        await r.delete(device_code_key(token_request.device_code))
        await r.delete(device_user_code_index_key(device_data["user_code"]))

        logger.info(
            f"Device authorization completed for user: {log_safe(user.email)}",
            extra={
                "user_id": str(user.id),
                "device_code": log_safe(token_request.device_code[:8]) + "...",
                "user_code": log_safe(device_data["user_code"]),
            }
        )

        access_payload = decode_token(login_response.access_token, expected_type="access")
        if access_payload is None or not isinstance(access_payload.get("exp"), int):
            raise RuntimeError("Freshly minted device access token has no valid expiry")
        return DeviceTokenResponse(
            access_token=login_response.access_token,
            refresh_token=login_response.refresh_token,
            token_type=login_response.token_type,
            expires_in=max(0, access_payload["exp"] - int(datetime.now(timezone.utc).timestamp())),
        )

    # Unknown status
    logger.error(
        f"Unknown device code status: {log_safe(status)}",
        extra={"device_code": log_safe(token_request.device_code[:8]) + "..."}
    )
    return DeviceTokenErrorResponse(error="expired_token")


class DeviceAuthorizeResponse(BaseModel):
    """Response for device authorization."""
    success: bool


# =============================================================================
# First-Time Setup with Passkey (Passwordless Registration)
# =============================================================================


@router.post("/setup/passkey/options", response_model=SetupPasskeyOptionsResponse)
async def setup_passkey_options(
    request: Request,
    setup_request: SetupPasskeyOptionsRequest,
    db: DbSession = None,
) -> SetupPasskeyOptionsResponse:
    """
    Start passwordless passkey registration for first-time platform setup.

    This endpoint is ONLY available when no users exist in the system.
    It allows the first user to register with a passkey instead of a password.

    Flow:
    1. Client calls this endpoint with email/name
    2. Server returns WebAuthn options + registration token
    3. Client performs WebAuthn ceremony (Face ID, Touch ID, etc.)
    4. Client calls /auth/setup/passkey/verify with credential

    Rate limited: 10 requests per minute per IP address.

    Args:
        request: FastAPI request object
        setup_request: Email and optional name for the new account
        db: Database session

    Returns:
        SetupPasskeyOptionsResponse with registration token and WebAuthn options

    Raises:
        HTTPException: If users already exist or email is invalid
    """
    from src.services.passkey_service import PasskeyService

    # Rate limiting
    client_ip = get_client_ip(request)
    await auth_limiter.check("register", client_ip)

    passkey_service = PasskeyService(db)

    try:
        registration_token, options = await passkey_service.generate_setup_registration_options(
            email=setup_request.email,
            name=setup_request.name,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    logger.info(
        f"Passkey setup initiated for first-time registration: {log_safe(setup_request.email)}",
    )

    return SetupPasskeyOptionsResponse(
        registration_token=registration_token,
        options=options,
        expires_in=300,
    )


@router.post("/setup/passkey/verify", response_model=SetupPasskeyVerifyResponse)
async def setup_passkey_verify(
    request: Request,
    response: Response,
    verify_request: SetupPasskeyVerifyRequest,
    db: DbSession = None,
) -> SetupPasskeyVerifyResponse:
    """
    Complete passwordless passkey registration for first-time platform setup.

    This endpoint verifies the WebAuthn credential and creates the user + passkey
    atomically. On success, returns JWT tokens so the user is immediately logged in.

    Rate limited: 10 requests per minute per IP address.

    Args:
        request: FastAPI request object
        response: FastAPI response object (for setting cookies)
        verify_request: Registration token and WebAuthn credential
        db: Database session

    Returns:
        SetupPasskeyVerifyResponse with user info and JWT tokens

    Raises:
        HTTPException: If token is invalid/expired or verification fails
    """
    import json

    from src.services.passkey_service import PasskeyService

    # Rate limiting
    client_ip = get_client_ip(request)
    await auth_limiter.check("register", client_ip)

    passkey_service = PasskeyService(db)

    try:
        user, passkey = await passkey_service.verify_setup_registration(
            registration_token=verify_request.registration_token,
            credential_json=json.dumps(verify_request.credential),
            device_name=verify_request.device_name,
        )
        await db.commit()
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )

    logger.info(
        f"Passkey setup completed for first-time registration: {user.email}",
        extra={"user_id": str(user.id), "passkey_id": str(passkey.id)},
    )

    await emit_user_created(user, method="registration")
    tokens = await issue_human_session(user.id)
    await emit_user_signed_in(user, method="passkey")

    # Set cookies for browser clients
    set_auth_cookies(response, tokens.access_token, tokens.refresh_token)

    return SetupPasskeyVerifyResponse(
        user_id=str(user.id),
        email=user.email,
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
    )


@router.post("/device/authorize", response_model=DeviceAuthorizeResponse)
async def authorize_device(
    authorize_request: DeviceAuthorizeRequest,
    request: Request,
    current_user: CurrentActiveUser,
) -> DeviceAuthorizeResponse:
    """Approve a CLI login after explicit confirmation. The first decision is final."""
    await require_browser_app_approver(request, current_user)
    return await _record_device_decision(authorize_request.user_code, True, current_user)


@router.post("/device/deny", response_model=DeviceAuthorizeResponse)
async def deny_device(
    deny_request: DeviceAuthorizeRequest,
    request: Request,
    current_user: CurrentActiveUser,
) -> DeviceAuthorizeResponse:
    """Deny a CLI login without ever calling the approval endpoint."""
    await require_browser_app_approver(request, current_user)
    return await _record_device_decision(deny_request.user_code, False, current_user)


async def _record_device_decision(
    user_code: str, approved: bool, current_user: UserPrincipal,
) -> DeviceAuthorizeResponse:
    await decide_app_connection("cli", user_code, current_user, approved)

    logger.info(
        "CLI device login %s by user: %s",
        "approved" if approved else "denied",
        log_safe(current_user.email),
        extra={"user_id": str(current_user.user_id)},
    )

    return DeviceAuthorizeResponse(success=True)


@router.get("/app-connections/{request_id}", response_model=AppConnectionDetails)
async def get_app_connection(request_id: str, request: Request, response: Response, current_user: CurrentActiveUser) -> AppConnectionDetails:
    """Review one MCP connection; opening this endpoint never issues credentials."""
    await require_browser_app_approver(request, current_user)
    response.headers["Cache-Control"] = "no-store"
    return await preview_mcp_connection(request_id, current_user)


@router.post("/app-connections/{request_id}", response_model=AppConnectionResult)
async def decide_app_connection_request(
    request_id: str, decision: AppConnectionDecision, request: Request, current_user: CurrentActiveUser,
) -> AppConnectionResult:
    """Record a user-bound, explicit approval or denial before handing off to the app."""
    await require_browser_app_approver(request, current_user)
    return await decide_app_connection(
        "mcp", request_id, current_user, decision.approved, decision.consent_token,
    )


# =============================================================================
# Invite Registration
# =============================================================================

from src.models.contracts.user_invites import RegisterFromInviteRequest  # noqa: E402
from src.models.contracts.users import UserPublic  # noqa: E402
from src.services.user_invite_service import (  # noqa: E402
    InviteConsumeError,
    UserInviteService,
)


@router.post("/register-from-invite", response_model=UserPublic)
async def register_from_invite(
    request: RegisterFromInviteRequest,
    db: DbSession,
) -> UserPublic:
    """Consume a single-use invite token and complete user registration.

    This endpoint is intentionally unauthenticated — the token IS the
    credential. On success the user is marked is_registered=True and (if a
    password was supplied) their hashed_password is set.
    """
    svc = UserInviteService(db)
    if request.password is not None:
        # Password variant only: resolve the invitee so platform admins keep
        # the password path while regular invitees are refused under SSO-only.
        try:
            _, invited_user = await svc.get_valid_invite_user(token=request.token)
        except InviteConsumeError as e:
            raise HTTPException(status_code=400, detail=str(e))
        if not await _password_allowed_for(db, invited_user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=PASSWORD_SSO_ONLY_DETAIL,
            )
    try:
        registered = await svc.consume(token=request.token, password=request.password)
    except InviteConsumeError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if request.name and not registered.name:
        registered.name = request.name
        await db.flush()

    public = UserPublic.model_validate(registered)
    public.invite_status = "active"
    return public


@router.post("/register-from-invite/passkey/options", response_model=SetupPasskeyOptionsResponse)
async def register_from_invite_passkey_options(
    request: InvitePasskeyOptionsRequest,
    db: DbSession,
) -> SetupPasskeyOptionsResponse:
    """Start passkey registration for a user holding a valid invite token."""
    from src.services.passkey_service import PasskeyService

    invite_svc = UserInviteService(db)
    try:
        _, invited_user = await invite_svc.get_valid_invite_user(token=request.token)
        if not await OAuthConfigService(db).is_passkey_allowed_for(invited_user):
            raise HTTPException(status_code=403, detail=PASSKEY_SSO_ONLY_DETAIL)
        options = await PasskeyService(db).generate_registration_options(invited_user.id)
    except (InviteConsumeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))

    return SetupPasskeyOptionsResponse(
        registration_token=request.token,
        options=options,
        expires_in=300,
    )


@router.post("/register-from-invite/passkey/verify", response_model=SetupPasskeyVerifyResponse)
async def register_from_invite_passkey_verify(
    request: InvitePasskeyVerifyRequest,
    response: Response,
    db: DbSession,
) -> SetupPasskeyVerifyResponse:
    """Complete invite registration by verifying a passkey and logging the user in."""
    import json

    from src.services.passkey_service import PasskeyService

    invite_svc = UserInviteService(db)
    try:
        _, invited_user = await invite_svc.get_valid_invite_user(token=request.token)
        if not await OAuthConfigService(db).is_passkey_allowed_for(invited_user):
            raise HTTPException(status_code=403, detail=PASSKEY_SSO_ONLY_DETAIL)
        passkey_service = PasskeyService(db)
        await passkey_service.verify_registration(
            user_id=invited_user.id,
            credential_json=json.dumps(request.credential),
            device_name=request.device_name,
        )
        registered = await invite_svc.consume(token=request.token)
        await db.commit()
    except (InviteConsumeError, ValueError) as e:
        raise HTTPException(status_code=400, detail=str(e))

    login = await _generate_login_tokens(registered, db, response, sign_in_method="passkey")
    return SetupPasskeyVerifyResponse(
        user_id=str(registered.id),
        email=registered.email,
        access_token=login.access_token or "",
        refresh_token=login.refresh_token or "",
    )


@router.get("/magic-link/settings")
async def get_magic_login_admin_settings(user: CurrentActiveUser, db: DbSession) -> MagicLoginSettings:
    if not user.is_platform_admin or user.auth_session_id is None or is_browser_impersonation(user):
        raise HTTPException(status_code=403, detail="Platform admin sign-in required")
    return await get_magic_login_settings(db)


@router.put("/magic-link/settings")
async def update_magic_login_admin_settings(
    body: MagicLoginSettingsUpdate, user: CurrentActiveUser, db: DbSession,
) -> MagicLoginSettings:
    before = await get_magic_login_admin_settings(user, db)
    if body.enabled and before.unavailable_reason is not None:
        raise HTTPException(status_code=409, detail=before.unavailable_reason)
    await save_magic_login_settings(db, body.enabled, user.email)
    await emit_audit(
        db,
        "settings.magic_login.update",
        resource_type="system_config",
        details={"before": {"enabled": before.enabled}, "after": {"enabled": body.enabled}},
    )
    await db.commit()
    return MagicLoginSettings(enabled=body.enabled, unavailable_reason=before.unavailable_reason)


@router.post("/magic-link/presentation")
async def magic_login_presentation(
    body: MagicLoginRedeemRequest, request: Request, response: Response, db: DbSession,
) -> MagicLoginPresentation:
    if not await is_magic_login_enabled(db):
        raise HTTPException(404)
    if request.headers.get("origin") != get_settings().public_url.rstrip("/"):
        raise HTTPException(403, "Sign-in link is unavailable")
    await auth_limiter.check("magic_login_presentation", get_client_ip(request))
    response.headers["Cache-Control"] = "no-store"
    return await read_magic_login_presentation(db, body.token.get_secret_value())


@router.post("/magic-link/redeem")
async def redeem_magic_login_link(
    body: MagicLoginRedeemRequest, request: Request, response: Response, db: DbSession,
) -> MagicLoginRedeemResponse:
    if not await is_magic_login_enabled(db):
        raise HTTPException(404)
    if (
        request.headers.get("origin") != get_settings().public_url.rstrip("/")
        or IMPERSONATION_COOKIE_NAME in request.cookies
    ):
        raise HTTPException(403, "Sign-in link is unavailable")
    await auth_limiter.check("magic_login_redeem", get_client_ip(request))
    try:
        tokens, path, user = await redeem_magic_login(db, body.token.get_secret_value())
    except (MagicLoginUnavailable, HumanSessionUnavailable):
        raise HTTPException(401, "Sign-in link is unavailable") from None
    await db.commit()
    set_auth_cookies(response, tokens.access_token, tokens.refresh_token)
    response.headers["Cache-Control"] = "no-store"
    await emit_user_signed_in(UserPublic.model_validate(user), method="magic_link")
    return MagicLoginRedeemResponse(redirect_path=path)
