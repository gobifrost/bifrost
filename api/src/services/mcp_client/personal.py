"""Select the OAuth client for a personal sign-in without changing tool grants."""
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.orm.external_mcp import MCPConnection, UserMCPCredential
from src.services.connection_fields import inspect_fields
from src.services.mcp_client.destination import is_private_catalog


async def select_personal_client(
    db: AsyncSession,
    connection: MCPConnection,
    template: MCPConnection | None,
    *,
    has_grant: bool = False,
) -> MCPConnection:
    """An org client configures service access unless it changes the personal destination.

    Existing personal grants stay on their original client until disconnected.
    An explicit opt-out stays on the organization row so callers cannot silently
    substitute either the template or a service account.
    """
    if (
        connection.organization_id is None
        or not connection.use_personal_connections
        or has_grant
        or template is None
        or template.server_id != connection.server_id
        or not is_private_catalog(template)
    ):
        return connection
    server = connection.server
    if connection.server_url_override and connection.server_url_override != server.server_url:
        return connection
    if server.connection_fields:
        fields = await inspect_fields(
            db, server.connection_fields, connection.organization_id, connection.connection_field_overrides,
        )
        if any(field.source in {"mapping", "override"} for field in fields):
            return connection
    return template


async def personal_client_for_user(
    db: AsyncSession, connection: MCPConnection, user_id: UUID,
) -> MCPConnection:
    """Resolve a scoped reference from a prompt or an authorized tool invocation."""
    if connection.organization_id is None or not connection.use_personal_connections:
        return connection
    has_grant = select(UserMCPCredential.id).where(
        UserMCPCredential.connection_id == connection.id,
        UserMCPCredential.user_id == user_id,
    ).exists()
    template = await db.scalar(
        select(MCPConnection).where(
            MCPConnection.server_id == connection.server_id,
            MCPConnection.organization_id.is_(None),
            ~has_grant,
        )
    )
    return await select_personal_client(db, connection, template)
