"""History-repair tests retained at the Bifrost/Pydantic boundary.

Token estimation, summarization, and tool-output pruning are intentionally not
tested here anymore: Pydantic Harness owns those policies and its configured
capability contract is covered by ``test_agent_runtime.py``.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.models.enums import ADDRESSED_CHANNEL, MessageRole
from src.models.orm import Message
from src.services.agent_executor import AgentExecutor
from src.services.llm import LLMMessage, ToolCallRequest


@pytest.fixture
def executor() -> AgentExecutor:
    session = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    return AgentExecutor(factory)


def test_interleaved_user_message_moves_after_tool_result(executor: AgentExecutor) -> None:
    messages = [
        LLMMessage(
            role="assistant",
            content="Searching",
            tool_calls=[ToolCallRequest(id="c1", name="search", arguments={})],
        ),
        LLMMessage(role="user", content="One more detail"),
        LLMMessage(role="tool", content="Result", tool_call_id="c1", tool_name="search"),
    ]

    repaired = executor._fix_interleaved_messages(messages)

    assert [message.role for message in repaired] == ["assistant", "tool", "user"]
    assert repaired[1].tool_call_id == "c1"


def test_missing_tool_result_gets_interrupted_placeholder(executor: AgentExecutor) -> None:
    messages = [
        LLMMessage(
            role="assistant",
            content=None,
            tool_calls=[ToolCallRequest(id="c1", name="search", arguments={})],
        ),
        LLMMessage(role="user", content="What happened?"),
    ]

    repaired = executor._fix_dangling_tool_calls(messages)

    assert repaired[1].role == "tool"
    assert repaired[1].tool_call_id == "c1"
    assert repaired[1].content == "[Tool execution was interrupted]"


@pytest.mark.asyncio
async def test_history_stops_at_addressed_turn_user_message(executor: AgentExecutor) -> None:
    """A later connector send cannot make the current user turn look historical."""
    current_user_id = uuid4()
    rows = [
        Message(id=uuid4(), role=MessageRole.ASSISTANT, content="Earlier send", sequence=1),
        Message(id=current_user_id, role=MessageRole.USER, content="Current inbound", sequence=2),
        Message(id=uuid4(), role=MessageRole.ASSISTANT, content="Concurrent send", sequence=3),
    ]
    # thread_history reads newest first and restores chronological order.
    matching = MagicMock()
    matching.all.return_value = [rows[1], rows[0]]
    session = executor._session_factory.return_value.__aenter__.return_value
    session.scalars.return_value = matching
    executor._get_default_system_prompt = AsyncMock(return_value="System")

    history = await executor._build_message_history(
        None,
        SimpleNamespace(id=uuid4(), channel=ADDRESSED_CHANNEL),
        up_to_message_id=current_user_id,
    )

    assert [(message.role, message.content) for message in history] == [
        ("system", "System"),
        ("assistant", "Earlier send"),
        ("user", "Current inbound"),
    ]
    session.scalars.assert_awaited_once()
    statement = session.scalars.await_args.args[0]
    assert "sequence <=" in str(statement)
    assert current_user_id in statement.compile().params.values()
