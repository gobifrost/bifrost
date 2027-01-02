"""Shared business service for SDK ``integrations`` read operations.

Single implementation used by both entry points:

- the HTTP handlers (``api/src/routers/cli.py::sdk_integrations_*``) serving
  external SDK/CLI callers, and
- the same handlers reached by workflow and ``@service`` children over
  the worker-local engine socket
  (``api/src/services/execution/worker_sdk_http.py``).

Both paths share authenticated scope input and resolve it after integration
lookup, preserving the historical missing-name response. They also share the
reach-filtered mapping enumeration, entity-ID lookup boundaries, the
declared-Solution 424, missing integration/mapping nulls, merged configs,
external-user behavior, OAuth token cascade/decryption, and the optional
scope-based token fetch — so HTTP and worker-local results are identical by
construction.

Only the three read operations (``get``, ``list_mappings``, ``get_mapping``)
plus the exact reach-scoped ``find_mapping`` lookup and the mapping mutations
(``upsert_mapping``, ``delete_mapping``) and OAuth token refresh live here. The HTTP handlers
(``api/src/routers/cli.py::sdk_integrations_*``) — whether reached by an
external caller or by a child over the worker-local engine socket — call
these same functions, so results are identical by construction.

Parent-side only: imports SQLAlchemy repositories and the OAuth provider
client. The child never imports this module (it stays DB-free and makes an
HTTP call over the engine socket).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared import access_checks
from shared.execution_provenance import PERSONAL_TOOL_USER_KEY
from src.services.authorization.enforce import external_credential_restrictions
from src.core.log_safety import log_safe
from src.services.authorization.enforce import (
    Caller,
    allows_permission,
    operation_reach,
    permitted_organizations,
    require_permission,
)
from src.services.authorization.reach import OrgReach

logger = logging.getLogger(__name__)


class IntegrationServiceError(Exception):
    """SDK integrations failure with an HTTP-style status.

    Raised by the shared service so the HTTP handler (``HTTPException``)
    and callers reached over the worker-local engine socket read the same status/detail. Currently only used for the
    declared-Solution 424; scope failures arrive as ``ScopeResolutionError``
    from the shared scope resolver, and missing entities are ``None``.
    """

    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        error_type: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.error_type = error_type
        self.metadata = metadata or {}

    def http_detail(self) -> str | dict[str, Any]:
        """Return the legacy string detail or the structured actionable form."""
        if self.error_type is None:
            return self.detail
        return {
            "message": self.detail,
            "error_type": self.error_type,
            "metadata": self.metadata,
        }


def personal_reauth_error(
    *,
    integration_id: UUID,
    connection_name: str,
    requirement_ref: str,
    reason: str,
) -> IntegrationServiceError:
    """Build the stable, user-actionable missing-personal-credential error."""
    return IntegrationServiceError(
        424,
        f"Personal connection required for '{connection_name}'.",
        error_type="needs_reauth",
        metadata={
            "reauth_url": f"/me/connections/integration/{integration_id}/connect",
            "connection_id": str(integration_id),
            "kind": "integration",
            "connection_name": connection_name,
            "reason": reason,
            "requirement_ref": requirement_ref,
        },
    )


async def require_personal_connection_caller(
    caller: Caller, session: AsyncSession | None = None
) -> None:
    """Require a direct user or a tool explicitly authorized for that user.

    A runtime credential alone is not authority to use personal OAuth. The
    live workflow must run for its initiating user, either directly or as an
    interactive or personal routine tool. Other agents, services, embeds,
    workload tokens and unknown provenance fail closed.
    """
    principal = caller.principal
    if (
        principal.embed
        or principal.service_id is not None
        or principal.service_attempt_id is not None
        or principal.workload_credential_id is not None
    ):
        raise IntegrationServiceError(
            424,
            "Personal connections require an interactive signed-in user.",
            error_type="needs_reauth",
        )

    runtime = principal.runtime_authority
    if runtime is None:
        if principal.engine_execution_id is None:
            return
        raise IntegrationServiceError(
            424,
            "Personal connections require a direct signed-in user workflow.",
            error_type="needs_reauth",
        )

    if (
        session is None
        or runtime.kind != "workflow_execution"
        or runtime.acting_user_id != principal.user_id
        or runtime.started_by_user_id != principal.user_id
        or runtime.run_user.user_id != principal.user_id
        or not runtime.run_user.is_active
    ):
        raise IntegrationServiceError(
            424,
            "Personal connections require a direct signed-in user workflow.",
            error_type="needs_reauth",
        )

    from src.services.authorization.runtime import load_execution_provenance

    provenance = await load_execution_provenance(session, runtime)
    if provenance.origin == "human":
        return
    if provenance.origin == "agent":
        from sqlalchemy import select

        from src.models.orm.executions import Execution

        # Only the launch gate stamps this on a live execution. It is never
        # copied from parameters, a parent workflow, or a trigger payload.
        owner = await session.scalar(
            select(Execution.execution_context[PERSONAL_TOOL_USER_KEY].as_string())
            .where(Execution.id == runtime.credential_id)
        )
        if owner == str(principal.user_id):
            return
    raise IntegrationServiceError(
        424,
        "Personal connections require a direct signed-in user workflow.",
        error_type="needs_reauth",
    )


async def resolve_personal_credential_scope(
    session: AsyncSession,
    *,
    definition: Any,
    integration: Any,
    mapping: Any | None,
    organization_id: UUID | None,
    provider_id: UUID,
    user_id: UUID,
) -> UUID | None:
    """Select the only scope allowed to own one user's personal grant.

    Plain templates are user-owned and unscoped. An organization participates
    only when it supplies connection configuration, or when the user already
    has an organization-bound personal grant created by an earlier version.
    """
    if organization_id is None:
        return None
    if mapping is not None:
        overrides = mapping.connection_field_overrides or {}
        provider = integration.oauth_provider
        destination_templates = (
            provider.authorization_url,
            provider.token_url,
            provider.audience,
            *(provider.scopes or []),
        ) if provider is not None else ()
        if overrides or any(
            "{entity_id}" in template
            for template in destination_templates
            if template is not None
        ):
            return organization_id

    from src.repositories.oauth import OAuthTokenRepository
    from src.services.connection_fields import inspect_fields

    fields = await inspect_fields(
        session,
        definition.connection_fields or [],
        organization_id,
        {},
    )
    if any(field.source in {"override", "mapping"} for field in fields):
        return organization_id

    existing = await OAuthTokenRepository(
        session, org_id=organization_id, is_superuser=False
    ).get_exact_personal_for_provider(provider_id, user_id)
    return organization_id if existing is not None else None


async def _resolve_instance(repo: Any, name: str, instance: str | None) -> tuple[Any, Any] | None:
    """Resolve a public definition name and optional instance key to one row."""
    definition = await repo.get_integration_by_name(name)
    if definition is None:
        return None
    selected = await repo.get_instance_by_key(definition, instance or "default")
    if selected is None:
        return None
    return definition, selected


def should_auto_refresh_token(
    provider: Any, entity_id: str | None, oauth_scope: str | None = None
) -> bool:
    """
    Determine if we should auto-fetch a fresh token instead of using stored token.

    Auto-refresh when:
    1. OAuth flow is client_credentials (not authorization_code)
    2. AND one of:
        a. Token URL contains {entity_id} placeholder AND entity_id is provided
        b. oauth_scope override is provided (different resource audience)

    This enables:
    - Multi-tenant client credentials where each tenant requires a different token endpoint
    - Same credentials used for different resources (Graph vs Exchange vs SharePoint)
    """
    if not provider:
        return False

    if not provider.token_url:
        return False

    # Only auto-refresh for client_credentials flow
    if provider.oauth_flow_type != "client_credentials":
        return False

    # Trigger auto-refresh if oauth_scope override is provided
    if oauth_scope:
        return True

    # Trigger auto-refresh if URL has {entity_id} placeholder and entity_id is provided
    if entity_id and "{entity_id}" in provider.token_url:
        return True

    return False


def add_workload_identity_config(
    config: dict[str, Any] | None, provider: Any
) -> dict[str, Any]:
    """Expose non-secret runtime identity hints without producing OAuth credentials."""
    merged = dict(config or {})
    if provider.oauth_flow_type != "workload_identity":
        return merged
    if provider.client_id:
        merged.setdefault("client_id", provider.client_id)
    tenant_id = (provider.provider_metadata or {}).get("tenant_id")
    if tenant_id:
        merged.setdefault("tenant_id", tenant_id)
    return merged


async def connection_is_declared(
    session: AsyncSession, solution_id: UUID | str | None, name: str
) -> bool:
    """True if ``solution_id`` declares an integration named ``name`` via a
    SolutionConnectionSchema row. Drives the RequiredConnectionUnset 424."""
    from src.models.orm.solution_connection_schema import SolutionConnectionSchema

    if solution_id is None or solution_id == "":
        return False
    try:
        sid = solution_id if isinstance(solution_id, UUID) else UUID(str(solution_id))
    except (ValueError, TypeError):
        return False
    row = (
        await session.execute(
            select(SolutionConnectionSchema.id).where(
                SolutionConnectionSchema.solution_id == sid,
                SolutionConnectionSchema.integration_name == name,
            )
        )
    ).first()
    return row is not None


async def build_oauth_data(
    provider: Any,
    token: Any,
    entity_id: str | None,
    resolve_url_template: Any,
    decrypt_secret: Any,
    oauth_scope: str | None = None,
    external: bool = False,
    can_read_secrets: bool = False,
) -> dict[str, Any]:
    """Build the OAuth data dict from provider and token.

    The canonical builder shared by the HTTP handler (via the service
    functions below). ``resolve_url_template``
    and ``decrypt_secret`` are explicit parameters (not module imports) so
    unit tests can inject fakes; production callers pass the real
    implementations from ``src.services.oauth_provider`` and
    ``src.core.security``.

    Returns a plain dict matching ``SDKIntegrationsOAuthData`` so the HTTP
    handler (which wraps it in the response model) and worker-local callers
    (which need JSON-serializable values) share one builder.

    Args:
        provider: OAuth provider configuration
        token: Stored OAuth token (may be None)
        entity_id: External entity ID for URL templating
        resolve_url_template: Function to resolve {entity_id} in URLs
        decrypt_secret: Function to decrypt encrypted values
        oauth_scope: Override scope for token request (triggers fresh token fetch)
        external: When True (EXT-1 OPEN-E), an EXTERNAL portal caller — the
            provider's ``client_secret`` is a GLOBAL third-party credential, so
            it is never decrypted/returned and the client-credentials
            auto-refresh (which needs it) is suppressed. Only a stored,
            org-bound ``access_token`` (already scoped by the caller's repo)
            is returned. Engine/sentinel/normal callers leave this False.
    """

    # Decrypt client secret only when it is the configured client-auth method.
    # An external never receives it (global third-party credential — OPEN-E).
    # Secrets this call decrypts, noted once per call for the run's access checks.
    secrets_read: list[str] = []
    from src.core.security import SECRET_PLACEHOLDER
    token_endpoint_auth_method = getattr(provider, "token_endpoint_auth_method", None)
    if token_endpoint_auth_method not in {"client_secret_post", "private_key_jwt"}:
        raise IntegrationServiceError(
            500, "OAuth provider has an unsupported token endpoint auth method"
        )

    client_secret = (
        SECRET_PLACEHOLDER
        if (
            token_endpoint_auth_method == "client_secret_post"
            and provider.encrypted_client_secret and not external and not can_read_secrets
        )
        else None
    )
    if (
        token_endpoint_auth_method == "client_secret_post"
        and provider.encrypted_client_secret and not external and can_read_secrets
    ):
        secrets_read.append("client_secret")
        try:
            raw = provider.encrypted_client_secret
            client_secret = await asyncio.to_thread(
                decrypt_secret, raw.decode() if isinstance(raw, bytes) else raw
            )
        except Exception:
            logger.warning("Failed to decrypt client_secret")

    # Resolve token_url with entity_id if provided
    resolved_token_url = provider.token_url
    if provider.token_url and entity_id:
        resolved_token_url = resolve_url_template(
            url=provider.token_url,
            entity_id=entity_id,
            defaults=provider.token_url_defaults,
        )

    access_token = (
        SECRET_PLACEHOLDER
        if token is not None and token.encrypted_access_token and not can_read_secrets
        else None
    )
    has_refresh_token = (
        token_endpoint_auth_method != "private_key_jwt"
        and token is not None and token.encrypted_refresh_token
    )
    refresh_token = (
        SECRET_PLACEHOLDER
        if has_refresh_token and not can_read_secrets
        else None
    )
    expires_at = None

    # Some providers issue tokens shorter than the interval between scheduled
    # sweeps. Use the same request-scoped exchange as for a scope override.
    expired_app_token = (
        token_endpoint_auth_method == "private_key_jwt"
        and provider.oauth_flow_type == "client_credentials"
        and can_read_secrets and not external
        and token is not None and token.expires_at is not None
        and token.expires_at <= datetime.now(UTC)
    )
    if expired_app_token or should_auto_refresh_token(provider, entity_id, oauth_scope):
        if not can_read_secrets:
            if oauth_scope:
                raise IntegrationServiceError(
                    403, "You don't have permission to read secret values"
                )
            return {
                "connection_name": provider.provider_name,
                "client_id": provider.client_id,
                "client_secret": (
                    SECRET_PLACEHOLDER
                    if (
                        token_endpoint_auth_method == "client_secret_post"
                        and provider.encrypted_client_secret and not external
                    )
                    else None
                ),
                "authorization_url": provider.authorization_url,
                "token_url": resolved_token_url,
                "scopes": provider.scopes or [],
                "access_token": None,
                "refresh_token": None,
                "expires_at": None,
            }
        logger.info("Auto-refreshing integration token")

        can_authenticate = (
            client_secret
            if token_endpoint_auth_method == "client_secret_post"
            else bool(provider.encrypted_private_key and not external)
        )
        if can_authenticate and resolved_token_url:
            from src.services.oauth_provider import OAuthProviderClient

            oauth_client = OAuthProviderClient()
            # Use oauth_scope override if provided, otherwise use provider's default
            scopes = (
                oauth_scope
                if oauth_scope
                else (" ".join(provider.scopes) if provider.scopes else "")
            )

            factory = None
            if token_endpoint_auth_method == "private_key_jwt":
                raw_key = provider.encrypted_private_key
                try:
                    private_key = await asyncio.to_thread(
                        decrypt_secret,
                        raw_key.decode() if isinstance(raw_key, bytes) else raw_key,
                    )
                    secrets_read.append("private_key")
                    from src.services.oauth_provider import client_assertion_factory

                    factory = client_assertion_factory(
                        client_id=provider.client_id, audience=provider.assertion_audience or resolved_token_url,
                        private_key=private_key, algorithm=provider.signing_algorithm,
                        key_id=provider.key_id, certificate=provider.certificate,
                    )
                except Exception:
                    logger.warning("Cannot build private_key_jwt integration assertion")
                    raise IntegrationServiceError(
                        502, "Unable to build private_key_jwt client assertion"
                    ) from None
            request_kwargs: dict[str, Any] = {
                "token_url": resolved_token_url,
                "client_id": provider.client_id,
                "client_secret": client_secret,
                "scopes": scopes,
                "audience": provider.audience,
            }
            if factory:
                request_kwargs["client_assertion_factory"] = factory
            success, result = await oauth_client.get_client_credentials_token(
                **request_kwargs,
            )

            if success:
                access_token = result.get("access_token")
                expires_at_dt = result.get("expires_at")
                if expires_at_dt:
                    expires_at = (
                        expires_at_dt.isoformat()
                        if hasattr(expires_at_dt, "isoformat")
                        else str(expires_at_dt)
                    )
                logger.info("Auto-refresh token successful")
            else:
                error_msg = result.get(
                    "error_description", result.get("error", "Unknown error")
                )
                logger.error(f"Auto-refresh token failed: {log_safe(error_msg)}")
        else:
            logger.warning(
                "Cannot auto-refresh: missing client credentials or token endpoint"
            )
    elif token:
        # Use stored token (existing behavior)
        if token.encrypted_access_token and can_read_secrets:
            secrets_read.append("access_token")
            try:
                raw = token.encrypted_access_token
                access_token = await asyncio.to_thread(
                    decrypt_secret, raw.decode() if isinstance(raw, bytes) else raw
                )
            except Exception:
                logger.warning("Failed to decrypt access_token")

        if has_refresh_token and can_read_secrets:
            secrets_read.append("refresh_token")
            try:
                raw = token.encrypted_refresh_token
                refresh_token = await asyncio.to_thread(
                    decrypt_secret, raw.decode() if isinstance(raw, bytes) else raw
                )
            except Exception:
                logger.warning("Failed to decrypt refresh_token")

        if token.expires_at:
            expires_at = token.expires_at.isoformat()

    if secrets_read:
        access_checks.note(
            "secret",
            token.organization_id if token is not None else None,
            kind="integration",
            name=provider.provider_name,
            secrets=secrets_read,
        )
    return {
        "connection_name": provider.provider_name,
        "client_id": provider.client_id,
        "client_secret": client_secret,
        "authorization_url": provider.authorization_url,
        "token_url": resolved_token_url,
        "scopes": provider.scopes or [],
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": expires_at,
    }


async def resolve_personal_oauth_destination(
    session: AsyncSession,
    *,
    definition: Any,
    integration: Any,
    mapping: Any | None,
    organization_id: UUID | None,
    personal_values: dict[str, str],
) -> tuple[dict[str, Any], str]:
    """Resolve the approved OAuth destination for one personal credential.

    The field resolver deliberately supplies only declared managed sources and
    the values this person entered.  Rendering then constrains substitutions
    to the configured destination; callers never pass a raw URL or scope.
    """
    from shared.connection_fields import destination_fingerprint, render_scope, render_url
    from src.services.connection_fields import resolve_fields

    provider = integration.oauth_provider
    if provider is None or provider.oauth_flow_type != "authorization_code":
        raise IntegrationServiceError(
            424,
            f"Personal OAuth is unavailable for '{definition.name}'.",
        )
    if not provider.authorization_url or not provider.token_url:
        raise IntegrationServiceError(
            424,
            f"Personal OAuth is not configured for '{definition.name}'.",
        )

    values = await resolve_fields(
        session,
        definition.connection_fields or [],
        organization_id,
        (mapping.connection_field_overrides if mapping is not None else {}) or {},
        personal_values,
    )
    legacy_values = dict(values)
    entity_id = (
        mapping.entity_id
        if mapping is not None and mapping.entity_id
        else integration.default_entity_id or definition.entity_id
    )
    if entity_id:
        legacy_values.setdefault("entity_id", entity_id)
    template_values = {
        **(provider.token_url_defaults or {}),
        **legacy_values,
    }

    def render_endpoint(template: str) -> str:
        return render_url(template, template_values)

    authorization_url = render_endpoint(provider.authorization_url)
    token_url = render_endpoint(provider.token_url)
    scopes = [render_scope(scope, template_values) for scope in (provider.scopes or [])]
    audience = (
        render_scope(provider.audience, template_values) if provider.audience else None
    )
    fingerprint = destination_fingerprint(
        authorization_url,
        token_url,
        provider.client_id,
        audience or "",
        *scopes,
    )
    return {
        "authorization_url": authorization_url,
        "token_url": token_url,
        "scopes": scopes,
        "audience": audience,
        "values": values,
    }, fingerprint


async def get_personal_sdk_integration_dict(
    session: AsyncSession,
    *,
    definition: Any,
    integration: Any,
    mapping: Any | None,
    org_id: UUID | None,
    caller: Caller,
    repo: Any,
    can_read_secrets: bool,
) -> dict[str, Any]:
    """Resolve only the active user's exact personal OAuth credential."""
    from src.core.security import decrypt_secret
    from src.repositories.oauth import OAuthTokenRepository
    from src.services.connection_fields import ConnectionFieldsRequired

    if not definition.allow_personal_connections:
        raise IntegrationServiceError(
            424,
            f"Personal connections are not enabled for '{definition.name}'.",
        )
    provider = integration.oauth_provider
    requirement_ref = f"integration:{definition.id}:{integration.instance_key}"
    try:
        await require_personal_connection_caller(caller, session)
    except IntegrationServiceError:
        raise personal_reauth_error(
            integration_id=integration.id,
            connection_name=definition.name,
            requirement_ref=requirement_ref,
            reason="connect",
        ) from None
    if provider is None:
        raise personal_reauth_error(
            integration_id=integration.id,
            connection_name=definition.name,
            requirement_ref=requirement_ref,
            reason="connect",
        )
    credential_org_id = await resolve_personal_credential_scope(
        session,
        definition=definition,
        integration=integration,
        mapping=mapping,
        organization_id=org_id,
        provider_id=provider.id,
        user_id=caller.principal.user_id,
    )
    token_repo = OAuthTokenRepository(
        session, org_id=credential_org_id, is_superuser=False
    )
    token = await token_repo.get_exact_personal_for_provider(
        provider.id, caller.principal.user_id
    )
    if token is None:
        raise personal_reauth_error(
            integration_id=integration.id,
            connection_name=definition.name,
            requirement_ref=requirement_ref,
            reason="connect",
        )

    try:
        destination, fingerprint = await resolve_personal_oauth_destination(
            session,
            definition=definition,
            integration=integration,
            mapping=mapping,
            organization_id=credential_org_id,
            personal_values=token.personal_field_values or {},
        )
    except ConnectionFieldsRequired:
        raise personal_reauth_error(
            integration_id=integration.id,
            connection_name=definition.name,
            requirement_ref=requirement_ref,
            reason="reconnect",
        ) from None
    except ValueError:
        raise personal_reauth_error(
            integration_id=integration.id,
            connection_name=definition.name,
            requirement_ref=requirement_ref,
            reason="reconnect",
        ) from None
    if token.personal_destination != fingerprint or token.status not in {"connected", "completed"}:
        raise personal_reauth_error(
            integration_id=integration.id,
            connection_name=definition.name,
            requirement_ref=requirement_ref,
            reason="reconnect",
        )

    config = (
        await repo.get_config_for_mapping(
            integration.id,
            org_id,
            external=external_credential_restrictions(caller),
            reveal_secrets=can_read_secrets,
        )
        if mapping is not None
        else await repo.get_integration_defaults(
            integration.id,
            external=external_credential_restrictions(caller),
            reveal_secrets=can_read_secrets,
        )
    )
    oauth = await build_oauth_data(
        provider,
        token,
        None,
        lambda **_: destination["token_url"],
        decrypt_secret,
        can_read_secrets=can_read_secrets,
    )
    oauth.update(
        authorization_url=destination["authorization_url"],
        token_url=destination["token_url"],
        scopes=destination["scopes"],
        personal=True,
    )
    secret_keys = [field.key for field in definition.config_schema if field.type == "secret"]
    return {
        "integration_id": str(integration.id),
        "definition_id": str(definition.id),
        "instance_key": integration.instance_key,
        "entity_id": mapping.entity_id if mapping is not None else integration.default_entity_id or definition.entity_id,
        "entity_name": mapping.entity_name if mapping is not None else None,
        "config": config or {},
        "oauth": oauth,
        "config_secret_keys": secret_keys,
    }


async def get_sdk_integration_dict(
    session: AsyncSession,
    *,
    name: str,
    org_id: UUID | None,
    instance: str | None = None,
    on_missing: str = "fail",
    oauth_scope: str | None = None,
    solution_id: UUID | str | None = None,
    personal: bool = False,
    caller: Caller,
) -> dict[str, Any] | None:
    """Resolve one integration for an SDK caller (shared by both paths).

    Args:
        session: Short-lived parent/HTTP database session.
        name: Integration name.
        org_id: Already-resolved effective scope (None for global).
        oauth_scope: Override OAuth scope for token request.
        solution_id: Parent-derived Solution install id (worker-local path) or the
            HTTP request's solution claim. When set and the named
            integration is missing but DECLARED by this solution, raises
            :class:`IntegrationServiceError` (424) instead of returning
            None. Malformed values behave as unset (silent None), matching
            the historical handler.
        caller: Current original-user authority and verified runtime powers.
            Direct external callers omit the Global config/token cascade;
            workflow powers retain it, subject to the named permissions.

    Returns:
        JSON-serializable dict matching ``SDKIntegrationsGetResponse``,
        or None when the integration is not set up (and not declared).

    Raises:
        IntegrationServiceError: 424 for a declared-but-missing
            integration. Unexpected failures propagate to the caller: the
            HTTP handler maps them to null (historical), the local
            dispatcher to a 500 frame.
    """
    from src.repositories.integrations import IntegrationsRepository
    from src.repositories.oauth import OAuthTokenRepository

    require_permission(caller, "integrations.read", org_id)
    can_read_secrets = allows_permission(caller, "secrets.read", org_id)
    external = external_credential_restrictions(caller)
    repo = IntegrationsRepository(session)

    # The exact organization mapping is queried below, including for named instances.
    definition = await repo.get_integration_by_name(name, load_mappings=False)
    if not definition:
        if solution_id and await connection_is_declared(session, solution_id, name):
            raise IntegrationServiceError(
                424,
                f"Required integration '{name}' is not set up. Set it up in the Integrations settings, or in the solution's Setup tab.",
            )
        return None
    integration = await repo.get_instance_by_key(
        definition, instance or "default", load_mappings=False
    )
    if integration is None:
        if instance and on_missing == "default":
            integration = definition
            logger.info(
                "SDK integration instance fallback: definition=%s requested=%s resolved=default",
                log_safe(name),
                log_safe(instance),
            )
        else:
            raise IntegrationServiceError(404, f"Integration instance '{instance}' is not configured")

    # Real helpers for the shared OAuth builder (unit tests inject fakes).
    from src.core.security import decrypt_secret as _decrypt_secret
    from src.services.oauth_provider import (
        resolve_url_template as _resolve_url_template,
    )

    # Try to get an org-specific mapping on the selected connection first.
    mapping = await repo.get_mapping_by_org(integration.id, org_id) if org_id else None

    if personal:
        return await get_personal_sdk_integration_dict(
            session,
            definition=definition,
            integration=integration,
            mapping=mapping,
            org_id=org_id,
            caller=caller,
            repo=repo,
            can_read_secrets=can_read_secrets,
        )

    if mapping:
        # Org-specific mapping found. EXTERNAL callers (OPEN-E) drop the
        # global tier on both the config merge and the OAuth-token cascade.
        config = await repo.get_config_for_mapping(
            mapping.integration_id,
            org_id,
            external=external,
            reveal_secrets=can_read_secrets,
        )
        entity_id = mapping.entity_id or (
            integration.default_entity_id if integration else None
        )

        secret_keys = (
            [s.key for s in definition.config_schema if s.type == "secret"]
        )
        oauth: dict[str, Any] | None = None

        # Build OAuth data if provider exists
        if integration and integration.oauth_provider:
            provider = integration.oauth_provider
            if provider.oauth_flow_type == "workload_identity":
                if not external:
                    config = add_workload_identity_config(config, provider)
            else:
                token = mapping.oauth_token
                if not token:
                    # Cascade: prefer org-scoped token, fall back to global.
                    # See api/src/repositories/README.md for the pattern.
                    # External callers get org-only (no global token — OPEN-E).
                    oauth_token_repo = OAuthTokenRepository(
                        session,
                        org_id=org_id,
                        is_superuser=not external,
                        is_external=external,
                    )
                    token = await oauth_token_repo.get_org_level_for_provider(
                        provider.id
                    )
                oauth = await build_oauth_data(
                    provider,
                    token,
                    entity_id,
                    _resolve_url_template,
                    _decrypt_secret,
                    oauth_scope=oauth_scope,
                    external=external,
                    can_read_secrets=can_read_secrets,
                )

        logger.info(f"SDK retrieved integration '{log_safe(name)}' (org mapping)")
        return {
            "integration_id": str(mapping.integration_id),
            "definition_id": str(definition.id),
            "instance_key": integration.instance_key,
            "entity_id": entity_id,
            "entity_name": mapping.entity_name,
            "config": config or {},
            "oauth": oauth,
            "config_secret_keys": secret_keys,
        }

    # Fall back to the selected connection's defaults.
    entity_id = integration.default_entity_id or definition.entity_id
    # Integration DEFAULTS are the global (org_id=NULL) tier — an EXTERNAL
    # caller (OPEN-E) reading them would receive decrypted global secrets,
    # so external=True returns no defaults at all.
    config = await repo.get_integration_defaults(
        integration.id, external=external, reveal_secrets=can_read_secrets
    )

    secret_keys = [s.key for s in definition.config_schema if s.type == "secret"]
    oauth = None

    # Build OAuth data if provider exists. This is the DEFAULTS path: the
    # only provider here is the INTEGRATION-LEVEL (global) one, and
    # build_oauth_data decrypts its client_secret. An EXTERNAL caller
    # (OPEN-E) must get NO OAuth block at all — there is no org-tier
    # provider on this branch to fall back to.
    if integration.oauth_provider and not external:
        provider = integration.oauth_provider
        if provider.oauth_flow_type == "workload_identity":
            config = add_workload_identity_config(config, provider)
        else:
            # Cascade: prefer org-scoped token, fall back to global.
            # See api/src/repositories/README.md for the pattern.
            oauth_token_repo = OAuthTokenRepository(
                session, org_id=org_id, is_superuser=True
            )
            token = await oauth_token_repo.get_org_level_for_provider(provider.id)
            oauth = await build_oauth_data(
                provider,
                token,
                entity_id,
                _resolve_url_template,
                _decrypt_secret,
                oauth_scope=oauth_scope,
                can_read_secrets=can_read_secrets,
            )

    logger.info(f"SDK retrieved integration '{log_safe(name)}' (defaults)")
    return {
        "integration_id": str(integration.id),
        "definition_id": str(definition.id),
        "instance_key": integration.instance_key,
        "entity_id": entity_id,
        "entity_name": None,  # No mapping = no entity name
        "config": config or {},
        "oauth": oauth,
        "config_secret_keys": secret_keys,
    }


async def _mapping_item_dict(
    repo: Any,
    integration_id: UUID,
    mapping: Any,
    *,
    caller: Caller,
    definition_id: UUID | None = None,
    instance_key: str | None = None,
) -> dict[str, Any]:
    """One JSON-serializable mapping dict (merged config + echo fields)."""
    # Get merged config (integration defaults + org overrides).
    # External callers drop the global tier (NEW-G).
    config = await repo.get_config_for_mapping(
        integration_id,
        mapping.organization_id,
        external=external_credential_restrictions(caller),
        reveal_secrets=allows_permission(
            caller, "secrets.read", mapping.organization_id
        ),
    )
    return {
        "id": str(mapping.id),
        "integration_id": str(mapping.integration_id),
        "definition_id": str(definition_id or mapping.integration_id),
        "instance_key": instance_key or "default",
        "organization_id": str(mapping.organization_id),
        "entity_id": mapping.entity_id,
        "entity_name": mapping.entity_name,
        "oauth_token_id": str(mapping.oauth_token_id)
        if mapping.oauth_token_id
        else None,
        "config": config,
        "created_at": mapping.created_at.isoformat(),
        "updated_at": mapping.updated_at.isoformat(),
    }


async def list_sdk_integration_mappings(
    session: AsyncSession,
    *,
    name: str,
    instance: str | None = None,
    caller: Caller,
) -> list[dict[str, Any]] | None:
    """List mappings for an integration (shared by both paths).

    A list returns every mapping whose organization the caller may read
    with ``integrations.read``, filtered in SQL like the REST mapping list.
    It takes no scope: finding one organization's mapping is
    ``get_sdk_integration_mapping_dict``.

    Args:
        session: Short-lived parent/HTTP database session.
        name: Integration name.
        caller: Verified principal plus original-user authorization context.

    Returns:
        List of JSON-serializable mapping dicts, or None if the integration
        is not found.
    """
    from src.repositories.integrations import IntegrationsRepository

    reach = operation_reach(caller, "integrations.mappings.list")
    repo = IntegrationsRepository(session)
    resolved = await _resolve_instance(repo, name, instance)
    if not resolved:
        return None
    definition, integration = resolved

    mappings = await repo.list_mappings(integration.id, reach=reach)

    logger.info(
        f"SDK listed {len(mappings)} mappings for integration '{log_safe(name)}'"
    )

    return [
        await _mapping_item_dict(
            repo, integration.id, mapping, caller=caller,
            definition_id=definition.id, instance_key=integration.instance_key,
        )
        for mapping in mappings
    ]


def _exact_reach(organization_id: UUID) -> OrgReach:
    """A reach of exactly one organization."""
    return OrgReach(organization_ids=frozenset({organization_id}))


async def get_sdk_integration_mapping_dict(
    session: AsyncSession,
    *,
    name: str,
    instance: str | None = None,
    scope: str | None,
    caller: Caller,
    entity_id: str | None = None,
) -> dict[str, Any] | None:
    """Get one mapping by org scope or entity ID (shared by both paths).

    Args:
        session: Short-lived parent/HTTP database session.
        name: Integration name.
        scope: Requested scope string.
        caller: Verified principal plus original-user authorization context.
        entity_id: External entity ID fallback lookup. An organization
            scope searches that organization only; a Global scope searches
            the organizations where the caller holds ``integrations.read``.

    Returns:
        JSON-serializable mapping dict, or None if not found.
    """
    from src.repositories.integrations import IntegrationsRepository

    from shared.sdk_config import resolve_sdk_scope

    org_id = await resolve_sdk_scope(scope, caller=caller)
    require_permission(caller, "integrations.read", org_id)
    repo = IntegrationsRepository(session)
    resolved = await _resolve_instance(repo, name, instance)
    if not resolved:
        return None
    definition, integration = resolved

    mapping = None

    # Direct lookup by org_id.
    if org_id is not None:
        mapping = await repo.get_mapping_by_org(integration.id, org_id)

    # entity_id fallback search: the resolved org, or for Global every
    # organization the caller may read.
    if not mapping and entity_id:
        candidates = await repo.list_mappings(
            integration.id,
            reach=(
                permitted_organizations(caller, "integrations.read")
                if org_id is None
                else _exact_reach(org_id)
            ),
        )
        for m in candidates:
            if m.entity_id == entity_id:
                mapping = m
                break

    if not mapping:
        return None

    # Get merged config for the mapping. External callers drop the global
    # tier (NEW-G).
    logger.info(f"SDK retrieved mapping for integration '{log_safe(name)}'")
    return await _mapping_item_dict(
        repo, integration.id, mapping, caller=caller,
        definition_id=definition.id, instance_key=integration.instance_key,
    )


async def find_sdk_integration_mapping_dict(
    session: AsyncSession,
    *,
    name: str,
    instance: str | None = None,
    entity_id: str,
    caller: Caller,
) -> dict[str, Any] | None:
    """Find one mapping by exact entity ID within authorized reach.

    Searches the same permitted set ``list_sdk_integration_mappings`` returns
    (``operation_reach(caller, "integrations.mappings.list")``) with no
    caller-supplied organization: every candidate is already readable, and the
    Python-side ``entity_id`` filter never widens that reach. ``get_mapping``
    behavior is unchanged.

    Returns None when the integration is missing (matching ``list``). Otherwise
    a discriminated dict: ``unique`` carries the mapping (via
    ``_mapping_item_dict``), while ``ambiguous`` (>=2 matches) and
    ``not_found_in_authorized_scope`` carry no mapping and perform zero tenant
    actions (no config fetch/decrypt). The receipt describes only the
    authorized-reach search and never claims global absence.
    """
    from src.repositories.integrations import IntegrationsRepository

    reach = operation_reach(caller, "integrations.mappings.list")
    repo = IntegrationsRepository(session)
    resolved = await _resolve_instance(repo, name, instance)
    if not resolved:
        return None
    definition, integration = resolved

    candidates = await repo.list_mappings(integration.id, reach=reach)
    matches = [m for m in candidates if m.entity_id == entity_id]
    receipt = {
        "operation": "integrations.mappings.list",
        "searched": "authorized_reach",
        "candidates_considered": len(candidates),
        "entity_id": entity_id,
    }

    if len(matches) == 1:
        logger.info(f"SDK found mapping for integration '{log_safe(name)}'")
        return {
            "status": "unique",
            "mapping": await _mapping_item_dict(
                repo, integration.id, matches[0], caller=caller,
                definition_id=definition.id, instance_key=integration.instance_key,
            ),
            "receipt": receipt,
        }
    if len(matches) > 1:
        logger.info(
            f"SDK found ambiguous entity_id '{log_safe(entity_id)}' "
            f"for integration '{log_safe(name)}'"
        )
        return {"status": "ambiguous", "mapping": None, "receipt": receipt}
    return {
        "status": "not_found_in_authorized_scope",
        "mapping": None,
        "receipt": receipt,
    }


async def upsert_sdk_integration_mapping(
    session: AsyncSession,
    *,
    name: str,
    instance: str | None = None,
    scope: str | None,
    caller: Caller,
    entity_id: str,
    entity_name: str | None = None,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create or update an org mapping for an integration (shared).

    Preserves the HTTP endpoint order: the missing-integration 404 comes
    before scope validation, and a global scope is a 400 (not a valid
    mapping target). The existing row keeps its OAuth link: updates never
    touch ``oauth_token_id``. Config writes go through
    ``IntegrationsRepository.save_config`` — the same path as the REST
    mapping routes — so values are validated against the schema, secrets
    are encrypted, ``SECRET_PLACEHOLDER`` keeps a stored secret, and
    ``None``/``""`` deletes the override. The
    post-write echo carries the merged config, dropping the global tier
    for external callers.

    Args:
        session: Short-lived parent/HTTP database session.
        name: Integration name.
        scope: Requested scope string (must resolve to an org).
        caller_org_id: Authenticated caller's organization.
        is_platform_admin: Whether the caller is a platform admin.
        is_provider_org: Known provider-org membership, or None for a
            live lookup on ``session`` when the scope needs a bypass
            check (supervised-service callers).
        external: True for a direct EXTERNAL portal caller — the merged
            echo config drops the global tier (NEW-G). Engine executions
            pass False.
        entity_id: External entity ID.
        entity_name: Optional display name.
        config: Optional org-specific configuration overrides.
        actor_email: Audit identity for config writes (``updated_by``).
            The dispatcher guarantees this from the parent-owned context;
            the HTTP handler passes the authenticated user's email.

    Returns:
        JSON-serializable mapping dict (same shape as ``get_mapping``).

    Raises:
        IntegrationServiceError: 404 for a missing integration, 400 for
            a global scope or a config value that does not fit its schema, 500 when the write cannot be audited or the
            update fails.
        ScopeResolutionError: 422/403 from the mutation scope gate.
    """
    from src.models.contracts.integrations import (
        IntegrationMappingCreate,
        IntegrationMappingUpdate,
    )
    from src.repositories.integrations import IntegrationsRepository
    from src.services.config_values import ConfigValueError

    from shared.sdk_config import resolve_sdk_scope

    org_id = await resolve_sdk_scope(scope, caller=caller)
    require_permission(caller, "integrations.readwrite", org_id)
    if org_id is None:
        raise IntegrationServiceError(
            400,
            "upsert_mapping requires an org scope; global is not a valid mapping target",
        )
    actor_email = caller.principal.email
    repo = IntegrationsRepository(session)
    resolved = await _resolve_instance(repo, name, instance)
    if not resolved:
        raise IntegrationServiceError(404, f"Integration '{name}' not found")
    definition, integration = resolved

    existing_mapping = await repo.get_mapping_by_org(integration.id, org_id)

    try:
        if existing_mapping:
            mapping = await repo.update_mapping(
                integration.id,
                existing_mapping.id,
                IntegrationMappingUpdate(
                    entity_id=entity_id,
                    entity_name=entity_name,
                    config=config,
                ),
                updated_by=actor_email,
            )
            if not mapping:
                raise IntegrationServiceError(500, "Failed to update mapping")
            logger.info(
                "SDK updated mapping for integration %r", log_safe(name),
                extra={"org_id": org_id, "user_id": caller.principal.user_id},
            )
        else:
            mapping = await repo.create_mapping(
                integration.id,
                IntegrationMappingCreate(
                    organization_id=org_id,
                    entity_id=entity_id,
                    entity_name=entity_name,
                    config=config,
                ),
                updated_by=actor_email,
            )
            logger.info(
                "SDK created mapping for integration %r", log_safe(name),
                extra={"org_id": org_id, "user_id": caller.principal.user_id},
            )
    except ConfigValueError as exc:
        raise IntegrationServiceError(400, str(exc)) from exc

    await session.commit()

    return await _mapping_item_dict(
        repo, integration.id, mapping, caller=caller,
        definition_id=definition.id, instance_key=integration.instance_key,
    )


async def delete_sdk_integration_mapping(
    session: AsyncSession,
    *,
    name: str,
    instance: str | None = None,
    scope: str | None,
    caller: Caller,
) -> dict[str, bool]:
    """Delete an org mapping for an integration (shared).

    Preserves the HTTP endpoint order and nulls: a missing integration,
    a global scope, or a missing mapping all return ``{"deleted": False}``
    instead of an error. Scope-grammar/authorization failures (422/403)
    still raise.

    Args:
        session: Short-lived parent/HTTP database session.
        name: Integration name.
        scope: Requested scope string (must resolve to an org).
        caller_org_id: Authenticated caller's organization.
        is_platform_admin: Whether the caller is a platform admin.
        is_provider_org: Known provider-org membership, or None for a
            live lookup on ``session`` when the scope needs a bypass
            check (supervised-service callers).

    Returns:
        ``{"deleted": True}`` when a row was deleted, else
        ``{"deleted": False}``.

    Raises:
        ScopeResolutionError: 422/403 from the mutation scope gate.
    """
    from src.repositories.integrations import IntegrationsRepository

    from shared.sdk_config import resolve_sdk_scope
    org_id = await resolve_sdk_scope(scope, caller=caller)
    require_permission(caller, "integrations.readwrite", org_id)
    if org_id is None:
        return {"deleted": False}
    repo = IntegrationsRepository(session)
    resolved = await _resolve_instance(repo, name, instance)
    if not resolved:
        return {"deleted": False}
    _, integration = resolved

    mapping = await repo.get_mapping_by_org(integration.id, org_id)

    if not mapping:
        logger.warning(
            f"SDK integrations.delete_mapping: mapping not found for org '{log_safe(str(org_id))}'"
        )
        return {"deleted": False}

    deleted = await repo.delete_mapping(integration.id, mapping.id)
    await session.commit()

    logger.info(
        f"SDK deleted mapping for integration '{log_safe(name)}', org '{log_safe(str(org_id))}'"
    )

    return {"deleted": deleted}


async def refresh_sdk_oauth_token(
    session: AsyncSession,
    *,
    connection_name: str,
    scope: str | None,
    personal: bool = False,
    caller: Caller,
) -> dict[str, Any]:
    """Refresh an OAuth token for an integration (shared).

    Preserves the HTTP endpoint order: scope validation first, then the
    org-or-global provider cascade (externals get org-only), then the
    locked token lookup for ``authorization_code`` flows
    (``get_org_level_for_provider(..., for_update=True)``) so concurrent
    refreshes cannot both submit a rotating refresh token. The refresh
    HTTP itself runs through the shared
    :func:`src.services.oauth_provider.refresh_oauth_token_http`
    primitive; this service owns the context build and persistence
    (in-place update, or a new ``user_id=NULL`` row when none exists).

    Args:
        session: Short-lived parent/HTTP database session.
        connection_name: OAuth provider/connection name.
        scope: Requested scope string (None resolves to the caller's own
            org — the SDK ``refresh()`` call passes no scope).
        caller_org_id: Authenticated caller's organization.
        is_platform_admin: Whether the caller is a platform admin.
        is_provider_org: Known provider-org membership, or None for a
            live lookup on ``session`` when the scope needs a bypass
            check (supervised-service callers).
        external: True for a direct EXTERNAL portal caller — provider
            and token lookups stay org-only (OPEN-E). Engine executions
            pass False.

    Returns:
        ``{"access_token": <fresh token>, "expires_at": <ISO str | None>}``.
        The caller registers the fresh token with the SDK secret
        scrubber (the SDK facades do this on both paths).

    Raises:
        ScopeResolutionError: 422/403 from the scope gate.
        IntegrationServiceError: 404 for a missing provider, 400 when no
            refresh token is stored, 502 when the provider refresh fails
            or returns no access token.
    """
    from datetime import datetime, timezone

    from src.core.security import decrypt_secret
    from src.models.orm.oauth import OAuthToken
    from src.repositories.oauth import (
        OAuthProviderRepository,
        OAuthTokenRepository,
    )
    from src.services.oauth_provider import (
        build_token_refresh_context,
        refresh_oauth_token_http,
    )
    from shared.sdk_config import resolve_sdk_scope

    org_id = await resolve_sdk_scope(scope, caller=caller)
    require_permission(caller, "integrations.readwrite", org_id)
    require_permission(caller, "secrets.read", org_id)
    external = external_credential_restrictions(caller)

    # Cascade: prefer org-scoped provider, fall back to global.
    # See api/src/repositories/README.md for the pattern.
    # EXTERNAL callers (OPEN-E) get org-only on BOTH the provider lookup
    # and the token lookup: a portal user must never use a global
    # provider's client credentials to mint a token. The generic name
    # cascade includes global providers even for externals, so use the
    # repository's explicit org-only lookup for this endpoint.
    provider_repo = OAuthProviderRepository(
        session,
        org_id=org_id,
        is_superuser=not external,
        is_external=external,
    )
    provider = (
        await provider_repo.get_org_level_by_provider_name(connection_name)
        if external
        else await provider_repo.get(provider_name=connection_name)
    )

    if not provider:
        raise IntegrationServiceError(
            404, f"OAuth provider '{connection_name}' not found"
        )

    if personal:
        return await _refresh_personal_sdk_oauth_token(
            session,
            provider=provider,
            org_id=org_id,
            caller=caller,
        )

    if provider.oauth_flow_type == "workload_identity":
        raise IntegrationServiceError(
            400,
            "Workload Identity is SDK managed and does not obtain or refresh OAuth tokens",
        )

    # For authorization_code flow we need the stored token up front so
    # build_token_refresh_context can carry the encrypted refresh token.
    token_repo = OAuthTokenRepository(
        session,
        org_id=org_id,
        is_superuser=not external,
        is_external=external,
    )
    authorization_code = provider.oauth_flow_type == "authorization_code"
    # Authorization code can refresh the selected global fallback. Client
    # credentials may only mint and write in the authorized scope.
    if authorization_code:
        observed_token = await token_repo.get_org_level_for_provider(provider.id)
    else:
        observed_token = await token_repo.get_exact_org_level_for_provider(provider.id)

    # Keep values rather than the ORM object: the locked query reloads that
    # object in place with the latest committed row.
    observed_credential = (
        (observed_token.id, observed_token.encrypted_access_token)
        if observed_token is not None
        else None
    )
    if authorization_code:
        stored_token = await token_repo.get_org_level_for_provider(
            provider.id, for_update=True
        )
    else:
        stored_token = await token_repo.get_exact_org_level_for_provider(
            provider.id, for_update=True
        )
    if authorization_code and (
        not stored_token or not stored_token.encrypted_refresh_token
    ):
        raise IntegrationServiceError(
            400,
            "Cannot refresh: no refresh_token stored for this connection",
        )

    # Only reuse a valid credential replaced by another caller on the same
    # row during this refresh. The lock still protects rotating refresh
    # tokens when an exchange is required.
    if (
        observed_credential is not None
        and stored_token is not None
        and stored_token.id == observed_credential[0]
        and stored_token.encrypted_access_token != observed_credential[1]
        and stored_token.expires_at is not None
        and stored_token.expires_at > datetime.now(timezone.utc)
    ):
        access_token = decrypt_secret(stored_token.encrypted_access_token.decode())
        expires_at = stored_token.expires_at.isoformat()
        await session.commit()
        return {"access_token": access_token, "expires_at": expires_at}

    # Build the context dict and delegate to the shared primitive.
    # An authorization-code refresh uses the selected credential's scope.
    # Client credentials mint afresh from the caller-authorized configuration;
    # the existing token is only an exact-scope write target, not refresh input.
    td = await build_token_refresh_context(
        db=session,
        provider=provider,
        token=stored_token if authorization_code else None,
        org_id=org_id,
    )
    outcome = await refresh_oauth_token_http(td)

    if not outcome["success"]:
        raise IntegrationServiceError(
            502, outcome.get("error", "Token refresh failed")
        )

    access_token = outcome.get("access_token")
    if not access_token:
        raise IntegrationServiceError(
            502, "Token refresh returned no access_token"
        )

    expires_at_dt = outcome.get("expires_at")
    expires_at = None
    if expires_at_dt:
        expires_at = (
            expires_at_dt.isoformat()
            if hasattr(expires_at_dt, "isoformat")
            else str(expires_at_dt)
        )

    # Persist the new token. The SDK endpoint creates a new user_id=NULL
    # token row if one doesn't already exist — this is distinct from the
    # connections router (which requires an existing row) and so persistence
    # remains per-caller.
    token_obj = stored_token

    if token_obj:
        token_obj.encrypted_access_token = outcome["encrypted_access_token"]
        if outcome.get("encrypted_refresh_token"):
            token_obj.encrypted_refresh_token = outcome["encrypted_refresh_token"]
        if expires_at_dt and hasattr(expires_at_dt, "isoformat"):
            token_obj.expires_at = expires_at_dt
    else:
        new_token = OAuthToken(
            organization_id=org_id,
            provider_id=provider.id,
            encrypted_access_token=outcome["encrypted_access_token"],
            encrypted_refresh_token=outcome.get("encrypted_refresh_token"),
            expires_at=expires_at_dt
            if expires_at_dt and hasattr(expires_at_dt, "isoformat")
            else None,
            scopes=provider.scopes or [],
        )
        session.add(new_token)

    provider.status = "completed"
    provider.status_message = None
    provider.last_token_refresh = datetime.now(timezone.utc)

    await session.commit()

    logger.info(
        f"SDK refreshed OAuth token for '{log_safe(connection_name)}'"
    )

    return {"access_token": access_token, "expires_at": expires_at}


async def _refresh_personal_sdk_oauth_token(
    session: AsyncSession,
    *,
    provider: Any,
    org_id: UUID | None,
    caller: Caller,
) -> dict[str, Any]:
    """Refresh only the current user's approved, destination-bound token."""
    from datetime import datetime, timezone

    from src.repositories.integrations import IntegrationsRepository
    from src.repositories.oauth import OAuthTokenRepository
    from src.services.oauth_provider import build_token_refresh_context, refresh_oauth_token_http

    if provider.integration_id is None:
        raise IntegrationServiceError(
            424,
            "Personal OAuth is unavailable for this integration.",
            error_type="needs_reauth",
        )
    repo = IntegrationsRepository(session)
    integration = await repo.get_integration_by_id(provider.integration_id)
    definition = await repo.get_definition_by_id(provider.integration_id)
    if (
        integration is None
        or definition is None
        or not definition.allow_personal_connections
        or provider.oauth_flow_type != "authorization_code"
    ):
        raise IntegrationServiceError(424, "Personal OAuth is unavailable for this integration.")
    requirement_ref = f"integration:{definition.id}:{integration.instance_key}"
    try:
        await require_personal_connection_caller(caller, session)
    except IntegrationServiceError:
        raise personal_reauth_error(
            integration_id=integration.id,
            connection_name=definition.name,
            requirement_ref=requirement_ref,
            reason="connect",
        ) from None
    mapping = await repo.get_mapping_by_org(integration.id, org_id) if org_id else None
    credential_org_id = await resolve_personal_credential_scope(
        session,
        definition=definition,
        integration=integration,
        mapping=mapping,
        organization_id=org_id,
        provider_id=provider.id,
        user_id=caller.principal.user_id,
    )
    token = await OAuthTokenRepository(
        session, org_id=credential_org_id, is_superuser=False
    ).get_exact_personal_for_provider(provider.id, caller.principal.user_id, for_update=True)
    if token is None or not token.encrypted_refresh_token:
        raise personal_reauth_error(
            integration_id=integration.id,
            connection_name=definition.name,
            requirement_ref=requirement_ref,
            reason="connect" if token is None else "reconnect",
        )
    context = await build_token_refresh_context(
        session, provider, token, credential_org_id
    )
    outcome = await refresh_oauth_token_http(context)
    if outcome.get("temporary_failure"):
        raise IntegrationServiceError(503, "The provider is temporarily unavailable. Try again later.")
    if not outcome["success"]:
        token.status = "failed"
        token.status_message = outcome.get("error", "Token refresh failed")
        await session.commit()
        raise personal_reauth_error(
            integration_id=integration.id,
            connection_name=definition.name,
            requirement_ref=requirement_ref,
            reason="reconnect",
        )
    expires_at_dt = outcome.get("expires_at")
    token.encrypted_access_token = outcome["encrypted_access_token"]
    if outcome.get("encrypted_refresh_token"):
        token.encrypted_refresh_token = outcome["encrypted_refresh_token"]
    if expires_at_dt and hasattr(expires_at_dt, "isoformat"):
        token.expires_at = expires_at_dt
    token.scopes = outcome.get("scopes") or context["scopes"]
    token.status = "completed"
    token.status_message = None
    token.last_refresh_at = datetime.now(timezone.utc)
    await session.commit()
    expires_at = token.expires_at.isoformat() if token.expires_at else None
    return {"access_token": outcome["access_token"], "expires_at": expires_at}
