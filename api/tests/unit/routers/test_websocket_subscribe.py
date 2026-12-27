"""Every runtime ``subscribe`` message is acknowledged or denied, never both."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest
from fastapi import WebSocketDisconnect

from src.core.principal import UserPrincipal
from src.routers import websocket as ws_mod

USER_ID = UUID("11111111-1111-1111-1111-111111111111")

# Channel name -> the access check that decides it.
GATES = {
    "execution:e1": "can_access_execution",
    "service:s1": "can_access_service",
    "event-source:s1": "can_access_event_source",
    "history:GLOBAL": "can_access_global_platform",
    "app:draft:a1": "can_access_app",
    "app:live:a1": "can_access_app",
    "package:install": "can_access_global_platform",
    "git:j1": "can_access_global_platform",
    "agent-run:r1": "can_access_agent_run",
    "notification:admins": "can_access_admin_notifications",
    "chat:c1": "can_access_conversation_current",
    "summary-backfill:j1": "can_access_global_platform",
    "platform_workers": "can_access_global_platform",
}


@pytest.fixture
def connections(monkeypatch) -> dict:
    connected: dict = {}
    monkeypatch.setattr(ws_mod.manager, "connections", connected)
    monkeypatch.setattr(ws_mod.manager, "connect", AsyncMock())
    monkeypatch.setattr(ws_mod.manager, "disconnect", MagicMock())
    monkeypatch.setattr(ws_mod.manager, "request_queue_position_refresh", MagicMock())
    monkeypatch.setattr(ws_mod, "_require_live_impersonation", AsyncMock())
    monkeypatch.setattr(ws_mod, "_judge_access_checks", lambda path: None)
    monkeypatch.setattr(ws_mod, "get_current_user_ws", AsyncMock(return_value=UserPrincipal(
        user_id=USER_ID, email="user@example.test", organization_id=None,
    )))
    return connected


async def _subscribe(channel: str):
    """Connect, send one runtime subscribe, and return the socket and its reply."""
    websocket = MagicMock(
        state=SimpleNamespace(),
        send_json=AsyncMock(),
        receive_json=AsyncMock(side_effect=[
            {"type": "subscribe", "channels": [channel]}, WebSocketDisconnect(),
        ]),
    )
    await ws_mod.websocket_connect(websocket, channels=[])
    replies = [call.args[0] for call in websocket.send_json.await_args_list]
    assert replies[0]["type"] == "connected"
    assert len(replies) == 2, replies
    return websocket, replies[1]


@pytest.mark.parametrize(("channel", "gate"), GATES.items())
async def test_allowed_channel_is_registered_and_acknowledged(monkeypatch, connections, channel, gate):
    monkeypatch.setattr(ws_mod, gate, AsyncMock(return_value=True))

    websocket, reply = await _subscribe(channel)

    assert reply == {"type": "subscribed", "channel": channel}
    assert connections == {channel: {websocket}}


@pytest.mark.parametrize(("channel", "gate"), GATES.items())
async def test_refused_channel_is_denied_and_not_registered(monkeypatch, connections, channel, gate):
    monkeypatch.setattr(ws_mod, gate, AsyncMock(return_value=False))

    _, reply = await _subscribe(channel)

    assert reply == {"type": "error", "channel": channel, "message": "Access denied"}
    assert connections == {}


async def test_file_channel_registers_canonically_and_echoes_the_requested_name(monkeypatch, connections):
    monkeypatch.setattr(
        ws_mod, "_authorize_file_subscribe", AsyncMock(return_value="files:shared:GLOBAL")
    )

    websocket, reply = await _subscribe("files:shared:reports")

    assert reply == {"type": "subscribed", "channel": "files:shared:reports"}
    assert connections == {"files:shared:GLOBAL": {websocket}}
