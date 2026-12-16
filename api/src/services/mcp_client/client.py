"""Streamable HTTP MCP client wrapper, per connection.

Exactly one transport: ``mcp.client.streamable_http.streamable_http_client``.
No SSE, no stdio — both are deliberately omitted. If a future requirement
lands for stdio transport (e.g. a local development server), it goes in a
separate module rather than as a parallel branch here, so the public surface
stays small and the failure modes stay predictable.

The caller — ``dispatch.invoke`` and ``catalog_sync.sync_catalog`` — owns
auth resolution. By the time we get the ``access_token`` here, the caller
has already decided whether the vendor will see the user identity or the
service identity. This module only carries bytes over a wire.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from src.models.orm.external_mcp import MCPConnection

if TYPE_CHECKING:
    from mcp import ClientSession

logger = logging.getLogger(__name__)


def _resolve_server_url(connection: MCPConnection) -> str:
    """Pick the URL to dial for a connection.

    Per-org URL overrides (``server_url_override``) take precedence over
    the template's default URL. Most orgs leave the override blank.
    """
    return connection.server_url_override or connection.server.server_url


@asynccontextmanager
async def open_session(
    connection: MCPConnection,
    access_token: str,
    *, server_url: str | None = None,
) -> AsyncIterator[ClientSession]:
    """Open an initialized Streamable HTTP MCP session for a connection.

    Yields a fully-initialized ``ClientSession`` ready for ``list_tools()``,
    ``call_tool(...)``, etc. The session is torn down when the ``async with``
    block exits.

    Args:
        connection: The ``MCPConnection`` row whose server URL (or override)
            we dial. The connection's ``server`` relationship must already
            be loaded — callers fetch it with ``joinedload`` or rely on the
            ORM's eager-load default.
        access_token: The Bearer token to send. Resolution of which token
            to use (per-user vs. shared service) happens in ``auth_resolution``;
            this layer is auth-agnostic.
    """
    # Imported lazily so the mcp SDK (and its sse_starlette/uvicorn deps)
    # stays out of the worker import closure (tests/unit/test_import_hygiene.py).
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    server_url = server_url or _resolve_server_url(connection)
    headers = {"Authorization": f"Bearer {access_token}"}

    logger.debug(
        "Opening MCP session: connection=%s", connection.id,
    )

    # v1 did not cap SSE event sizes; preserve existing large tool results.
    async with create_mcp_http_client(headers=headers) as http_client:
        async with streamable_http_client(
            server_url, http_client=http_client, max_sse_event_size=None
        ) as (
            read_stream,
            write_stream,
        ):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session
