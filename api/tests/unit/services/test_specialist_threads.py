"""Authorization invariants for persisted specialist child threads."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.models.orm import AgentRun, Conversation, Message, SpecialistThread
from src.services.specialist_threads import (
    SPECIALIST_THREAD_TRIGGER,
    SpecialistThreadAccess,
    _record_terminal_finding,
)
from src.services.chat_runs import _project_specialist_event


pytestmark = pytest.mark.asyncio


def test_specialist_thread_keeps_the_responder_separate_from_execution_authority() -> None:
    """A technician's reply must not become the identity used by the worker."""
    author_id = uuid4()
    technician_id = uuid4()
    parent_run_id = uuid4()
    thread = SimpleNamespace(
        author_user_id=author_id,
        resume_user_id=technician_id,
        parent_run_id=parent_run_id,
    )

    access = SpecialistThreadAccess.from_thread(thread)

    assert access.can_read(author_id)
    assert access.can_read(technician_id)
    assert access.can_submit(author_id)
    assert access.can_submit(technician_id)
    assert not access.can_read(uuid4())
    assert access.parent_run_id == parent_run_id
    assert SPECIALIST_THREAD_TRIGGER == "specialist_thread"


def test_specialist_event_never_replays_raw_tool_evidence() -> None:
    event = {
        "type": "chat_run_event",
        "payload": {
            "type": "tool_result",
            "tool_call": {"arguments": {"private": "parent-only"}},
            "tool_result": {"raw": "secret evidence"},
            "tool_progress": {"message": "private progress"},
            "conversation_id": str(uuid4()),
        },
    }

    projected = _project_specialist_event(event)

    assert projected["payload"] == {
        "type": "tool_result",
        "conversation_id": event["payload"]["conversation_id"],
    }
    assert event["payload"]["tool_result"] == {"raw": "secret evidence"}


async def test_terminal_findings_keep_per_run_durable_child_and_parent_anchors(
    db_session, seed_user
) -> None:
    """A retry is idempotent, while a later authorized turn gets new anchors."""
    parent = Conversation(id=uuid4(), user_id=seed_user.id, channel="chat")
    child = Conversation(id=uuid4(), user_id=seed_user.id, channel="specialist")
    parent_run = AgentRun(id=uuid4(), trigger_type="chat", status="completed")
    first = AgentRun(
        id=uuid4(),
        trigger_type=SPECIALIST_THREAD_TRIGGER,
        status="completed",
        conversation_id=child.id,
        parent_run_id=parent_run.id,
        output={"text": "First safe finding"},
        run_metadata={},
    )
    thread = SpecialistThread(
        conversation_id=child.id,
        parent_conversation_id=parent.id,
        parent_run_id=parent_run.id,
        author_user_id=seed_user.id,
        status="completed",
        authority={},
    )
    db_session.add_all([parent, child, parent_run])
    await db_session.flush()
    db_session.add_all([first, thread])
    await db_session.flush()

    await _record_terminal_finding(db_session, thread, first)
    await _record_terminal_finding(db_session, thread, first)
    await db_session.flush()

    first_child_id = first.run_metadata["specialist_finding_message_id"]
    first_parent_id = first.run_metadata["specialist_parent_receipt_message_id"]
    assert first_child_id != "None"
    assert first_parent_id != "None"
    assert str(thread.finding_message_id) == first_child_id
    assert str(thread.receipt_message_id) == first_parent_id

    second = AgentRun(
        id=uuid4(),
        trigger_type=SPECIALIST_THREAD_TRIGGER,
        status="completed",
        conversation_id=child.id,
        parent_run_id=parent_run.id,
        output={"text": "Second safe finding"},
        run_metadata={},
    )
    db_session.add(second)
    await db_session.flush()
    await _record_terminal_finding(db_session, thread, second)
    await db_session.flush()

    assert second.run_metadata["specialist_finding_message_id"] != first_child_id
    assert second.run_metadata["specialist_parent_receipt_message_id"] != first_parent_id
    child_messages = list(
        (
            await db_session.scalars(
                select(Message)
                .where(Message.conversation_id == child.id)
                .order_by(Message.sequence)
            )
        )
    )
    parent_messages = list(
        (await db_session.scalars(select(Message).where(Message.conversation_id == parent.id)))
    )
    assert [message.content for message in child_messages] == [
        "First safe finding",
        "Second safe finding",
    ]
    assert len(parent_messages) == 2


async def test_revoked_execution_authority_withholds_finding_and_reopens_question(db_session, seed_user):
    from pydantic_ai.conversation import Conversation as NativeConversation

    from src.services.specialist_threads import SpecialistTurn, finish

    child = Conversation(id=uuid4(), user_id=seed_user.id)
    run = AgentRun(id=uuid4(), conversation_id=child.id, trigger_type=SPECIALIST_THREAD_TRIGGER,
                   status="completed", output={"text": "Private finding"})
    authority = {"acting_user_id": str(seed_user.id), "agent_id": str(uuid4())}
    thread = SpecialistThread(
        conversation_id=child.id, author_user_id=seed_user.id, authority=authority,
        status="queued", pending_tool_call_id="old-question",
        pending_question={"status": "answered", "reply_run_id": str(run.id)},
    )
    db_session.add(child)
    await db_session.flush()
    db_session.add_all([run, thread])
    await db_session.flush()
    turn = SpecialistTurn(child.id, uuid4(), None, None, None, (), authority)
    seed_user.is_active = False
    await db_session.flush()

    await finish(db_session, run, turn, NativeConversation(messages=[]))

    assert run.status == "failed"
    assert run.output is None
    assert thread.finding_message_id is None
    assert thread.checkpoint is None
    assert thread.pending_question == {"status": "open"}
    assert thread.status == "awaiting_input"


async def test_respondent_with_child_read_access_cannot_cancel_delegators_work(monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from fastapi import HTTPException

    from src.services import chat_runs

    owner, respondent, child = uuid4(), uuid4(), uuid4()
    run = AgentRun(id=uuid4(), conversation_id=child, acting_user_id=owner, status="running")
    db = AsyncMock()
    db.execute.return_value = MagicMock()
    db.execute.return_value.scalar_one_or_none.return_value = run
    monkeypatch.setattr(chat_runs, "load_conversation_or_404", AsyncMock(
        return_value=Conversation(id=child, user_id=owner, channel="specialist"),
    ))
    cancel = AsyncMock()
    monkeypatch.setattr(chat_runs, "request_agent_run_cancel", cancel)
    with pytest.raises(HTTPException) as denied:
        await chat_runs.cancel_chat_run(db, SimpleNamespace(ctx=SimpleNamespace(user_id=respondent)), run.id)
    assert denied.value.status_code == 404
    cancel.assert_not_awaited()
