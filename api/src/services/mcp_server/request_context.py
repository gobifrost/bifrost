"""Request-local MCP SDK context for transport-specific recovery behavior."""

from __future__ import annotations

from contextvars import ContextVar, Token

from mcp.server.mcpserver import Context


_request_context: ContextVar[Context | None] = ContextVar(
    "mcp_request_context",
    default=None,
)


def set_request_context(context: Context | None) -> Token[Context | None]:
    """Make the SDK request context available while one tool call is dispatched."""
    return _request_context.set(context)


def reset_request_context(token: Token[Context | None]) -> None:
    """Restore the surrounding task's request context after dispatch."""
    _request_context.reset(token)


def get_request_context() -> Context | None:
    """Return the current MCP SDK request context, if the call came over MCP."""
    return _request_context.get()
