"""
OAuth Provider Client
Handles HTTP communication with OAuth providers for token exchange and refresh
"""

import asyncio
import base64
from collections.abc import Callable
import logging
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any
from urllib.parse import quote_plus
from uuid import UUID

import aiohttp
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from sqlalchemy import select

from src.core.security import decrypt_secret, encrypt_secret

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.models.contracts.oauth import UpdateOAuthConnectionRequest
    from src.models.orm.oauth import OAuthProvider, OAuthToken

logger = logging.getLogger(__name__)


class OAuthProviderConfigurationError(ValueError):
    """Safe, actionable validation failure for OAuth provider configuration."""


def validate_private_key_jwt_configuration(
    private_key: str,
    certificate: str | None,
    signing_algorithm: str,
) -> None:
    """Validate private_key_jwt material without retaining or logging it."""
    if signing_algorithm not in {"RS256", "PS256"}:
        raise ValueError("Choose RS256 or PS256 as the signing algorithm.")
    try:
        key = serialization.load_pem_private_key(private_key.encode(), password=None)
    except TypeError as exc:
        raise ValueError("Choose an unencrypted PEM private key.") from exc
    except (ValueError, UnsupportedAlgorithm) as exc:
        raise ValueError("Choose a valid PEM private key.") from exc
    if not isinstance(key, RSAPrivateKey):
        raise ValueError("Choose an RSA private key.")
    if key.key_size < 2048:
        raise ValueError("The RSA private key must be at least 2048 bits.")
    if certificate:
        try:
            cert = x509.load_pem_x509_certificate(certificate.encode())
        except ValueError as exc:
            raise ValueError("Choose a valid public certificate in PEM format.") from exc
        if cert.public_bytes(serialization.Encoding.PEM).strip() != certificate.replace("\r\n", "\n").strip().encode():
            raise ValueError("Upload only a single public PEM certificate")
        key_public = key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        cert_public = cert.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        if key_public != cert_public:
            raise ValueError("The certificate does not match the private key. Choose a matching pair.")


def certificate_expiry(certificate: str | None) -> datetime | None:
    if not certificate:
        return None
    try:
        return x509.load_pem_x509_certificate(certificate.encode()).not_valid_after_utc
    except ValueError:
        # An invalid imported certificate must not prevent opening the editor.
        return None


def certificate_thumbprint(certificate: str | None) -> str | None:
    """Return RFC 8705's base64url SHA-256 certificate thumbprint."""
    if not certificate:
        return None
    cert = x509.load_pem_x509_certificate(certificate.encode())
    digest = cert.fingerprint(hashes.SHA256())
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def client_assertion_factory(
    *, client_id: str, audience: str, private_key: str, algorithm: str,
    key_id: str | None, certificate: str | None,
) -> Callable[[], str]:
    """Bind one credential and mint a short-lived assertion for each HTTP attempt."""
    from functools import partial

    from src.services.oauth_client_assertion import encode_client_assertion

    return partial(
        encode_client_assertion, client_id=client_id, token_endpoint=audience,
        private_key=private_key, alg=algorithm, kid=key_id,
        certificate_thumbprint=certificate_thumbprint(certificate), lifetime_seconds=60,
    )


def apply_private_key_update(
    provider: "OAuthProvider", request: "UpdateOAuthConnectionRequest", *, uses_key: bool
) -> bool:
    """Apply only the signing settings. Return whether existing tokens must be retired."""
    if not uses_key:
        if provider.token_endpoint_auth_method != "private_key_jwt":
            return False
        provider.token_endpoint_auth_method = "client_secret_post"
        provider.encrypted_private_key = None
        provider.certificate = provider.key_id = provider.assertion_audience = None
        provider.signing_algorithm = "RS256"
        return True

    fields = request.model_fields_set
    certificate = request.certificate if "certificate" in fields else provider.certificate
    algorithm = request.signing_algorithm or provider.signing_algorithm
    private_key = request.private_key
    if private_key is None:
        if not provider.encrypted_private_key:
            raise OAuthProviderConfigurationError("Upload a private key for Private Key JWT.")
        if certificate != provider.certificate:
            private_key = decrypt_secret(provider.encrypted_private_key.decode())
    if private_key is not None:
        try:
            validate_private_key_jwt_configuration(private_key, certificate, algorithm)
        except ValueError as exc:
            raise OAuthProviderConfigurationError(str(exc)) from None

    changed = (
        provider.token_endpoint_auth_method != "private_key_jwt"
        or request.private_key is not None
        or certificate != provider.certificate
        or algorithm != provider.signing_algorithm
        or any(
            (getattr(request, field) or None) != (getattr(provider, field) or None)
            for field in ("key_id", "assertion_audience", "audience") if field in fields
        )
        or any(
            getattr(request, field) is not None and getattr(request, field) != getattr(provider, field)
            for field in ("client_id", "token_url", "scopes")
        )
    )
    provider.token_endpoint_auth_method = "private_key_jwt"
    provider.encrypted_client_secret = b""
    if request.private_key:
        provider.encrypted_private_key = encrypt_secret(request.private_key).encode()
    if certificate != provider.certificate and provider.certificate_rotation:
        # A manually supplied certificate has its own registration. Never
        # activate a pending replacement or retire a key from the previous pair.
        provider.certificate_rotation = {"object_id": provider.certificate_rotation["object_id"]}
    provider.certificate = certificate
    provider.signing_algorithm = algorithm
    if "key_id" in fields:
        provider.key_id = request.key_id
    if "assertion_audience" in fields:
        provider.assertion_audience = request.assertion_audience
    if "audience" in fields:
        provider.audience = request.audience
    return changed


