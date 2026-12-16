"""Tool catalog refresh — ``tools/list`` against the vendor.

Service refresh uses the shared credential. An authorized administrator can
explicitly supply their own identity to discover a personal-only catalog.
Its tool descriptions are shared with agents granted the connection, but
the caller's credential and permissions are never shared. Personal discovery
cannot retire tools that another account may still see.

Tools that disappear from the vendor's ``tools/list`` are NOT deleted.
They are flagged ``enabled = False`` with a timestamped
``disabled_reason``. Admin preferences (a manually-disabled tool an admin
wants to keep disabled even if the vendor restores it) are preserved
across sync runs.
"""

from __future__ import annotations

import logging
from copy import deepcopy
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from src.models.orm.external_mcp import MCPConnection, MCPConnectionTool
from src.models.orm.oauth import OAuthProvider
from src.services.mcp_client import client as mcp_client_session
from src.services.mcp_client.auth_resolution import (
    ResolutionPath,
    resolve_token,
    _decode_access_token,
    _is_token_fresh,
    _refresh_token_in_place,
    service_token_binding_error,
)
from src.services.mcp_client.destination import bound_destination
from src.services.mcp_client.icons import discover_icon
from src.services.mcp_client.errors import MisconfigError, ToolDispatchError

logger = logging.getLogger(__name__)

_MANUALLY_DISABLED = "Manually disabled by admin"
_NEW_TOOL_REVIEW_REQUIRED = "Newly discovered tool requires admin approval"
_INPUT_CONTRACT_REVIEW_REQUIRED = (
    "Tool input contract changed; admin approval required"
)
_RESTORED_TOOL_REVIEW_REQUIRED = (
    "Tool returned to server catalog; admin approval required"
)
_REMOVED_FROM_CATALOG_PREFIX = "Removed from server catalog"


async def _resolve_service_token_for_sync(
    connection: MCPConnection, db: AsyncSession
) -> tuple[str, str]:
    """Service-token-only resolver for catalog sync.

    Mirrors ``auth_resolution._service_token_healthy`` but raises
    ``MisconfigError`` directly on failure rather than returning ``None``;
    sync is fail-loud because the only caller is an admin asking to
    populate the catalog.
    """
    token = connection.service_oauth_token
    if token is None:
        raise MisconfigError(
            connection_id=connection.id,
            reason="catalog sync requires a service OAuth token; none configured",
        )
    if service_token_binding_error(connection, token) is not None:
        raise MisconfigError(
            connection_id=connection.id,
            reason="catalog sync requires a valid service OAuth token binding",
        )

    result = await db.execute(
        select(OAuthProvider).where(OAuthProvider.id == token.provider_id)
    )
    provider = result.scalar_one_or_none()
    if provider is None:
        raise MisconfigError(
            connection_id=connection.id,
            reason=f"service OAuth token {token.id} has no provider row",
        )

    if not _is_token_fresh(token):
        if not await _refresh_token_in_place(token, provider, db):
            raise MisconfigError(
                connection_id=connection.id,
                reason=(
                    f"service OAuth token {token.id} expired and refresh failed"
                ),
            )

    endpoint = connection.server_url_override or connection.server.server_url
    if token.mcp_destination or connection.server.connection_fields:
        try:
            endpoint = (await bound_destination(db, connection, token, provider)).url
        except ValueError as exc:
            raise MisconfigError(connection_id=connection.id, reason=str(exc)) from exc
    return _decode_access_token(token), endpoint


