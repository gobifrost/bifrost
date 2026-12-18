"""Provider-boundary coverage for the reserved final response."""

from typing import Literal
from unittest.mock import MagicMock

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RunUsage

from src.services.agent_runtime.budgets import (
    AgentRunBudget,
    BudgetWindDown,
)


@pytest.mark.asyncio
async def test_wind_down_filters_every_function_tool() -> None:
    capability = BudgetWindDown(
        AgentRunBudget(max_requests=10, max_total_tokens=20_000)
    )
    ctx = MagicMock(usage=RunUsage(input_tokens=8_000))

    assert await capability.prepare_tools(ctx, [MagicMock(), MagicMock()]) == []


@pytest.mark.asyncio
async def test_wind_down_keeps_text_and_discards_stale_tool_intent() -> None:
    capability = BudgetWindDown(
        AgentRunBudget(max_requests=10, max_total_tokens=20_000)
    )
    ctx = MagicMock(usage=RunUsage(input_tokens=8_000))
    response = ModelResponse(
        parts=[
            TextPart(content="Here is the responsible handoff."),
            ToolCallPart(
                tool_name="update_ticket",
                args={"ticket_id": 42},
                tool_call_id="stale-call",
            ),
        ],
        finish_reason="tool_call",
    )

    result = await capability.after_model_request(
        ctx,
        request_context=MagicMock(
            messages=[
                ModelRequest(
                    parts=[
                        ToolReturnPart(
                            tool_name="get_ticket",
                            content={"ticket_id": 42},
                            tool_call_id="completed-call",
                        )
                    ]
                )
            ]
        ),
        response=response,
    )

    assert result.finish_reason == "stop"
    assert len(result.parts) == 1
    assert isinstance(result.parts[0], TextPart)
    assert result.parts[0].content.startswith("Here is the responsible handoff.")
    assert "Completed before the limit: Get Ticket." in result.parts[0].content
    assert "Not completed: Update Ticket." in result.parts[0].content
    assert "No remaining tool actions were run." in result.parts[0].content


@pytest.mark.asyncio
async def test_wind_down_discards_stale_tool_intent_on_final_allowed_request() -> None:
    """The response that reaches the request budget is the final handoff."""
    capability = BudgetWindDown(AgentRunBudget(max_requests=2, max_total_tokens=None))
    ctx = MagicMock(usage=RunUsage(requests=1))
    response = ModelResponse(
        parts=[
            ToolCallPart(
                tool_name="update_ticket",
                args={"ticket_id": 42},
                tool_call_id="stale-call",
            )
        ],
        finish_reason="tool_call",
    )

    result = await capability.after_model_request(
        ctx,
        request_context=MagicMock(messages=[]),
        response=response,
    )

    assert result.finish_reason == "stop"
    assert len(result.parts) == 1
    assert isinstance(result.parts[0], TextPart)
    assert "Not completed: Update Ticket." in result.parts[0].content


@pytest.mark.asyncio
async def test_wind_down_uses_fallback_when_provider_returns_only_a_tool_call() -> None:
    capability = BudgetWindDown(
        AgentRunBudget(max_requests=10, max_total_tokens=20_000)
    )
    ctx = MagicMock(usage=RunUsage(input_tokens=8_000))
    response = ModelResponse(
        parts=[
            ToolCallPart(
                tool_name="update_ticket",
                args={"ticket_id": 42},
                tool_call_id="stale-call",
            )
        ],
        finish_reason="tool_call",
    )

    result = await capability.after_model_request(
        ctx,
        request_context=MagicMock(messages=[]),
        response=response,
    )

    assert len(result.parts) == 1
    assert isinstance(result.parts[0], TextPart)
    assert "configured run budget" in result.parts[0].content
    assert "Not completed: Update Ticket." in result.parts[0].content
    assert result.finish_reason == "stop"


@pytest.mark.parametrize("outcome", ["failed", "denied", "interrupted", "retried"])
def test_handoff_separates_unsuccessful_returns_from_completed_tools(
    outcome: Literal["failed", "denied", "interrupted", "retried"],
) -> None:
    """Framework feedback can exist even when the requested tool never ran."""
    message = ModelRequest(parts=[
        ToolReturnPart(
            tool_name="read_record", tool_call_id="read", content={"id": 1},
        ),
        ToolReturnPart(
            tool_name="submit_change", tool_call_id="write",
            content="Private error detail", outcome=outcome,
        ),
    ])
    text = BudgetWindDown._handoff_text(
        request_context=MagicMock(messages=[message]),
        pending_calls=[ToolCallPart(tool_name="run_code", args={})],
    )

    assert "Completed before the limit: Read Record." in text
    assert "Unsuccessful attempts: Submit Change." in text
    assert "Not completed: Run Code." in text
    assert "Private error detail" not in text


@pytest.mark.asyncio
async def test_handoff_after_unregistered_call_and_successful_correction() -> None:
    calls: list[str] = []

    def read_record() -> str:
        """Read a record."""
        calls.append("read")
        return "record"

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        turns = sum(isinstance(m, ModelResponse) for m in messages)
        name = ("unknown_tool", "read_record", "submit_change")[turns]
        return ModelResponse(parts=[ToolCallPart(name, {})])

    budget = AgentRunBudget(max_requests=3)
    agent = Agent(
        FunctionModel(respond),
        tools=[read_record],
        capabilities=[BudgetWindDown(budget)],
    )
    result = await agent.run("Read a record.", usage_limits=budget.usage_limits())

    assert calls == ["read"]
    assert "Completed before the limit: Read Record." in result.output
    assert "Unsuccessful attempts: Unknown Tool." in result.output
    assert "Not completed: Submit Change." in result.output