def resolve_url_template(
    url: str,
    entity_id: str | None = None,
    defaults: dict[str, str] | None = None
) -> str:
    """
    Replace {placeholders} in URL with values.
    Falls back to defaults if value not provided.

    Args:
        url: URL template with {placeholder} syntax
        entity_id: Value for {entity_id} placeholder
        defaults: Default values for placeholders when not provided
                 Example: {"entity_id": "common"}

    Returns:
        URL with placeholders resolved

    Examples:
        >>> resolve_url_template(
        ...     "https://login.microsoftonline.com/{entity_id}/oauth2/v2.0/token",
        ...     entity_id="tenant-123"
        ... )
        'https://login.microsoftonline.com/tenant-123/oauth2/v2.0/token'

        >>> resolve_url_template(
        ...     "https://login.microsoftonline.com/{entity_id}/oauth2/v2.0/token",
        ...     defaults={"entity_id": "common"}
        ... )
        'https://login.microsoftonline.com/common/oauth2/v2.0/token'
    """
    if not url:
        return url

    # Check if URL contains any placeholders
    if "{" not in url:
        return url

    result = url
    defaults = defaults or {}

    # Find all placeholders in the URL
    placeholders = re.findall(r"\{(\w+)\}", url)

    for placeholder in placeholders:
        # Determine the replacement value
        replacement = None

        if placeholder == "entity_id" and entity_id:
            replacement = entity_id
        elif placeholder in defaults:
            replacement = defaults[placeholder]
        else:
            logger.warning(
                f"URL placeholder {{{placeholder}}} has no value or default, leaving unresolved"
            )
            continue

        # Replace the placeholder
        result = result.replace(f"{{{placeholder}}}", replacement)

    return result


def append_query_params(url: str, params: dict[str, Any]) -> str:
    """
    Append query parameters to a URL, preserving any existing query string.

    Uses ``&`` as the separator when the URL already contains ``?``, and ``?``
    otherwise. This matters for authorize URLs that bake provider-specific
    flags into the configured template (e.g. Google's ``access_type=offline``
    or Microsoft's ``prompt=login``) — without this, a naive ``f"{url}?{...}"``
    produces ``...?baked=1?client_id=...`` which providers reject.

    Args:
        url: Base URL, with or without an existing query string.
        params: Mapping of parameter names to values to append.

    Returns:
        URL with the new parameters appended.

    Examples:
        >>> append_query_params("https://example.com/auth", {"client_id": "abc"})
        'https://example.com/auth?client_id=abc'

        >>> append_query_params(
        ...     "https://accounts.google.com/o/oauth2/v2/auth?access_type=offline",
        ...     {"client_id": "abc"},
        ... )
        'https://accounts.google.com/o/oauth2/v2/auth?access_type=offline&client_id=abc'
    """
    from urllib.parse import urlencode

    if not params:
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}{urlencode(params)}"


class _InvalidOAuthTokenLifetime(ValueError):
    """The provider supplied a lifetime we cannot store as an expiry."""


