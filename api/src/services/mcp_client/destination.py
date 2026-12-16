"""Bind authorization, refresh and tool transport to the same resolved destination."""
from dataclasses import dataclass
from sqlalchemy.ext.asyncio import AsyncSession

from shared.connection_fields import destination_fingerprint, render_scope, render_url
from src.config import get_settings
from src.models.orm.external_mcp import MCPConnection
from src.models.orm.oauth import OAuthProvider, OAuthToken
from src.services.connection_fields import resolve_fields
from src.services.oauth_discovery import validate_public_client


def client_metadata_url() -> str:
    return get_settings().public_url.rstrip("/") + "/api/mcp/oauth/client-metadata.json"


def public_client_id(metadata: dict | None) -> str | None:
    """Offer only the configured HTTPS identity, independent of the browser origin."""
    if not metadata:
        return None
    document = metadata.get("authorization_server_metadata") or metadata
    if not isinstance(document, dict):
        return None
    try:
        validate_public_client(document)
    except ValueError:
        return None
    url = client_metadata_url()
    return url if url.startswith("https://") else None


def is_private_catalog(connection: MCPConnection) -> bool:
    """An approved template catalog can only ever use the caller's own grant."""
    return (
        connection.organization_id is None
        and connection.server.organization_id is None
        and connection.server.is_active
        and connection.server.allow_personal_connections
        and connection.use_personal_connections
        and not connection.available_in_chat
        and not connection.available_to_autonomous
        and not connection.service_oauth_token_id
        and not connection.assertion_source_id
        and not connection.server_url_override
        and not connection.connection_field_overrides
    )


@dataclass(frozen=True)
class Destination:
    url: str
    authorization_url: str
    token_url: str
    scopes: list[str]
    audience: str | None
    fingerprint: str


async def destination(
    db: AsyncSession, connection: MCPConnection, provider: OAuthProvider,
    personal: dict[str, str] | None = None,
) -> Destination:
    server = connection.server
    if not server.is_active or server.organization_id not in (None, connection.organization_id):
        raise ValueError("This server is unavailable for this organization.")
    if connection.organization_id is None:
        if not is_private_catalog(connection) or provider.oauth_flow_type != "authorization_code":
            raise ValueError("Private access is unavailable for this server.")
        if connection.token_endpoint_auth_method != "none" and not connection.encrypted_client_secret:
            raise ValueError("The private OAuth client needs administrator setup.")
    values = dict(provider.token_url_defaults or {})
    values.update(await resolve_fields(db, server.connection_fields or [], connection.organization_id,
                                       connection.connection_field_overrides or {}, personal))
    url = render_url(connection.server_url_override or server.server_url, values)
    auth = render_url(provider.authorization_url, values) if provider.authorization_url else ""
    token = render_url(provider.token_url, values) if provider.token_url else ""
    scopes = [render_scope(s, values) for s in provider.scopes or []]
    audience = render_scope(provider.audience, values) if provider.audience else None
    fingerprint = destination_fingerprint(
        str(connection.id), str(connection.organization_id), str(provider.id), connection.client_id,
        url, auth, token, audience or "", *scopes,
    )
    return Destination(url, auth, token, scopes, audience, fingerprint)


async def bound_destination(
    db: AsyncSession, connection: MCPConnection, token: OAuthToken, provider: OAuthProvider,
) -> Destination:
    if connection.organization_id is None and (not token.user_id or not token.mcp_destination):
        raise ValueError("A personal grant is required for this template.")
    if token.user_id and not (connection.server.allow_personal_connections and connection.use_personal_connections):
        raise ValueError("Personal connections are disabled.")
    if token.provider_id != connection.server.oauth_provider_id or token.organization_id != connection.organization_id:
        raise ValueError("The connection no longer matches this account.")
    resolved = await destination(db, connection, provider, token.mcp_field_values)
    if (token.mcp_destination or connection.server.connection_fields) and token.mcp_destination != resolved.fingerprint:
        raise ValueError("The connection destination changed. Reconnect before continuing.")
    return resolved
