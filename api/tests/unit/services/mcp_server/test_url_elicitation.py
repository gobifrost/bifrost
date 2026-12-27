"""Wire-level recovery behavior for external MCP personal connections."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp.client.client import Client
from mcp.shared.exceptions import MCPError, UrlElicitationRequiredError
from mcp_types import URL_ELICITATION_REQUIRED

from src.services.mcp_server.server import BifrostMCPServer, MCPContext


def _context() -> MCPContext:
    return MCPContext(
        user_id=uuid4(),
        org_id=uuid4(),
        user_email="person@example.test",
        user_name="Person",
    )


def _needs_reauth_response() -> tuple[int, dict[str, dict[str, object]]]:
    return (
        409,
        {
            "detail": {
                "code": "NEEDS_REAUTH",
                "message": "Calendar access needs reconnecting.",
                "retryable": True,
                "kind": "mcp_server",
                "connection_id": "connection-123",
                "reauth_url": "https://bifrost.example/me/connections/connection-123/connect",
            }
        },
    )


def _server(monkeypatch):
    """Build the real SDK server and bypass only its unrelated access filter."""
    from src.services.mcp_server.middleware import ToolFilterMiddleware

    monkeypatch.setattr(
        "src.services.mcp_server.gateway.get_settings",
        lambda: SimpleNamespace(public_url="https://bifrost.example"),
    )
    server = BifrostMCPServer(_context()).get_fastmcp_server()
    monkeypatch.setattr(
        ToolFilterMiddleware,
        "authorize_tool_call",
        AsyncMock(),
    )
    return server


def test_reconnect_links_are_limited_to_bifrost_connection_routes(monkeypatch):
    """Upstream workflow details cannot make MCP surface arbitrary URLs."""
    from src.services.mcp_server.gateway import _external_details, public_connection_reauth_url

    monkeypatch.setattr(
        "src.services.mcp_server.gateway.get_settings",
        lambda: SimpleNamespace(public_url="https://bifrost.example"),
    )

    assert public_connection_reauth_url("/me/connections/integration/calendar/connect") == (
        "https://bifrost.example/me/connections/integration/calendar/connect"
    )
    assert public_connection_reauth_url(
        "https://bifrost.example/me/connections/connection-123/connect"
    ) == "https://bifrost.example/me/connections/connection-123/connect"
    assert public_connection_reauth_url("https://evil.example/connect") is None
    assert public_connection_reauth_url(
        "/me/connections/connection-123/connect?token=secret"
    ) is None

    assert _external_details({"reauth_url": "https://evil.example/connect"}) == {}


@pytest.mark.asyncio
async def test_url_capable_sdk_client_receives_native_reauth_elicitation(monkeypatch):
    """A capable client gets the protocol recovery signal without a replay."""
    from src.services.mcp_server.tools import gateway

    dispatch = AsyncMock(return_value=_needs_reauth_response())
    monkeypatch.setattr(gateway, "call_rest", dispatch)

    async def accept_elicitation(_context, _params):
        raise AssertionError("A failed tool call must not be retried through elicitation")

    async with Client(
        _server(monkeypatch),
        mode="2026-07-28",
        elicitation_callback=accept_elicitation,
    ) as client:
        with pytest.raises(MCPError) as exc_info:
            await client.call_tool(
                "bifrost_execute_tool",
                {"agent_id": "agent-123", "tool_ref": "tool-123", "arguments": {}},
            )

    assert exc_info.value.code == URL_ELICITATION_REQUIRED
    elicitation = UrlElicitationRequiredError.from_error(exc_info.value.error)
    assert elicitation.message == "Calendar access needs reconnecting."
    assert elicitation.elicitations[0].url == (
        "https://bifrost.example/me/connections/connection-123/connect"
    )
    dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_sdk_client_without_url_elicitation_receives_usable_error_link(monkeypatch):
    """Older clients retain the absolute connect link in their tool error."""
    from src.services.mcp_server.tools import gateway

    dispatch = AsyncMock(return_value=_needs_reauth_response())
    monkeypatch.setattr(gateway, "call_rest", dispatch)

    async with Client(_server(monkeypatch), mode="2026-07-28") as client:
        result = await client.call_tool(
            "bifrost_execute_tool",
            {"agent_id": "agent-123", "tool_ref": "tool-123", "arguments": {}},
        )

    assert result.is_error is True
    payload = result.structured_content
    assert payload is not None
    assert payload["reauth_url"] == "https://bifrost.example/me/connections/connection-123/connect"
    assert payload["connection_id"] == "connection-123"
    assert json.loads(result.content[0].text.split("\n\n", 1)[1]) == payload
    dispatch.assert_awaited_once()


@pytest.mark.asyncio
async def test_sdk_client_drops_untrusted_reauth_link_from_error_details(monkeypatch):
    """A fallback tool error must not surface a provider-controlled URL."""
    from src.services.mcp_server.tools import gateway

    response = _needs_reauth_response()
    response[1]["detail"]["reauth_url"] = "https://evil.example/authorize?token=secret"
    dispatch = AsyncMock(return_value=response)
    monkeypatch.setattr(gateway, "call_rest", dispatch)

    async with Client(_server(monkeypatch), mode="2026-07-28") as client:
        result = await client.call_tool(
            "bifrost_execute_tool",
            {"agent_id": "agent-123", "tool_ref": "tool-123", "arguments": {}},
        )

    assert result.is_error is True
    assert result.structured_content is not None
    assert "reauth_url" not in result.structured_content
    assert "evil.example" not in result.content[0].text
    dispatch.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True])
async def test_agent_scoped_workflow_exposes_same_recovery_once(monkeypatch, native):
    from src.services.mcp_server import server

    monkeypatch.setattr(server, "_get_context_from_token", _context)
    monkeypatch.setattr(server, "_get_agent_id_from_scope", uuid4)
    monkeypatch.setattr("src.services.mcp_server.authorization.load_mcp_caller", AsyncMock(return_value=object()))
    monkeypatch.setattr(
        "src.services.mcp_server.gateway.get_settings",
        lambda: SimpleNamespace(public_url="https://bifrost.example"),
    )
    monkeypatch.setattr(
        "src.services.mcp_server.tools.gateway.get_request_context",
        lambda: SimpleNamespace(client_capabilities=SimpleNamespace(
            elicitation=SimpleNamespace(url={} if native else None),
        )),
    )
    execute = AsyncMock(return_value=SimpleNamespace(
        status=SimpleNamespace(value="Failed"),
        error_type="needs_reauth",
        error="Connect Calendar.",
        details={"reauth_url": "/me/connections/integration/calendar/connect"},
    ))
    monkeypatch.setattr("src.services.execution.agent_workflow_tools.execute_agent_workflow_tool", execute)
    tool = server.WorkflowTool(
        name="calendar", description="Calendar", workflow_id=str(uuid4()),
        workflow_name="Calendar", parameters={"type": "object", "properties": {}},
    )
    if native:
        with pytest.raises(UrlElicitationRequiredError):
            await tool.run({})
    else:
        result = await tool.run({})
        assert result.structured_content is not None
        assert result.structured_content["code"] == "NEEDS_REAUTH"
        assert result.structured_content["reauth_url"] == "https://bifrost.example/me/connections/integration/calendar/connect"
    execute.assert_awaited_once()