class OAuthProviderClient:
    """
    Client for interacting with OAuth 2.0 providers

    Features:
    - Token exchange (authorization code → access token)
    - Token refresh (refresh token → new access token)
    - Client credentials flow
    - Retry logic with exponential backoff
    - Timeout handling
    """

    def __init__(self, timeout: int = 10, max_retries: int = 3, *, client_secret_basic: bool = False):
        """
        Initialize OAuth provider client

        Args:
            timeout: Request timeout in seconds (default: 10)
            max_retries: Maximum number of retry attempts (default: 3)
        """
        self.client_secret_basic = client_secret_basic
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.max_retries = max_retries
        logger.debug(f"OAuthProviderClient initialized (timeout={timeout}s, max_retries={max_retries})")

    async def exchange_code_for_token(
        self,
        token_url: str,
        code: str,
        client_id: str,
        client_secret: str | None,
        redirect_uri: str,
        scopes: str | None = None,
        audience: str | None = None,
        code_verifier: str | None = None,
        resource: str | None = None,
    ) -> tuple[bool, dict]:
        """
        Exchange authorization code for access token (authorization code flow)

        Args:
            token_url: OAuth provider's token endpoint
            code: Authorization code from OAuth callback
            client_id: OAuth client ID
            client_secret: OAuth client secret (optional, omit for PKCE flow)
            redirect_uri: Redirect URI used in authorization request

        Returns:
            Tuple of (success, result_dict)
            - If success: result_dict contains token data
            - If failure: result_dict contains error information
        """
        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": redirect_uri
        }

        if code_verifier:
            payload["code_verifier"] = code_verifier
        if resource:
            payload["resource"] = resource

        # Only include client_secret if provided (PKCE flow omits this)
        if client_secret:
            payload["client_secret"] = client_secret

        if audience:
            payload["audience"] = audience

        if scopes:
            payload["scope"] = scopes

        return await self._make_token_request(token_url, payload)

    async def refresh_access_token(
        self,
        token_url: str,
        refresh_token: str,
        client_id: str,
        client_secret: str | None,
        scopes: str | None = None,
        audience: str | None = None,
        resource: str | None = None,
    ) -> tuple[bool, dict]:
        """
        Refresh access token using refresh token

        Args:
            token_url: OAuth provider's token endpoint
            refresh_token: Refresh token
            client_id: OAuth client ID
            client_secret: OAuth client secret (optional, omit for PKCE flow)

        Returns:
            Tuple of (success, result_dict)
        """
        payload = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id
        }

        # Only include client_secret if provided (PKCE flow omits this)
        if client_secret:
            payload["client_secret"] = client_secret

        if resource:
            payload["resource"] = resource

        if audience:
            payload["audience"] = audience

        if scopes:
            payload["scope"] = scopes

        return await self._make_token_request(token_url, payload)

    async def get_client_credentials_token(
        self,
        token_url: str,
        client_id: str,
        client_secret: str | None = None,
        scopes: str = "",
        audience: str | None = None,
        *,
        client_assertion_factory: Callable[[], str] | None = None,
    ) -> tuple[bool, dict]:
        """
        Get token using client credentials flow (service-to-service)

        Args:
            token_url: OAuth provider's token endpoint
            client_id: OAuth client ID
            client_secret: OAuth client secret
            scopes: Space or comma-separated list of scopes

        Returns:
            Tuple of (success, result_dict)
        """
        payload = {
            "grant_type": "client_credentials",
            "client_id": client_id,
        }
        if client_assertion_factory:
            payload["client_assertion_type"] = (
                "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
            )
        elif client_secret:
            payload["client_secret"] = client_secret
        else:
            raise ValueError("client credentials require client_secret or client_assertion")

        if scopes:
            # Normalize scopes to space-separated (OAuth 2.0 standard)
            payload["scope"] = scopes.replace(",", " ")

        if audience:
            payload["audience"] = audience

        logger.info("Requesting client credentials token")

        if client_assertion_factory:
            return await self._make_token_request(
                token_url,
                lambda: {**payload, "client_assertion": client_assertion_factory()},
                redact_provider_errors=True,
            )

        return await self._make_token_request(token_url, payload)

    async def _make_token_request(
        self,
        token_url: str,
        payload: dict | Callable[[], dict],
        *,
        redact_provider_errors: bool = False,
    ) -> tuple[bool, dict]:
        """
        Make token request with retry logic

        Args:
            token_url: Token endpoint URL
            payload: Request payload

        Returns:
            Tuple of (success, result_dict)
        """
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        if self.client_secret_basic:
            if callable(payload) or not payload.get("client_id") or not payload.get("client_secret"):
                return False, {"error": "invalid_client"}
            # RFC 6749 section 2.3.1 encodes both components before HTTP Basic.
            payload = payload.copy()
            headers["Authorization"] = aiohttp.BasicAuth(
                quote_plus(payload.pop("client_id")), quote_plus(payload.pop("client_secret")),
            ).encode()
        # Resolved endpoints and HTTP exceptions can include private connection values.
        # Keep diagnostics to status, attempt counts and exception categories.
        last_error = None

        for attempt in range(self.max_retries):
            try:
                request_payload = payload() if callable(payload) else payload
                # Create connector with proper cleanup settings
                connector = aiohttp.TCPConnector(force_close=True)
                async with aiohttp.ClientSession(timeout=self.timeout, connector=connector) as session:
                    async with session.post(
                        token_url,
                        data=request_payload,
                        headers=headers, allow_redirects=False,
                    ) as response:
                        response_data = await response.json()

                        # Success (2xx status codes)
                        if 200 <= response.status < 300:
                            logger.info(f"Token request successful (status={response.status})")

                            # Parse token response
                            result = self._parse_token_response(response_data)
                            return (True, result)

                        # Client errors (4xx) - don't retry
                        elif 400 <= response.status < 500:
                            error_msg = "Token endpoint rejected client assertion" if redact_provider_errors else response_data.get("error_description") or response_data.get("error") or f"HTTP {response.status}"
                            logger.error("Token endpoint rejected request (HTTP %s)", response.status)
                            return (False, {
                                "error": (
                                    "client_assertion_rejected"
                                    if redact_provider_errors
                                    else response_data.get("error", "client_error")
                                ),
                                "error_description": error_msg,
                                "status_code": response.status
                            })

                        # Server errors (5xx) - retry
                        else:
                            error_msg = f"Server error: HTTP {response.status}"
                            logger.warning(f"Token request failed: {error_msg} (attempt {attempt + 1}/{self.max_retries})")
                            last_error = error_msg

                            if attempt < self.max_retries - 1:
                                # Exponential backoff: 1s, 2s, 4s
                                wait_time = 2 ** attempt
                                await asyncio.sleep(wait_time)
                                continue

            except _InvalidOAuthTokenLifetime as e:
                logger.warning("OAuth token exchange returned an invalid lifetime")
                return (False, {
                    "error": "invalid_token_response",
                    "error_description": str(e),
                })

            except aiohttp.ClientError as e:
                logger.warning(
                    "OAuth token request failed (%s, attempt %d/%d)",
                    type(e).__name__, attempt + 1, self.max_retries,
                )
                last_error = "Network error contacting the OAuth provider"

                if attempt < self.max_retries - 1:
                    wait_time = 2 ** attempt
                    await asyncio.sleep(wait_time)
                    continue

            except TimeoutError:
                logger.warning(f"Token request timed out (attempt {attempt + 1}/{self.max_retries})")
                last_error = "Request timed out"

                if attempt < self.max_retries - 1:
                    wait_time = 2 ** attempt
                    await asyncio.sleep(wait_time)
                    continue

            except Exception as e:
                logger.error("Unexpected OAuth token request error (%s)", type(e).__name__)
                return (False, {
                    "error": "unexpected_error",
                    "error_description": "Client assertion token request failed" if redact_provider_errors else "Unexpected error contacting the OAuth provider"
                })

        # All retries exhausted
        logger.error("OAuth token request failed after %d attempts", self.max_retries)
        return (False, {
            "error": "max_retries_exceeded",
            "error_description": f"Failed after {self.max_retries} attempts: {last_error}"
        })

    def _parse_token_response(self, response_data: dict) -> dict:
        """
        Parse OAuth token response and calculate expiration.

        Pass-through by default: every field the provider returned is preserved
        on the result dict so downstream code (entity_id capture, picker
        enumeration) can see id_token, realmId, team.*, and anything else
        provider-specific. Only ``expires_at`` is derived (from ``expires_in``)
        and the standard fields are surfaced as explicit keys with their
        documented defaults. The picker/extractor apply their own deny-list
        scrubbing — we don't drop fields here.
        """
        result: dict = dict(response_data)
        result["access_token"] = response_data.get("access_token")
        result["token_type"] = response_data.get("token_type", "Bearer")
        result["refresh_token"] = response_data.get("refresh_token")
        result["scope"] = response_data.get("scope", "")

        # The provider supplies expires_in only in the exchange response.
        # Truncate fractional seconds so we never extend the token's lifetime.
        expires_in = response_data.get("expires_in")
        issued_at = datetime.now(timezone.utc)
        if expires_in is None:
            logger.warning("OAuth response missing expires_in, defaulting to 1 hour")
            expires_in = 3600
        try:
            lifetime = Decimal(str(expires_in))
            max_seconds = (datetime.max.replace(tzinfo=timezone.utc) - issued_at) // timedelta(seconds=1)
            if not lifetime.is_finite() or not 0 <= lifetime < max_seconds + 1:
                raise ValueError
            result["expires_at"] = issued_at + timedelta(seconds=int(lifetime))
        except (InvalidOperation, ValueError) as exc:
            raise _InvalidOAuthTokenLifetime("OAuth provider returned an invalid expires_in value") from exc

        # Log refresh token presence at INFO level for debugging
        if result['refresh_token'] is not None:
            logger.info("✓ Token response includes refresh_token")
        else:
            logger.info("✗ Token response does NOT include refresh_token (will use fallback if available)")

        logger.debug(f"Parsed token response: expires_at={result['expires_at']}, has_refresh={result['refresh_token'] is not None}")

        return result


