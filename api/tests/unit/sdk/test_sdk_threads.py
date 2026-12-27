from __future__ import annotations

import importlib
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

from bifrost.models import AgentConversationAddress
from bifrost.threads import threads


def _threads_module():
    if "bifrost.threads" not in sys.modules:
        importlib.import_module("bifrost.threads")
    return sys.modules["bifrost.threads"]


@pytest.mark.asyncio
async def test_append_sends_display_author_without_execution_identity(monkeypatch):
    response = MagicMock(status_code=201, is_success=True)
    response.json.return_value = {
        "thread_id": "thread-1", "message_id": "message-1", "duplicate": False,
    }
    client = MagicMock()
    client.engine_request = AsyncMock(return_value=response)
    monkeypatch.setattr(_threads_module(), "get_client", lambda: client)
    address = AgentConversationAddress(tenant_id="tenant-1", external_conversation_id="dm-1")

    appended = await threads.append(
        address,
        external_message_id="activity-5",
        content="Your appointment starts at 2.",
        author="Connector display name",
        sent=True,
    )

    assert appended.message_id == "message-1"
    client.engine_request.assert_awaited_once_with(
        "POST", "/api/threads/append", json={
            "address": address.model_dump(),
            "external_message_id": "activity-5",
            "content": "Your appointment starts at 2.",
            "author": "Connector display name",
            "sent": True,
            "organization_id": None,
            "input_request_id": None,
        },
    )


@pytest.mark.asyncio
async def test_share_revoke_and_update_use_thread_routes(monkeypatch):
    response = MagicMock(status_code=200, is_success=True)
    response.json.return_value = {
        "id": "thread-1", "address": {}, "owner_id": "owner-1", "status": "open",
        "grants": [], "read_only": False,
    }
    delete = MagicMock(status_code=204, is_success=True)
    client = MagicMock()
    client.engine_request = AsyncMock(side_effect=[response, delete, response])
    monkeypatch.setattr(_threads_module(), "get_client", lambda: client)

    await threads.share("thread-1", user_ids=["user-1"], role_ids=["role-1"])
    await threads.revoke("thread-1", "grant-1")
    await threads.update("thread-1", status="done", assignee_user_id="user-2")

    assert client.engine_request.await_args_list[0].args == ("POST", "/api/threads/thread-1/share")
    assert client.engine_request.await_args_list[0].kwargs["json"] == {
        "user_ids": ["user-1"], "role_ids": ["role-1"],
    }
    assert client.engine_request.await_args_list[1].args == (
        "DELETE", "/api/threads/thread-1/share/grant-1",
    )
    assert client.engine_request.await_args_list[2].kwargs["json"] == {
        "status": "done", "assignee_user_id": "user-2",
    }


@pytest.mark.asyncio
async def test_update_omits_an_unchanged_assignee(monkeypatch):
    response = MagicMock(status_code=200, is_success=True)
    response.json.return_value = {
        "id": "thread-1", "address": {}, "owner_id": "owner-1", "status": "done",
        "grants": [], "read_only": False,
    }
    client = MagicMock()
    client.engine_request = AsyncMock(return_value=response)
    monkeypatch.setattr(_threads_module(), "get_client", lambda: client)

    await threads.update("thread-1", status="done")

    client.engine_request.assert_awaited_once_with(
        "PATCH", "/api/threads/thread-1", json={"status": "done"},
    )


@pytest.mark.asyncio
async def test_update_can_explicitly_clear_an_assignee(monkeypatch):
    response = MagicMock(status_code=200, is_success=True)
    response.json.return_value = {
        "id": "thread-1", "address": {}, "owner_id": "owner-1", "status": "open",
        "grants": [], "read_only": False,
    }
    client = MagicMock()
    client.engine_request = AsyncMock(return_value=response)
    monkeypatch.setattr(_threads_module(), "get_client", lambda: client)

    await threads.update("thread-1", assignee_user_id=None)

    client.engine_request.assert_awaited_once_with(
        "PATCH", "/api/threads/thread-1", json={"assignee_user_id": None},
    )
