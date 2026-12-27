"""Native Chat exposes only explicitly granted addressed-thread correspondence."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from src.models.enums import ADDRESSED_CHANNEL, MessageRole
from src.models.orm import Conversation, Message, ThreadGrant
from src.models.orm.agent_intake import AgentConversationAddress


pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


async def test_granted_addressed_thread_is_read_only_and_hides_tool_trace(
    db_session, e2e_client, platform_admin, alice_user, org1, monkeypatch,
):
    from src.jobs.platform.base import PlatformJobContext
    from src.jobs.platform.chat_presentation import ChatPresentationPayload, run_chat_presentation
    from src.models.orm.agent_intake import ChatSourceStyle
    from src.services import chat_presentation as display

    subject = f"inbox.{uuid4().hex}"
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
            "subject": subject,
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
            id=message_ids[0], conversation_id=thread_id, sequence=3,
            role=MessageRole.USER, content="Customer needs an update",
            thread_input={"author": "Customer"},
        ),
        Message(
            id=message_ids[1], conversation_id=thread_id, sequence=2,
            role=MessageRole.TOOL_CALL, content=None,
            tool_calls=[{"id": "private-call", "name": "secret_lookup", "arguments": {"token": "hidden"}}],
        ),
        Message(
            id=message_ids[2], conversation_id=thread_id, sequence=1,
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
        detail = e2e_client.get(f"/api/chat/conversations/{thread_id}", headers=alice_user.headers)
        assert detail.status_code == 200, detail.text

        state = e2e_client.get(
            f"/api/chat/conversations/{thread_id}/state", headers=alice_user.headers,
        )
        assert state.status_code == 200, state.text
        payload = state.json()
        for item in (listed, detail.json(), payload["conversation"]):
            assert item["read_only"] is True
            assert item["title"] == "Customer needs an update"
            assert item["source_label"] == "External Chat"
            assert item["source_icon"] is None and item["source_color"] is None
            assert "sharing-fixture" not in str(item)
            assert "private result" not in str(item)
        assert detail.json()["message_count"] == payload["conversation"]["message_count"] == 2
        assert detail.json()["needs_presentation"] is True
        assert e2e_client.post(
            f"/api/chat/conversations/{thread_id}/presentation?regenerate=true", headers=alice_user.headers,
        ).status_code == 403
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

        # This fixture predates presentation jobs. Run the reader's backfill
        # against the committed thread, then check a second open is free.
        calls = []

        async def complete(db, instructions, source):
            calls.append(source)
            if "source metadata" in instructions:
                return '{"label":"Customer Inbox","icon":"mail","color":"teal"}'
            return "Customer Update Request"

        monkeypatch.setattr(display, "_complete", complete)
        context = PlatformJobContext(
            job_id=uuid4(), lease_token=uuid4(), organization_id=organization_id,
            requested_by_user_id=str(reader_id), requested_by_email="", requested_by_name="Reader",
        )
        await run_chat_presentation(context, ChatPresentationPayload(conversation_id=thread_id))
        assert len(calls) == 2
        assert subject in calls[0] and "sharing-fixture" not in calls[0]
        assert calls[1] == "Customer needs an update"
        path = f"/api/chat/conversations/{thread_id}"
        filled = e2e_client.get(path, headers=alice_user.headers).json()
        assert filled["title"] == "Customer Update Request"
        assert filled["needs_presentation"] is False
        assert (filled["source_label"], filled["source_icon"], filled["source_color"]) == (
            "Customer Inbox", "mail", "teal",
        )
        existing = e2e_client.post(f"{path}/presentation", headers=alice_user.headers)
        assert existing.status_code == 200 and existing.json() is None
    finally:
        await db_session.execute(delete(ChatSourceStyle).where(ChatSourceStyle.subject == subject))
        await db_session.execute(delete(Conversation).where(Conversation.id == thread_id))
        await db_session.commit()


async def test_chat_presentation_reuses_scoped_source_and_generates_only_missing_fields(
    db_session, platform_admin, org1, org2, monkeypatch,
):
    import json
    from sqlalchemy import select
    from src.models.orm.agent_intake import ChatSourceStyle
    from src.services import chat_presentation as display

    owner = UUID(str(platform_admin.user_id))
    subject = f"custom.inbox.{uuid4().hex}"
    calls = []

    async def complete(db, instructions, source):
        calls.append(source)
        if "source metadata" in instructions:
            return json.dumps({"label": "Customer Inbox", "icon": "mail", "color": "blue"})
        return "Investigate Missing Delivery"

    monkeypatch.setattr(display, "_complete", complete)
    first = AgentConversationAddress(owner_id=owner, organization_id=UUID(org1["id"]), address={"subject": subject})
    second = AgentConversationAddress(owner_id=owner, organization_id=UUID(org2["id"]), address={"subject": subject})
    conversation = Conversation(id=uuid4(), user_id=owner, channel=ADDRESSED_CHANNEL, is_active=True)
    db_session.add(conversation)
    await db_session.flush()
    previous_time = conversation.updated_at
    try:
        await display.generate_source(db_session, first)
        await display.generate_source(db_session, first)
        assert len(calls) == 1
        assert json.loads(calls[0]) == {"subject": subject, "existing": {}}
        style = (await db_session.scalars(select(ChatSourceStyle).where(ChatSourceStyle.subject == subject))).one()
        style.label, style.color = "Existing Name", None
        await db_session.flush()
        await display.generate_source(db_session, first)
        assert (style.label, style.color) == ("Existing Name", "blue")
        assert json.loads(calls[-1])["existing"] == {"label": "Existing Name", "icon": "mail"}
        await display.generate_source(db_session, second)
        assert len(calls) == 3
        await display.generate_source(db_session, first, regenerate=True)
        assert style.label == "Customer Inbox"
        assert len(calls) == 4
        assert await display.generate_title(db_session, conversation.id, "Where is my order?")
        assert await display.generate_title(db_session, conversation.id, "Later message") is None
        await db_session.refresh(conversation)
        assert conversation.title == "Investigate Missing Delivery"
        assert conversation.updated_at == previous_time
        assert len(calls) == 5
    finally:
        await db_session.rollback()