async def sync_catalog(
    connection: MCPConnection,
    db: AsyncSession,
    *, personal_user_id: UUID | None = None,
) -> list[MCPConnectionTool]:
    """Fetch ``tools/list`` from the vendor and upsert ``mcp_connection_tools``.

    Args:
        connection: The connection to sync. Must have its ``server`` and
            ``service_oauth_token`` relationships loaded.
        db: Active async session. Upserts and disable-flags are committed
            here.

    Returns:
        The full list of ``MCPConnectionTool`` rows for this connection
        after the upsert (including ones that were disabled by this run).

    Raises:
        MisconfigError: No service token, no provider, or refresh failed.
        ToolDispatchError: The vendor's ``tools/list`` call raised.
    """
    if personal_user_id is None:
        access_token, endpoint = await _resolve_service_token_for_sync(connection, db)
    else:
        if (
            connection.service_oauth_token_id
            or not connection.use_personal_connections
            or not connection.server.allow_personal_connections
        ):
            raise MisconfigError(connection.id, "Only personal-only catalogs can use your account.")
        access_token, identity, endpoint = await resolve_token(connection, personal_user_id, db)
        if identity != ResolutionPath.USER_TOKEN:
            raise MisconfigError(connection.id, "A personal account is required.")

    try:
        async with mcp_client_session.open_session(connection, access_token, server_url=endpoint) as session:
            from mcp.types import PaginatedRequestParams

            # Read the complete snapshot before reconciling any removals. A
            # failed or cyclic page must leave the last approved catalog intact.
            page = await session.list_tools()
            tools = list(page.tools)
            cursors: set[str] = set()
            while page.next_cursor is not None:
                cursor = page.next_cursor
                if cursor in cursors:
                    raise ValueError("The MCP server repeated a tools/list cursor.")
                cursors.add(cursor)
                page = await session.list_tools(params=PaginatedRequestParams(cursor=cursor))
                tools.extend(page.tools)
            info = getattr(session, "server_info", None)
            icons = getattr(info, "icons", None)
            if isinstance(icons, list) and icons:
                await discover_icon(connection.server, endpoint, [str(icon.src) for icon in icons])
    except Exception as exc:
        raise ToolDispatchError(
            f"tools/list failed for connection {connection.id}: {exc}",
            connection_id=connection.id,
        ) from exc

    now = datetime.now(timezone.utc)
    seen_names: set[str] = set()

    # Pre-fetch existing rows for this connection so we can do an in-process
    # diff rather than per-row SELECTs.
    existing_result = await db.execute(
        select(MCPConnectionTool).where(
            MCPConnectionTool.connection_id == connection.id
        )
    )
    existing_by_name: dict[str, MCPConnectionTool] = {
        row.tool_name: row for row in existing_result.scalars().all()
    }

    for tool in tools:
        seen_names.add(tool.name)
        # Persist the external MCP descriptor in the same shape the resolver
        # reads. ``outputSchema`` describes a successful structured-content
        # payload and is optional; absent or non-dict values remain absent
        # rather than being inferred.
        schema = {"inputSchema": deepcopy(tool.input_schema)}
        description = getattr(tool, "description", None)
        if isinstance(description, str):
            schema["description"] = description
        output_schema = getattr(tool, "output_schema", None)
        if isinstance(output_schema, dict):
            schema["outputSchema"] = deepcopy(output_schema)

        existing = existing_by_name.get(tool.name)
        if existing is not None:
            input_contract_changed = (
                existing.tool_schema.get("inputSchema") != schema["inputSchema"]
            )
            existing.tool_schema = schema
            existing.last_seen_at = now
            manually_disabled = (
                not existing.enabled
                and existing.disabled_reason == _MANUALLY_DISABLED
            )
            if input_contract_changed and not manually_disabled:
                # Tool names are the vendor-supplied identity. A changed input
                # contract under the same name can materially change what an
                # agent sends, so require an explicit new approval.
                existing.enabled = False
                existing.disabled_reason = _INPUT_CONTRACT_REVIEW_REQUIRED
            elif (
                not existing.enabled
                and existing.disabled_reason
                and existing.disabled_reason.startswith(_REMOVED_FROM_CATALOG_PREFIX)
            ):
                # A vendor restoration is another catalog change, not an
                # approval. Keep it unavailable until an admin reviews it.
                existing.disabled_reason = _RESTORED_TOOL_REVIEW_REQUIRED
        else:
            new_row = MCPConnectionTool(
                connection_id=connection.id,
                tool_name=tool.name,
                tool_schema=schema,
                # Discovery establishes what the vendor advertises; it does
                # not authorize agents to use a newly named tool.
                enabled=False,
                disabled_reason=_NEW_TOOL_REVIEW_REQUIRED,
                last_seen_at=now,
            )
            db.add(new_row)
            existing_by_name[tool.name] = new_row

    # Mark any rows that didn't appear in the response as removed-by-vendor.
    # Preserve admin manual disables — only flip rows that are currently
    # enabled (admin-disabled rows are already disabled with their own reason).
    for name, row in existing_by_name.items():
        if personal_user_id is not None or name in seen_names:
            continue
        if not row.enabled:
            continue
        row.enabled = False
        row.disabled_reason = f"{_REMOVED_FROM_CATALOG_PREFIX} at {now.isoformat()}"

    await db.commit()

    # Return the post-upsert state — re-fetch with a fresh load so the
    # caller sees the durable rows including any newly-inserted IDs.
    final_result = await db.execute(
        select(MCPConnectionTool)
        .where(MCPConnectionTool.connection_id == connection.id)
        .options(joinedload(MCPConnectionTool.connection))
    )
    return list(final_result.scalars().all())
