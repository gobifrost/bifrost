"""Canonical tool invocation history persists independently from chat projections."""

from uuid import UUID, uuid4

import pytest
from pydantic_ai.messages import ToolCallPart

from src.models.enums import MessageRole
from src.models.orm import AgentRun, Conversation, Message
from src.models.orm.agents import ConversationToolInvocation
from src.services.conversation_tool_invocations import finish_chat_call, record_call


pytestmark = pytest.mark.e2e


async def test_chat_tool_call_persists_canonical_invocation_and_model_receipt(
    db_session, platform_admin,
) -> None:
    """Viewer-safe state and model history are separately correlated to one call."""
    conversation_id, run_id = uuid4(), uuid4()
    owner_id = UUID(str(platform_admin.user_id))
    db_session.add(Conversation(
        id=conversation_id, user_id=owner_id, title="Invocation history", channel="chat",
    ))
    db_session.add(AgentRun(
        id=run_id, trigger_type="chat", conversation_id=conversation_id, status="completed",
    ))
    await db_session.flush()

    anchor = await record_call(
        db_session,
        conversation_id,
        run_id,
        ToolCallPart("read_customer", {"account": "private"}, "native-call"),
        viewer_input={"account": "Redacted"},
        execution_id="execution-1",
    )
    await finish_chat_call(
        db_session,
        anchor.id,
        state="completed",
        viewer_result={"status": "answered"},
        evidence={"outcome": "success", "result": "private evidence"},
        model_content="bounded model receipt",
    )
    anchor_id = anchor.id
    await db_session.flush()
    db_session.expire_all()

    invocation = await db_session.get_one(ConversationToolInvocation, anchor_id)
    assert invocation.call_id == "native-call"
    assert invocation.audit == {
        "tool_name": "read_customer",
        "arguments": {"account": "private"},
        "outcome": "success",
        "result": "private evidence",
    }
    assert invocation.viewer == {
        "input": {"account": "Redacted"},
        "state": "completed",
        "result": {"status": "answered"},
        "duration_ms": None,
    }
    model_message = await db_session.get_one(Message, invocation.model_message_id)
    assert model_message.role == MessageRole.TOOL
    assert model_message.content == "bounded model receipt"
    assert model_message.tool_call_id == "native-call"