# =============================================================================
# Shared OAuth refresh primitives
#
# These helpers are the single source of truth for OAuth token refresh used
# by all three refresh entry points:
#   - the scheduler (src/jobs/schedulers/oauth_token_refresh.py)
#   - the SDK endpoint (src/routers/cli.py:sdk_integrations_refresh_token)
#   - the connections router (src/routers/oauth_connections.py:refresh_token)
#
# The {entity_id} URL placeholder fallback lives in exactly one place here
# (build_token_refresh_context) so the three sites cannot drift.
# =============================================================================


async def get_url_resolution_defaults(
    db: "AsyncSession",
    provider: "OAuthProvider",
) -> dict[str, str]:
    """
    Build the ``defaults`` dict for :func:`resolve_url_template` from a
    provider and its linked integration.

    This is the shared helper used by non-refresh OAuth URL resolution paths
    (authorize URL building, callback token exchange). Refresh paths should
    use :func:`build_token_refresh_context` instead, which also carries the
    encrypted secrets and token metadata.

    Resolves ``{entity_id}`` via the integration fallback chain
    (``default_entity_id`` → ``entity_id``). Note that the authorize/callback
    flows don't have an org context, so the org-mapping lookup is skipped.
    """
    from src.models.orm import Integration

    defaults: dict[str, str] = (
        dict(provider.token_url_defaults) if provider.token_url_defaults else {}
    )

    if provider.integration_id:
        result = await db.execute(
            select(Integration).where(Integration.id == provider.integration_id)
        )
        integration = result.scalar_one_or_none()
        if integration:
            resolved = integration.default_entity_id or integration.entity_id
            if resolved:
                defaults["entity_id"] = resolved

    return defaults


