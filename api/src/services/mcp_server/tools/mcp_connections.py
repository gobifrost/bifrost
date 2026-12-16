"""Thin REST parity tools for MCP connection field management."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from src.services.mcp_server.tool_result import ToolResult, error_result, success_result
from src.services.mcp_server.tools._http_bridge import call_rest


def _inspection(payload: Any) -> dict[str, Any]:
    """Expose override values and source labels, never credentials or resolved values."""
    if not isinstance(payload, dict):
        return {"body": payload}
    return {
        "connection_field_overrides": payload.get("connection_field_overrides", {}),
        "connection_field_sources": payload.get("connection_field_sources", []),
    }


async def bifrost_mcp_connection_fields_get(
    context: Any, connection_id: str
) -> ToolResult:
    """Inspect non-secret overrides and effective sources for one MCP connection."""
    try:
        UUID(connection_id)
    except (TypeError, ValueError):
        return error_result(f"connection_id must be a UUID, got {connection_id!r}")
    status_code, payload = await call_rest(
        context, "GET", f"/api/mcp-connections/{connection_id}"
    )
    if status_code != 200:
        return error_result(
            f"bifrost_mcp_connection_fields_get failed: HTTP {status_code}",
            {"body": payload},
        )
    return success_result("Inspected MCP connection fields", _inspection(payload))


async def bifrost_mcp_connection_fields_update(
    context: Any, connection_id: str, connection_field_overrides: dict[str, str]
) -> ToolResult:
    """Replace MCP overrides; pass an empty object to clear every override."""
    try:
        UUID(connection_id)
    except (TypeError, ValueError):
        return error_result(f"connection_id must be a UUID, got {connection_id!r}")
    status_code, payload = await call_rest(
        context,
        "PATCH",
        f"/api/mcp-connections/{connection_id}",
        json_body={"connection_field_overrides": connection_field_overrides},
    )
    if status_code != 200:
        return error_result(
            f"bifrost_mcp_connection_fields_update failed: HTTP {status_code}",
            {"body": payload},
        )
    return success_result("Updated MCP connection fields", _inspection(payload))


TOOLS = [
    (
        "bifrost_mcp_connection_fields_get",
        "Inspect MCP Connection Fields",
        "Inspect non-secret MCP connection field overrides and their effective sources.",
    ),
    (
        "bifrost_mcp_connection_fields_update",
        "Update MCP Connection Fields",
        "Replace non-secret MCP connection field overrides; an empty object clears them.",
    ),
]


def register_tools(mcp: Any, get_context_fn: Any) -> None:
    """Register MCP connection field tools through the normal REST bridge."""
    from src.services.mcp_server.generators.fastmcp_generator import register_tool_with_context

    functions = {
        "bifrost_mcp_connection_fields_get": bifrost_mcp_connection_fields_get,
        "bifrost_mcp_connection_fields_update": bifrost_mcp_connection_fields_update,
    }
    for tool_id, _name, description in TOOLS:
        register_tool_with_context(mcp, functions[tool_id], tool_id, description, get_context_fn)
