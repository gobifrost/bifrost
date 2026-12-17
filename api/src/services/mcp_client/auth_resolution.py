"""Choose and verify the identity and endpoint for an external MCP call.

Personal Chat connections require a valid grant for the caller. A missing,
expired or mismatched grant prompts the caller to connect. Shared Chat and
autonomous calls each require their respective opt-in and a healthy service
credential. Refresh an expiring grant once using the bound OAuth destination.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from src.core.security import decrypt_secret
from src.models.orm.external_mcp import MCPConnection, UserMCPCredential
from src.models.orm.oauth import OAuthProvider, OAuthToken
from src.services.mcp_client.destination import bound_destination, is_private_catalog
from src.services.mcp_client.errors import MisconfigError, NeedsReauthError, ToolDispatchError
from src.services.mcp_client.personal import personal_client_for_user
from src.services.oauth_provider import (
    build_token_refresh_context,
    refresh_oauth_token_http,
)

logger = logging.getLogger(__name__)


# Tokens within this margin of expiration are treated as expired and
# eligible for refresh. Matches the scheduler's REFRESH_BUFFER_MINUTES so
# the dispatch-time check is consistent with the background sweep.
_TOKEN_EXPIRY_MARGIN = timedelta(minutes=5)


class ResolutionPath(StrEnum):
    """Which of the five auth resolution paths fired.

    Returned alongside the access token so the dispatch layer can record
    the resolution decision in the audit log — auditors need to know
    "did this run use the user's permissions or the service account's?"
    """

    USER_TOKEN = "user_token"
    SERVICE_FALLBACK_CHAT = "service_fallback_chat"
    SERVICE_FALLBACK_AUTONOMOUS = "service_fallback_autonomous"
    NEEDS_REAUTH = "needs_reauth"
    MISCONFIG = "misconfig"


def _is_token_fresh(token: OAuthToken) -> bool:
    """A token is fresh if ``expires_at`` is in the future (with a margin).

    ``expires_at IS NULL`` is treated as fresh — some vendors don't return
    ``expires_in`` and we don't know when the token expires; we'll let the
    vendor reject it on first use rather than guess.
    """
    if token.expires_at is None:
        return True
    return token.expires_at > datetime.now(timezone.utc) + _TOKEN_EXPIRY_MARGIN


async def _refresh_token_in_place(
    token: OAuthToken,
    provider: OAuthProvider,
    db: AsyncSession,
) -> bool:
    """Attempt a single refresh of an OAuthToken; persist on success.

    Returns True if the token now holds a fresh access token, False if
    refresh failed (network error, expired refresh token, etc.). The
    caller is responsible for falling through to the next resolution
    path on False.

    This intentionally re-uses the scheduler's primitives — the only
    place in the codebase that knows how to talk to OAuth providers.
    """
    try:
        td = await build_token_refresh_context(
            db=db, provider=provider, token=token, org_id=token.organization_id
        )
        if td.get("assertion_source_id") and not td.get("context_error"):
            from src.services.oauth_assertion_bindings import request_trusted_renewal

            if not await request_trusted_renewal(token.id, token.organization_id):
                return False
            await db.refresh(token)
            return _is_token_fresh(token)
        outcome = await refresh_oauth_token_http(td)
    except Exception:
        # Don't log the exception verbatim — OAuth provider error responses
        # propagated through here can echo client tokens back. Caller logs
        # the resolution failure with a stable category.
        logger.warning("MCP auth: refresh raised for token %s", token.id)
        return False

    if outcome.get("temporary_failure"):
        raise ToolDispatchError("The provider is temporarily unavailable. Try again later.")
    if not outcome.get("success"):
        # Don't log outcome["error"] verbatim — OAuth provider error responses can
        # echo client tokens or other sensitive material back. We only need to
        # know that refresh failed; the error type/category is captured upstream
        # by the OAuth provider service's own logs.
        logger.info("MCP auth: refresh failed for token %s", token.id)
        return False

    token.encrypted_access_token = outcome["encrypted_access_token"]
    token.expires_at = outcome["expires_at"]
    if outcome.get("encrypted_refresh_token"):
        token.encrypted_refresh_token = outcome["encrypted_refresh_token"]
    if outcome.get("scopes"):
        token.scopes = outcome["scopes"]
    await db.commit()
    return True


def _decode_access_token(token: OAuthToken) -> str:
    """Decrypt the access token bytes from an OAuthToken row."""
    raw = token.encrypted_access_token
    return decrypt_secret(raw.decode() if isinstance(raw, bytes) else raw)


def service_token_binding_error(
    connection: MCPConnection, token: OAuthToken | None
) -> str | None:
    """Return why ``token`` cannot back ``connection``'s service identity.

    A service token is scoped to the same organization and OAuth provider as
    the connection, and must never carry a user identity. A configured
    per-org endpoint override does not change that ownership. This validates
    the persisted relationship before any refresh or decryption so stale rows
    cannot cross a tenant boundary.
    """
    if token is None:
        return "service OAuth token is missing"
    if token.organization_id != connection.organization_id:
        return "service OAuth token belongs to a different organization"
    if token.user_id is not None:
        return "service OAuth token is user-bound"

    server = connection.server
    provider_id = server.oauth_provider_id if server is not None else None
    if provider_id is None:
        return "connection server has no OAuth provider"
    if token.provider_id != provider_id:
        return "service OAuth token uses a different OAuth provider"
    if token.mcp_workload_owner_id is not None and (
        token.mcp_workload_owner_id != connection.id or not connection.assertion_source_id
    ):
        return "service OAuth token belongs to a different workload binding"
    if connection.assertion_source_id and token.mcp_workload_owner_id != connection.id:
        return "service OAuth token is missing its workload owner"
    if connection.assertion_source_id and connection.assertion_resource_url != (
        connection.server_url_override or server.server_url
    ):
        return "service OAuth token is bound to a different MCP endpoint"
    return None


async def _service_token_healthy(
    connection: MCPConnection, db: AsyncSession
) -> tuple[OAuthToken, OAuthProvider] | None:
    """Return the healthy service token for a connection, or None.

    "Healthy" means the row exists, refreshes successfully if expired,
    and yields a usable access token after refresh. The check is cheap
    (one read of an already-eager-loaded relationship + at most one
    refresh round-trip) and is deliberately not cached — a vendor
    revoking a token mid-conversation should fail-closed on the next
    call, not serve stale "healthy" verdicts.
    """
    token = connection.service_oauth_token
    if token is None:
        return None
    if service_token_binding_error(connection, token) is not None:
        logger.warning(
            "MCP auth: invalid service OAuth token binding for connection %s",
            connection.id,
        )
        return None

    # Load the provider so we can refresh if needed. The token's provider
    # is not eager-loaded by default on this relationship.
    result = await db.execute(
        select(OAuthProvider).where(OAuthProvider.id == token.provider_id)
    )
    provider = result.scalar_one_or_none()
    if provider is None:
        logger.warning(
            "MCP auth: service token %s on connection %s has no provider",
            token.id,
            connection.id,
        )
        return None

    if _is_token_fresh(token):
        return token, provider

    if await _refresh_token_in_place(token, provider, db):
        return token, provider

    return None


async def _user_token_healthy(
    connection: MCPConnection,
    caller_user_id: UUID,
    db: AsyncSession,
) -> OAuthToken | None:
    """Return the caller's healthy per-user token, or None.

    Looks up the ``UserMCPCredential`` row for ``(caller_user_id,
    connection.id)``, joins to the underlying ``OAuthToken``, and
    refreshes if expired.
    """
    result = await db.execute(
        select(UserMCPCredential)
        .where(
            UserMCPCredential.user_id == caller_user_id,
            UserMCPCredential.connection_id == connection.id,
        )
        .options(selectinload(UserMCPCredential.oauth_token))
    )
    credential = result.scalar_one_or_none()
    if credential is None:
        return None

    token = credential.oauth_token
    if (
        token is None or token.user_id != caller_user_id
        or token.organization_id != connection.organization_id
        or token.provider_id != connection.server.oauth_provider_id
        or token.status in {"failed", "revoked"}
    ):
        return None

    if _is_token_fresh(token):
        return token

    provider_result = await db.execute(
        select(OAuthProvider).where(OAuthProvider.id == token.provider_id)
    )
    provider = provider_result.scalar_one_or_none()
    if provider is None:
        return None

    if await _refresh_token_in_place(token, provider, db):
        return token

    return None


def _build_reauth_url(connection: MCPConnection) -> str:
    """Open the signed-in Bifrost page that starts a fresh OAuth request."""
    return f"/me/connections/{connection.id}/connect"


async def _bound_access(
    db: AsyncSession, connection: MCPConnection, token: OAuthToken, path: ResolutionPath,
) -> tuple[str, ResolutionPath, str]:
    endpoint = connection.server_url_override or connection.server.server_url
    if connection.organization_id is None or token.mcp_destination or connection.server.connection_fields:
        provider = connection.server.oauth_provider
        try:
            if provider is None:
                raise ValueError("Missing OAuth provider")
            endpoint = (await bound_destination(db, connection, token, provider)).url
        except ValueError as exc:
            if path == ResolutionPath.USER_TOKEN:
                raise NeedsReauthError(_build_reauth_url(connection), connection.id) from exc
            raise MisconfigError(connection.id, str(exc)) from exc
    return _decode_access_token(token), path, endpoint


async def resolve_token(
    connection: MCPConnection,
    caller_user_id: UUID | None,
    db: AsyncSession,
) -> tuple[str, ResolutionPath, str]:
    """Resolve which access token to use for an MCP dispatch.

    Args:
        connection: The ``MCPConnection`` row. Its ``service_oauth_token``
            relationship must already be loaded (the ORM does this with
            ``lazy="joined"`` on the FK).
        caller_user_id: The user invoking the tool, or ``None`` for an
            autonomous run (scheduled, webhook without user claim).
        db: Active async session. Refreshes that succeed are committed
            here; the caller's outer transaction sees the updated tokens.

    Returns:
        The access token, the resolution path for auditing, and the resolved
        server URL for this grant.

    Raises:
        NeedsReauthError: The caller needs a new personal grant.
        MisconfigError: The administrator must repair a shared connection.
    """
    # Determine if this connection's OAuth flow allows per-user delegation.
    # client_credentials has NO per-user mode — there's no user OAuth flow
    # to invoke; the only credential is the service token.
    provider = (
        connection.server.oauth_provider
        if connection.server is not None
        else None
    )
    flow_type = provider.oauth_flow_type if provider else None
    if connection.server is None or not connection.server.is_active:
        raise MisconfigError(connection.id, "This server is inactive.")
    if connection.organization_id is None and (
        not is_private_catalog(connection) or caller_user_id is None or flow_type != "authorization_code"
    ):
        raise MisconfigError(connection.id, "This catalog requires a personal account.")
    user_delegation_possible = (
        flow_type == "authorization_code" and connection.server.allow_personal_connections
        and connection.use_personal_connections
    )

    if caller_user_id is not None:
        # Path 1: per-user credential healthy (chat OR webhook with claim).
        # Only meaningful for authorization_code flow; for client_credentials
        # there's no user OAuth path so this lookup is skipped.
        if user_delegation_possible:
            # The grant and the endpoint must come from the same client.
            connection = await personal_client_for_user(db, connection, caller_user_id)
            user_token = await _user_token_healthy(
                connection, caller_user_id, db
            )
            if user_token is not None:
                return await _bound_access(db, connection, user_token, ResolutionPath.USER_TOKEN)

        # Shared Chat credentials are only eligible on shared connections.
        if connection.available_in_chat and not user_delegation_possible:
            healthy = await _service_token_healthy(connection, db)
            if healthy is not None:
                token, _ = healthy
                return await _bound_access(db, connection, token, ResolutionPath.SERVICE_FALLBACK_CHAT)

        # Path 3: chat caller, no fallback. For authorization_code flows the
        # user can recover by re-OAuthing personally → NeedsReauthError. For
        # client_credentials there's no user-facing recovery; only an admin
        # can fix by enabling the Available-in-chat flag → MisconfigError.
        if not user_delegation_possible:
            raise MisconfigError(
                connection_id=connection.id,
                reason=(
                    "This connection has no usable service account for Chat "
                    "and personal sign-in is unavailable."
                ),
            )
        raise NeedsReauthError(
            reauth_url=_build_reauth_url(connection),
            connection_id=connection.id,
        )

    # Path 4: autonomous + flag set + service token healthy
    if connection.available_to_autonomous:
        healthy = await _service_token_healthy(connection, db)
        if healthy is not None:
            token, _ = healthy
            return await _bound_access(db, connection, token, ResolutionPath.SERVICE_FALLBACK_AUTONOMOUS)

    # Path 5: should never reach here — planner missed a case
    raise MisconfigError(
        connection_id=connection.id,
        reason=(
            "autonomous caller reached dispatch on a connection without "
            "available_to_autonomous=True and a healthy service token; "
            "resolve_agent_tools should have filtered this tool out at planning"
        ),
    )