async def build_token_refresh_context(
    db: "AsyncSession",
    provider: "OAuthProvider",
    token: "OAuthToken | None" = None,
    org_id: UUID | None = None,
) -> dict[str, Any]:
    """
    Build the token context dict consumed by ``refresh_oauth_token_http``.

    Handles ``{entity_id}`` URL placeholder resolution with the canonical,
    token-bound fallback chain:

      1. the integration mapping directly linked to ``token.id``
      2. the integration mapping for the selected token's organization, or
         the explicit organization when no token has been selected
      3. integration defaults for a global token or a caller-authorized
         client-credentials acquisition without a selected token

    The resolved value is injected into the returned ``token_url_defaults``
    dict under the ``entity_id`` key so ``resolve_url_template`` picks it up
    via the ``defaults`` path (keeping all three refresh sites on the same
    signature).

    Args:
        db: Active async session (used to load the linked integration and,
            if ``org_id`` is set, the org mapping).
        provider: The ``OAuthProvider`` being refreshed.
        token: Optional stored ``OAuthToken``. Its ID and organization bind
            tenant resolution for every flow; its refresh token is additionally
            required for authorization_code flows.
        org_id: Optional caller-authorized organization context. It supplies
            credential scope only when no token has been selected; otherwise
            the selected token's organization (including global ``None``) is
            authoritative.

    Returns:
        A dict matching the shape ``refresh_oauth_token_http`` expects.
    """
    from src.models.orm import Integration, IntegrationMapping

    token_url_defaults: dict[str, str] = (
        dict(provider.token_url_defaults) if provider.token_url_defaults else {}
    )

    token_org_id = token.organization_id if token is not None else None
    # ``org_id`` proves which scope the caller was authorized to request. Once
    # a token is selected, its stored organization is the credential scope.
    # In particular, NULL is an intentional global scope rather than missing
    # context that may be replaced by the caller's organization.
    effective_org_id = token_org_id if token is not None else org_id
    tenant_context_mismatch = (
        token_org_id is not None
        and org_id is not None
        and token_org_id != org_id
    )

    personal_grant = (
        provider.integration_id is not None
        and provider.oauth_flow_type == "authorization_code"
        and token is not None and token.personal_destination is not None
    )
    # A fresh client-credentials acquisition uses configured defaults; it
    # does not repurpose an existing organization-bound credential.
    is_acquisition = token is None and provider.oauth_flow_type == "client_credentials"
    resolved_entity_id: str | None = None
    if provider.integration_id and not tenant_context_mismatch and not personal_grant:
        # 1. A mapping that explicitly references this token is the strongest
        # source. Constrain it to the token's effective tenant so a stale or
        # inconsistent cross-tenant link cannot influence URL resolution.
        if token is not None:
            direct_mapping_query = select(IntegrationMapping).where(
                IntegrationMapping.integration_id == provider.integration_id,
                IntegrationMapping.oauth_token_id == token.id,
            )
            if effective_org_id is None:
                direct_mapping_query = direct_mapping_query.where(
                    IntegrationMapping.organization_id.is_(None)
                )
            else:
                direct_mapping_query = direct_mapping_query.where(
                    IntegrationMapping.organization_id == effective_org_id
                )
            direct_mapping_result = await db.execute(direct_mapping_query)
            direct_mapping = direct_mapping_result.scalar_one_or_none()
            if direct_mapping and direct_mapping.entity_id:
                resolved_entity_id = direct_mapping.entity_id

        # 2. Fall back to the mapping for the effective tenant. This supports
        # legacy rows whose mapping predates the oauth_token_id link.
        if resolved_entity_id is None and effective_org_id is not None:
            mapping_result = await db.execute(
                select(IntegrationMapping).where(
                    IntegrationMapping.integration_id == provider.integration_id,
                    IntegrationMapping.organization_id == effective_org_id,
                )
            )
            mapping = mapping_result.scalar_one_or_none()
            if mapping and mapping.entity_id:
                resolved_entity_id = mapping.entity_id

        # Shared defaults remain valid for new, authorized acquisitions.
        # Existing org-bound tokens must retain their own tenant context.
        if resolved_entity_id is None and (effective_org_id is None or is_acquisition):
            integration_result = await db.execute(
                select(Integration).where(Integration.id == provider.integration_id)
            )
            integration = integration_result.scalar_one_or_none()
            if integration:
                resolved_entity_id = (
                    integration.default_entity_id or integration.entity_id
                )

    context_error: str | None = None
    if tenant_context_mismatch:
        token_url_defaults.pop("entity_id", None)
        context_error = "OAuth token organization does not match refresh context"
    elif resolved_entity_id:
        token_url_defaults["entity_id"] = resolved_entity_id
    elif effective_org_id is not None and provider.integration_id and not is_acquisition and not personal_grant:
        token_url_defaults.pop("entity_id", None)
        if provider.token_url and "{entity_id}" in provider.token_url:
            context_error = (
                "Tenant-scoped OAuth token has no matching integration mapping "
                "entity_id"
            )

    client_id = provider.client_id
    encrypted_secret = provider.encrypted_client_secret
    method = (provider.provider_metadata or {}).get("token_endpoint_auth_method")
    source_id = (provider.provider_metadata or {}).get("assertion_source_id")
    if source_id and provider.integration_id is None:
        context_error = "Workload JWT requires an integration owner."
    kind = "integration"
    mcp_connection = None
    resource_url = None
    if token is not None and provider.integration_id is None and provider.oauth_flow_type == "client_credentials":
        from src.models.orm.external_mcp import MCPConnection, MCPServer

        bindings = (
            await db.execute(
                select(MCPConnection, MCPServer.oauth_provider_id, MCPServer.server_url)
                .join(MCPServer, MCPServer.id == MCPConnection.server_id)
                .where(MCPConnection.service_oauth_token_id == token.id)
            )
        ).all()
        if bindings:
            mcp_connection, bound_provider_id, template_url = bindings[0]
            resource_url = mcp_connection.server_url_override or template_url
            if (
                len(bindings) != 1
                or mcp_connection.organization_id != token.organization_id
                or token.user_id is not None
                or bound_provider_id != provider.id
                or (token.mcp_workload_owner_id is not None and (
                    token.mcp_workload_owner_id != mcp_connection.id or not mcp_connection.assertion_source_id
                ))
                or (mcp_connection.assertion_source_id and (
                    token.mcp_workload_owner_id != mcp_connection.id
                    or mcp_connection.assertion_resource_url != resource_url
                ))
            ):
                context_error = "Invalid or ambiguous MCP service token binding."
            kind = "mcp"
            client_id = mcp_connection.client_id
            encrypted_secret = mcp_connection.encrypted_client_secret
            method = mcp_connection.token_endpoint_auth_method
            source_id = mcp_connection.assertion_source_id
        elif token.mcp_workload_owner_id is not None:
            context_error = "Workload JWT service token has no MCP connection binding."

    token_url = provider.token_url
    scopes = provider.scopes
    audience = provider.audience
    resource = None
    if personal_grant and token is not None and provider.integration_id is not None and not context_error:
        from shared.sdk_integrations import IntegrationServiceError, resolve_personal_oauth_destination
        from src.repositories.integrations import IntegrationsRepository
        from src.services.oauth_client_metadata import integration_client_id

        repo = IntegrationsRepository(db)
        integration = await repo.get_integration_by_id(provider.integration_id)
        definition = await repo.get_definition_by_id(provider.integration_id)
        if (
            not token.user_id or token.provider_id != provider.id
            or not integration or not definition or not definition.allow_personal_connections
            or not integration.oauth_provider or integration.oauth_provider.id != provider.id
        ):
            context_error = "This personal connection is no longer available."
        else:
            mapping = (
                await repo.get_mapping_by_org(integration.id, effective_org_id)
                if effective_org_id is not None
                else None
            )
            try:
                destination, fingerprint = await resolve_personal_oauth_destination(
                    db, definition=definition, integration=integration, mapping=mapping,
                    organization_id=effective_org_id, personal_values=token.personal_field_values or {},
                )
                if token.personal_destination != fingerprint:
                    raise ValueError("Destination changed")
            except (IntegrationServiceError, ValueError):
                context_error = "Personal connection settings changed. Reconnect to continue."
            else:
                token_url, scopes, audience = destination["token_url"], destination["scopes"], destination["audience"]
                token_url_defaults = {}
                if client_id == integration_client_id(integration.id):
                    resource, audience = audience, None
                    if encrypted_secret:
                        context_error = "A public OAuth client cannot have a client secret."
    # Pre-destination MCP grants still belong to an organization-specific
    # client. Never refresh them with the server template's placeholder.
    if token is not None and provider.integration_id is None and (
        token.mcp_destination
        or (provider.oauth_flow_type == "authorization_code" and provider.client_id == "__mcp_per_connection__")
    ):
        from src.models.orm.external_mcp import MCPConnection, UserMCPCredential
        from src.services.mcp_client.destination import bound_destination

        query = select(MCPConnection).where(MCPConnection.organization_id == token.organization_id)
        if token.user_id is not None:
            query = query.join(UserMCPCredential, UserMCPCredential.connection_id == MCPConnection.id).where(
                UserMCPCredential.user_id == token.user_id, UserMCPCredential.oauth_token_id == token.id,
            )
        else:
            query = query.where(MCPConnection.service_oauth_token_id == token.id)
        linked = (await db.execute(query)).scalar_one_or_none()
        if linked is None:
            context_error = "MCP token is no longer connected."
        else:
            try:
                target = await bound_destination(db, linked, token, provider)
            except ValueError:
                context_error = "MCP connection settings changed. Reconnect to continue."
            else:
                client_id = linked.client_id
                method = linked.token_endpoint_auth_method
                encrypted_secret = linked.encrypted_client_secret
                token_url, scopes, audience = target.token_url, target.scopes, target.audience
                resource_url = target.url
                mcp_connection = linked
                kind = "mcp"

    key_settings = {}
    if provider.oauth_flow_type == "client_credentials" and not source_id and kind == "integration":
        method = provider.token_endpoint_auth_method
        if method == "private_key_jwt":
            key_settings = {
                "encrypted_private_key": provider.encrypted_private_key,
                "certificate": provider.certificate,
                "signing_algorithm": provider.signing_algorithm,
                "key_id": provider.key_id,
                "assertion_audience": provider.assertion_audience,
            }
    return {
        "token_id": token.id if token else None,
        "provider_id": provider.id,
        "token_updated_at": token.updated_at if token else None,
        "mcp_connection_id": mcp_connection.id if mcp_connection else None,
        "mcp_resource_url": resource_url,
        "token_endpoint_auth_method": method,
        "resource": resource,
        "mcp_updated_at": mcp_connection.updated_at if mcp_connection else None,
        "assertion_source_id": source_id,
        "assertion_target_kind": kind,
        "organization_id": effective_org_id,
        "provider_name": provider.provider_name,
        "oauth_flow_type": provider.oauth_flow_type,
        "client_id": client_id,
        "encrypted_client_secret": encrypted_secret,
        "token_url": token_url,
        **key_settings,
        "token_url_defaults": token_url_defaults,
        "scopes": scopes,
        "audience": audience,
        "encrypted_refresh_token": token.encrypted_refresh_token if token else None,
        "context_error": context_error,
    }


