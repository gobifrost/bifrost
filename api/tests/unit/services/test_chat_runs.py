"""Unit tests for public Chat run state."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from src.services.chat_errors import CHAT_FAILURE_MESSAGE, CHAT_TIMEOUT_MESSAGE
from src.services.chat_runs import _run_public


def _run(*, status: str, error: str | None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        conversation_id=uuid4(),
        agent_id=None,
        status=status,
        error=error,
        created_at=datetime.now(timezone.utc),
        started_at=None,
        completed_at=None,
    )


def test_only_native_chats_with_messages_and_no_title_request_backfill() -> None:
    from src.models.orm import Conversation
    from src.services.chat_runs import conversation_public

    now = datetime.now(timezone.utc)
    conversation = Conversation(id=uuid4(), channel="chat", is_active=True, created_at=now, updated_at=now)
    assert not conversation_public(conversation, 0).needs_presentation
    assert conversation_public(conversation, 1).needs_presentation
    conversation.title = "Existing title"
    assert not conversation_public(conversation, 1).needs_presentation
    conversation.title = None
    conversation.channel = "specialist"
    assert not conversation_public(conversation, 1).needs_presentation


def test_run_public_replaces_internal_failure_diagnostic() -> None:
    public_run = _run_public(
        _run(status="failed", error="Traceback: internal implementation detail")
    )

    assert public_run is not None
    assert public_run.error == CHAT_FAILURE_MESSAGE


def test_run_public_uses_timeout_copy() -> None:
    public_run = _run_public(_run(status="timeout", error="Timed out after 300s"))

    assert public_run is not None
    assert public_run.error == CHAT_TIMEOUT_MESSAGE


def test_run_public_preserves_empty_error() -> None:
    public_run = _run_public(_run(status="running", error=None))

    assert public_run is not None
    assert public_run.error is None


def test_historical_assistant_arguments_remain_readable_and_private_child_hides_them():
    from src.models.enums import MessageRole
    from src.models.orm import Message
    from src.services.chat_runs import _public_message

    message = Message(
        id=uuid4(), conversation_id=uuid4(), role=MessageRole.ASSISTANT, sequence=1,
        created_at=datetime.now(timezone.utc), content="Checking the ticket.",
        tool_calls=[{"id": "call", "name": "lookup", "arguments": '{"ticket": 123}'}],
    )
    visible = _public_message(message)
    assert visible.tool_calls is not None
    assert visible.tool_calls[0].arguments == {"ticket": 123}
    assert _public_message(message, redact_tool_evidence=True).tool_calls is None
