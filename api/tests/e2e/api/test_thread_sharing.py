"""Native Chat exposes only explicitly granted addressed-thread correspondence."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from src.models.enums import ADDRESSED_CHANNEL, MessageRole
from src.models.orm import Conversation, Message, ThreadGrant
from src.models.orm.agent_intake import AgentConversationAddress


pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


async def test_granted_addressed_thread_is_read_only_and_hides_tool_trace(
    db_session, e2e_client, platform_admin, alice_user, org1,
):
    thread_id = uuid4()
    key = uuid4().hex
    owner_id = UUID(str(platform_admin.user_id))
    reader_id = UUID(str(alice_user.user_id))
    organization_id = UUID(org1["id"])
    message_ids = [uuid4() for _ in range(4)]
    conversation = Conversation(
        id=thread_id,
        user_id=owner_id,
        channel=ADDRESSED_CHANNEL,
        is_active=True,
    )
    db_session.add(conversation)
    await db_session.flush()
    db_session.add(AgentConversationAddress(
        key=key,
        conversation_id=thread_id,
        owner_id=owner_id,
        organization_id=organization_id,
        address={
            "subject": "ticket.public",
            "tenant_id": "sharing-fixture",
            "external_conversation_id": str(thread_id),
        },
    ))
    db_session.add(ThreadGrant(
        thread_id=thread_id,
        user_id=reader_id,
        granted_by_user_id=owner_id,
    ))
    db_session.add_all([
        Message(
            id=message_ids[0], conversation_id=thread_id, sequence=1,
            role=MessageRole.USER, content="Customer needs an update",
            thread_input={"author": "Customer"},
        ),
        Message(
            id=message_ids[1], conversation_id=thread_id, sequence=2,
            role=MessageRole.TOOL_CALL, content=None,
            tool_calls=[{"id": "private-call", "name": "secret_lookup", "arguments": {"token": "hidden"}}],
        ),
        Message(
            id=message_ids[2], conversation_id=thread_id, sequence=3,
            role=MessageRole.TOOL, content="private result", tool_call_id="private-call",
        ),
        Message(
            id=message_ids[3], conversation_id=thread_id, sequence=4,
            role=MessageRole.ASSISTANT, content="We are investigating the issue.",
        ),
    ])
    await db_session.commit()
    try:
        # Owning a connector address does not make it a native Chat item.
        owner_list = e2e_client.get("/api/chat/conversations", headers=platform_admin.headers)
        assert owner_list.status_code == 200, owner_list.text
        assert str(thread_id) not in {row["id"] for row in owner_list.json()}

        shared_list = e2e_client.get("/api/chat/conversations", headers=alice_user.headers)
        assert shared_list.status_code == 200, shared_list.text
        listed = next(row for row in shared_list.json() if row["id"] == str(thread_id))
        assert listed["read_only"] is True

        state = e2e_client.get(
            f"/api/chat/conversations/{thread_id}/state", headers=alice_user.headers,
        )
        assert state.status_code == 200, state.text
        payload = state.json()
        assert payload["active_run"] is None
        assert payload["events"] == []
        assert payload["conversation"]["user_id"] is None
        assert [message["id"] for message in payload["messages"]] == [
            str(message_ids[0]), str(message_ids[3]),
        ]
        assert payload["messages"][0]["author"] == "Customer"
        assert all(message["tool_calls"] is None for message in payload["messages"])
        assert "private result" not in state.text
        assert "secret_lookup" not in state.text
    finally:
        await db_session.execute(delete(Conversation).where(Conversation.id == thread_id))
        await db_session.commit()