async def refresh_oauth_token_http(td: dict[str, Any]) -> dict[str, Any]:
    """
    Execute a single OAuth token refresh over HTTP.

    Does **not** touch the database. Callers supply a context dict built
    by ``build_token_refresh_context`` (or an equivalently-shaped dict for
    the scheduler's batch loop) and handle persistence themselves because
    the three call sites have divergent persistence shapes (cache
    invalidation, repo.store_token vs in-place update, different response
    contracts).

    Handles URL template resolution, client_secret decryption, and the
    ``client_credentials`` vs ``authorization_code`` branching.

    Args:
        td: Token context dict. See ``build_token_refresh_context`` for the
            expected shape.

    Returns:
        An outcome dict with at minimum ``success: bool``. On success, also
        includes ``encrypted_access_token``, ``expires_at``, optionally
        ``encrypted_refresh_token`` and ``scopes``. On failure, includes
        ``error: str``.
    """
    outcome: dict[str, Any] = {
        "token_id": td.get("token_id"),
        "provider_id": td["provider_id"],
        "success": False,
    }

    if td.get("oauth_flow_type") == "workload_identity":
        outcome["error"] = (
            "Workload Identity is SDK managed and does not obtain or refresh OAuth tokens"
        )
        return outcome

    try:
        if td.get("context_error"):
            outcome["error"] = td["context_error"]
            return outcome

        token_endpoint_auth_method = td.get("token_endpoint_auth_method")
        if (
            td["oauth_flow_type"] == "client_credentials"
            and not td.get("assertion_source_id")
            and token_endpoint_auth_method not in {"client_secret_post", "private_key_jwt"}
        ):
            outcome["error"] = "Unsupported token endpoint auth method"
            return outcome

        client_secret: str | None = None
        if td["encrypted_client_secret"] and not td.get("assertion_source_id"):
            raw = td["encrypted_client_secret"]
            client_secret = decrypt_secret(
                raw.decode() if isinstance(raw, bytes) else raw
            )

        if not td["token_url"]:
            outcome["error"] = (
                f"No token URL configured for provider {td['provider_name']}"
            )
            return outcome

        # Resolve URL template placeholders via the defaults dict.
        # entity_id (when present) was injected into token_url_defaults by
        # build_token_refresh_context, so this single call path is shared.
        token_url = resolve_url_template(
            url=td["token_url"],
            defaults=td["token_url_defaults"],
        )

        oauth_client = OAuthProviderClient(client_secret_basic=td.get("token_endpoint_auth_method") == "client_secret_basic")

        if td["oauth_flow_type"] == "client_credentials":
            source_id = td.get("assertion_source_id")
            if source_id:
                from shared.oauth_assertion_sources import AssertionSourceError
                from src.core.database import get_db_context
                from src.services.oauth_assertion_bindings import exchange_bound_source

                try:
                    async with get_db_context() as assertion_db:
                        _, result = await exchange_bound_source(
                            assertion_db,
                            source_id,
                            td["organization_id"],
                            td["assertion_target_kind"],
                            client_id=td["client_id"],
                            token_endpoint=token_url,
                            scope=" ".join(td["scopes"] or []),
                            resource_url=td.get("mcp_resource_url"),
                        )
                except AssertionSourceError as exc:
                    outcome["error"] = str(exc)
                    return outcome
                success = True
            else:
                scopes = " ".join(td["scopes"]) if td["scopes"] else ""
                factory = None
                if token_endpoint_auth_method == "private_key_jwt":
                    raw_key = td.get("encrypted_private_key")
                    if not raw_key:
                        outcome["error"] = "No private key configured for private_key_jwt"
                        return outcome
                    factory = client_assertion_factory(
                        client_id=td["client_id"], audience=td.get("assertion_audience") or token_url,
                        private_key=decrypt_secret(raw_key.decode()), algorithm=td["signing_algorithm"],
                        key_id=td.get("key_id"), certificate=td.get("certificate"),
                    )
                elif not client_secret:
                    outcome["error"] = f"No client secret for client_credentials provider {td['provider_name']}"
                    return outcome
                request_kwargs: dict[str, Any] = {
                    "token_url": token_url,
                    "client_id": td["client_id"],
                    "client_secret": client_secret,
                    "scopes": scopes,
                    "audience": td["audience"],
                }
                if factory:
                    request_kwargs["client_assertion_factory"] = factory
                success, result = await oauth_client.get_client_credentials_token(**request_kwargs)
        else:
            if not td["encrypted_refresh_token"]:
                outcome["error"] = (
                    f"No refresh token for token {td.get('token_id')}"
                )
                return outcome

            raw_refresh = td["encrypted_refresh_token"]
            refresh_token_value = decrypt_secret(
                raw_refresh.decode() if isinstance(raw_refresh, bytes) else raw_refresh
            )
            resource = td.get("mcp_resource_url") or td.get("resource")
            success, result = await oauth_client.refresh_access_token(
                token_url=token_url,
                refresh_token=refresh_token_value,
                **({"resource": resource} if resource else {}),
                client_id=td["client_id"],
                client_secret=client_secret,
                audience=td["audience"],
            )

        if not success:
            if result.get("error") in {"max_retries_exceeded", "temporarily_unavailable", "server_error"} or result.get("status_code") == 429:
                outcome["temporary_failure"] = True
            error_msg = (
                "Token endpoint rejected the private_key_jwt assertion"
                if td.get("token_endpoint_auth_method") == "private_key_jwt"
                else result.get("error_description", result.get("error", "Refresh failed"))
            )
            outcome["error"] = f"Token refresh failed: {error_msg}"
            return outcome

        new_access_token = result.get("access_token")
        if not new_access_token:
            outcome["error"] = (
                f"No access token in refresh response for {td['provider_name']}"
            )
            return outcome

        outcome["success"] = True
        outcome["access_token"] = new_access_token
        outcome["encrypted_access_token"] = encrypt_secret(new_access_token).encode()
        outcome["expires_at"] = result.get("expires_at")

        # Only authorization_code flow rotates refresh tokens
        if td["oauth_flow_type"] != "client_credentials":
            old_refresh = (
                decrypt_secret(
                    td["encrypted_refresh_token"].decode()
                    if isinstance(td["encrypted_refresh_token"], bytes)
                    else td["encrypted_refresh_token"]
                )
                if td["encrypted_refresh_token"]
                else None
            )
            new_refresh = result.get("refresh_token") or old_refresh
            if new_refresh:
                outcome["refresh_token"] = new_refresh
                outcome["encrypted_refresh_token"] = encrypt_secret(
                    new_refresh
                ).encode()

        new_scopes = result.get("scope")
        if new_scopes:
            outcome["scopes"] = new_scopes.split(" ")

        return outcome

    except Exception as e:
        if td.get("assertion_source_id"):
            outcome["error"] = "Could not renew the Workload JWT connection."
            return outcome
        logger.error("OAuth token refresh failed (%s)", type(e).__name__)
        outcome["error"] = "Token refresh failed unexpectedly."
        return outcome


