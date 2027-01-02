"""
OAuth SSO Configuration Router.

API endpoints for managing OAuth SSO provider configurations.
Platform admin only - used in the Settings page.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.auth import Context, CurrentActiveUser
from src.config import get_settings
from src.core.database import get_db
from src.core.log_safety import log_safe
from src.models.contracts.oauth_config import (
    GoogleOAuthConfigRequest,
    MicrosoftOAuthConfigRequest,
    OAuthConfigListResponse,
    OAuthLoginPreference,
    OAuthConfigTestRequest,
    OAuthConfigTestResponse,
    OAuthProviderConfigResponse,
    OAuthSSOProvider,
    OIDCConfigRequest,
    SessionLifetimeUpdate,
)
from src.services.oauth_config_service import (
    OAuthConfigService,
    OAuthConfigValidationError,
    OAuthLoginPreferenceError,
    OAuthProviderConfig,
    OAuthProviderPreferenceConflict,
)
from src.services.authorization.enforce import load_caller, require_permission

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings/oauth", tags=["OAuth SSO Config"])


def _config_response(
    provider: OAuthSSOProvider, config: OAuthProviderConfig
) -> OAuthProviderConfigResponse:
    """Build the response from stored state, never from the request body."""
    return OAuthProviderConfigResponse(
        provider=provider,
        configured=config.is_complete,
        client_id=config.client_id,
        client_secret_set=bool(config.client_secret),
        token_endpoint_auth_method=config.token_endpoint_auth_method,  # type: ignore[arg-type]
        private_key_set=bool(config.private_key),
        private_key_kid=config.private_key_kid,
        private_key_alg=config.private_key_alg,

        trust_email_for_linking=config.trust_email_for_linking if provider == "oidc" else False,

        scopes=config.scopes or [],

        tenant_id=config.tenant_id if provider == "microsoft" else None,
        discovery_url=config.discovery_url if provider == "oidc" else None,
        display_name=config.display_name if provider == "oidc" else None,
    )


async def _save_response(
    service: OAuthConfigService, provider: OAuthSSOProvider
) -> OAuthProviderConfigResponse:
    saved = await service.get_provider_config(provider)
    if saved is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="OAuth configuration did not persist",
        )
    return _config_response(provider, saved)


async def _authorize_oauth_settings(
    ctx: Context, user: CurrentActiveUser, *, write: bool
) -> None:
    caller = await load_caller(ctx.db, user)
    require_permission(caller, "settings.readwrite" if write else "settings.read", None)


def _get_callback_url(request: Request) -> str:
    """Return the deployment-owned OAuth callback URL.

    Prefer ``BIFROST_PUBLIC_URL``; fall back to request headers only for local
    development where no public URL is configured.
    """
    configured = get_settings().public_url.strip()
    if configured:
        return f"{configured.rstrip('/')}/auth/oauth/callback"
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get(
        "x-forwarded-host", request.headers.get("host", "localhost")
    )
    return f"{proto}://{host}/auth/oauth/callback"


@router.get(
    "",
    response_model=OAuthConfigListResponse,
    summary="List OAuth provider configurations",
    description="Get configuration status for all OAuth SSO providers (Platform admin only)",
)
async def list_oauth_configs(
    request: Request,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> OAuthConfigListResponse:
    """
    List all OAuth provider configurations with their status.

    Returns configuration details for Microsoft, Google, and OIDC providers.
    Client secrets are never exposed - only a flag indicating if they are set.
    """
    await _authorize_oauth_settings(ctx, user, write=False)
    service = OAuthConfigService(db)
    providers = await service.get_all_provider_configs()
    login_preference = await service.get_login_preference_for_settings()
    callback_url = _get_callback_url(request)

    return OAuthConfigListResponse(
        providers=providers,
        callback_url=callback_url,
        login_preference=login_preference,
    )


@router.put(
    "/login-preference",
    response_model=OAuthLoginPreference,
    summary="Configure preferred SSO redirect",
    description="Choose whether login should first redirect to a configured SSO provider",
)
async def set_oauth_login_preference(
    preference: OAuthLoginPreference,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> OAuthLoginPreference:
    """Update the platform-wide preferred SSO behavior."""
    await _authorize_oauth_settings(ctx, user, write=True)
    service = OAuthConfigService(db)
    days = await service.get_maximum_session_days()
    if "maximum_session_days" in preference.model_fields_set and preference.maximum_session_days != days:
        raise HTTPException(status_code=409, detail="Session lifetime changed. Reload the settings.")
    preference.maximum_session_days = days
    try:
        result = await service.set_login_preference(
            preference,
            updated_by=user.email,
        )
    except OAuthLoginPreferenceError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    from src.services.audit import emit_audit

    await emit_audit(
        db,
        "settings.oauth.login_policy.update",
        resource_type="settings",
        details=result.model_dump(mode="json"),
    )
    await db.commit()
    return result


@router.patch("/login-preference", response_model=OAuthLoginPreference)
async def update_session_lifetime(
    change: SessionLifetimeUpdate,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> OAuthLoginPreference:
    """Set the maximum lifetime for new human sessions."""
    await _authorize_oauth_settings(ctx, user, write=True)
    caller = await load_caller(ctx.db, user)
    if not caller.is_platform_admin or caller.is_execution_credential:
        raise HTTPException(status_code=403, detail="Only a platform administrator can change session lifetime")
    service = OAuthConfigService(db)
    await service.set_maximum_session_days(change, updated_by=user.email)
    from src.services.audit import emit_audit

    await emit_audit(
        db, "settings.oauth.login_policy.update", resource_type="settings",
        details=change.model_dump(mode="json"),
    )
    result = await service.get_login_preference_for_settings()
    await db.commit()
    return result


@router.get(
    "/{provider}",
    response_model=OAuthProviderConfigResponse,
    summary="Get OAuth provider configuration",
    description="Get configuration for a specific OAuth provider (Platform admin only)",
)
async def get_oauth_config(
    provider: OAuthSSOProvider,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> OAuthProviderConfigResponse:
    """Get configuration for a specific OAuth provider."""
    await _authorize_oauth_settings(ctx, user, write=False)
    service = OAuthConfigService(db)
    config = await service.get_provider_config(provider)

    if config:
        return _config_response(provider, config)

    return OAuthProviderConfigResponse(
        provider=provider,
        configured=False,
    )


@router.put(
    "/microsoft",
    response_model=OAuthProviderConfigResponse,
    summary="Configure Microsoft OAuth",
    description="Set up Microsoft Entra ID (Azure AD) OAuth SSO (Platform admin only)",
)
async def set_microsoft_config(
    config: MicrosoftOAuthConfigRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> OAuthProviderConfigResponse:
    """
    Configure Microsoft Entra ID (Azure AD) OAuth SSO.

    **Setup Instructions:**
    1. Go to Azure Portal > Microsoft Entra ID > App registrations
    2. Create a new registration or select an existing one
    3. Under "Authentication", add a Web platform redirect URI:
       `{your-domain}/auth/oauth/callback`
    4. Under "Certificates & secrets", create a new client secret
    5. Copy the Application (client) ID and secret value

    **Tenant ID Options:**
    - `common` - Any Microsoft account (personal + work/school) - multi-tenant
    - `organizations` - Work/school accounts only
    - `consumers` - Personal Microsoft accounts only
    - Specific tenant ID/domain - Single organization only

    **Required API Permissions:**
    - Microsoft Graph: User.Read (delegated)
    - Microsoft Graph: email (delegated)
    - Microsoft Graph: openid (delegated)
    - Microsoft Graph: profile (delegated)
    """
    await _authorize_oauth_settings(ctx, user, write=True)
    service = OAuthConfigService(db)
    try:
        await service.set_microsoft_config(config, updated_by=user.email, user_id=user.user_id)
    except OAuthConfigValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    await db.commit()

    return await _save_response(service, "microsoft")


@router.put(
    "/google",
    response_model=OAuthProviderConfigResponse,
    summary="Configure Google OAuth",
    description="Set up Google OAuth SSO (Platform admin only)",
)
async def set_google_config(
    config: GoogleOAuthConfigRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> OAuthProviderConfigResponse:
    """
    Configure Google OAuth SSO.

    **Setup Instructions:**
    1. Go to Google Cloud Console > APIs & Services > Credentials
    2. Create an OAuth 2.0 Client ID (Web application type)
    3. Add authorized redirect URI:
       `{your-domain}/auth/oauth/callback`
    4. Copy the Client ID and Client secret

    **OAuth Consent Screen:**
    - Configure the OAuth consent screen if not already done
    - Add scopes: email, profile, openid
    - Set user type (Internal for G Suite, External for any Google account)
    """
    await _authorize_oauth_settings(ctx, user, write=True)
    service = OAuthConfigService(db)
    try:
        await service.set_google_config(config, updated_by=user.email, user_id=user.user_id)
    except OAuthConfigValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    await db.commit()

    return await _save_response(service, "google")


@router.put(
    "/oidc",
    response_model=OAuthProviderConfigResponse,
    summary="Configure OIDC provider",
    description="Set up a generic OIDC provider for SSO (Platform admin only)",
)
async def set_oidc_config(
    config: OIDCConfigRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> OAuthProviderConfigResponse:
    """
    Configure a generic OIDC provider for SSO.

    **Setup Instructions:**
    1. In your OIDC provider (Okta, Auth0, Keycloak, etc.), create a new application
    2. Set the application type to "Web" or "Regular Web Application"
    3. Add the redirect URI:
       `{your-domain}/auth/oauth/callback`
    4. Copy the discovery URL, client ID, and client secret

    **Discovery URL Examples:**
    - Okta: `https://your-org.okta.com/.well-known/openid-configuration`
    - Auth0: `https://your-tenant.auth0.com/.well-known/openid-configuration`
    - Keycloak: `https://your-server/realms/your-realm/.well-known/openid-configuration`

    **Required Scopes:**
    Most OIDC providers should support: openid, email, profile
    """
    await _authorize_oauth_settings(ctx, user, write=True)
    service = OAuthConfigService(db)
    try:
        await service.set_oidc_config(config, updated_by=user.email, user_id=user.user_id)
    except OAuthConfigValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    await db.commit()

    return await _save_response(service, "oidc")


@router.delete(
    "/{provider}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete OAuth provider configuration",
    description="Remove configuration for an OAuth provider (Platform admin only)",
)
async def delete_oauth_config(
    provider: OAuthSSOProvider,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> None:
    """Delete all configuration for a specific OAuth provider."""
    await _authorize_oauth_settings(ctx, user, write=True)
    service = OAuthConfigService(db)
    try:
        deleted = await service.delete_provider_config(
            provider,
            updated_by=user.email,
        )
    except OAuthProviderPreferenceConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    await db.commit()

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"OAuth provider {provider} not found or already deleted",
        )

    logger.info("OAuth config deleted for %s", log_safe(provider), extra={"user_id": user.user_id})


@router.post(
    "/{provider}/test",
    response_model=OAuthConfigTestResponse,
    summary="Test OAuth provider configuration",
    description="Test connectivity to an OAuth provider (Platform admin only)",
)
async def test_oauth_config(
    provider: OAuthSSOProvider,
    ctx: Context,
    user: CurrentActiveUser,
    test_data: OAuthConfigTestRequest | None = None,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> OAuthConfigTestResponse:
    """
    Test OAuth provider configuration by checking the discovery endpoint.

    Can test with:
    - Saved configuration (if no test_data provided)
    - New credentials (if test_data provided) - useful before saving

    The test validates that the discovery endpoint is reachable and returns
    valid OIDC configuration. It does NOT test the actual OAuth flow or the
    token-endpoint client authentication (client_secret_basic/post or
    private_key_jwt); that remains a documented follow-up.
    """
    await _authorize_oauth_settings(ctx, user, write=True)
    service = OAuthConfigService(db)

    test_dict = test_data.model_dump(exclude_none=True) if test_data else None
    result = await service.test_provider_config(provider, test_dict)

    return result