async def get_token_for_org(
    db: "AsyncSession",
    integration_id: UUID,
    org_id: UUID,
) -> "OAuthToken | None":
    """Resolve the OAuth token to use for (integration, org) at workflow runtime.

    Priority:
    1. The integration mapping's ``oauth_token_id`` (per-row connect)
    2. The integration-level token (provider's most-recent token with
       organization_id IS NULL)
    3. None — caller must surface a clear error
    """
    # Function-local imports to match the existing pattern in this module
    # and avoid circular import risk (same pattern as build_token_refresh_context).
    from src.models.orm import OAuthToken
    from src.models.orm.integrations import IntegrationMapping
    from src.models.orm.oauth import OAuthProvider

    # 1. Mapping-scoped token
    mapping_result = await db.execute(
        select(IntegrationMapping).where(
            IntegrationMapping.integration_id == integration_id,
            IntegrationMapping.organization_id == org_id,
        )
    )
    mapping = mapping_result.scalar_one_or_none()
    if mapping and mapping.oauth_token_id:
        token = await db.get(OAuthToken, mapping.oauth_token_id)
        if (
            token
            and token.user_id is None
            and token.personal_destination is None
        ):
            return token

    # 2. Integration-level fallback — most-recent token with organization_id IS NULL
    #    for the provider linked to this integration.
    provider_result = await db.execute(
        select(OAuthProvider).where(OAuthProvider.integration_id == integration_id)
    )
    provider = provider_result.scalar_one_or_none()
    if not provider:
        return None

    fallback_result = await db.execute(
        select(OAuthToken)
        .where(
            OAuthToken.provider_id == provider.id,
            OAuthToken.organization_id.is_(None),
            OAuthToken.user_id.is_(None),
            OAuthToken.personal_destination.is_(None),
        )
        .order_by(OAuthToken.created_at.desc())
    )
    return fallback_result.scalar_one_or_none()
