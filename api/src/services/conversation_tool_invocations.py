"""Canonical persistence for tool invocation history.

Chat messages and agent-run steps are projections of a tool invocation.  This
module owns the correlation keys and keeps viewer-safe and model-visible
receipts separate from the auditable execution evidence.
"""

from typing import Any
from uuid import UUID, uuid4

from pydantic_ai.messages import ToolCallPart, ToolReturnPart
from pydantic_core import to_jsonable_python
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.enums import MessageRole
from src.models.orm.agents import ConversationToolInvocation, Message
from src.services.conversation_messages import add_conversation_message


def invocation_evidence(value: Any) -> Any:
    """Convert execution evidence to a JSON-safe value without altering it."""
    return to_jsonable_python(value, fallback=str)


def new_invocation(
    run_id: UUID,
    call_id: str | None,
    occurrence: int,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    invocation_id: UUID | None = None,
    parent_id: UUID | None = None,
) -> ConversationToolInvocation:
    """Construct one canonical execution occurrence for a native tool call."""
    return ConversationToolInvocation(
        id=invocation_id or uuid4(),
        run_id=run_id,
        call_id=call_id,
        occurrence=occurrence,
        parent_id=parent_id,
        audit={"tool_name": tool_name, "arguments": invocation_evidence(arguments)},
    )


async def record_call(
    db: AsyncSession,
    conversation_id: UUID,
    run_id: UUID,
    call: ToolCallPart,
    *,
    viewer_input: dict[str, Any],
    display_id: str | None = None,
    execution_id: str | None = None,
    parent_id: UUID | None = None,
) -> Message:
    """Create the chat anchor and canonical invocation before tool dispatch."""
    message = await add_conversation_message(
        db,
        Message(
            id=uuid4(),
            conversation_id=conversation_id,
            role=MessageRole.TOOL_CALL,
            tool_call_id=display_id or call.tool_call_id,
            tool_name=call.tool_name,
            execution_id=execution_id,
        ),
    )
    # ``ConversationToolInvocation.message_id`` is a scalar foreign key, not
    # an ORM relationship. Persist the anchor before adding its invocation so
    # the unit of work cannot choose the inverse insert order.
    await db.flush()
    # ``add_conversation_message`` serializes call-anchor writes per
    # conversation, so reused native IDs receive a stable occurrence.
    occurrence = await db.scalar(
        select(func.coalesce(func.max(ConversationToolInvocation.occurrence) + 1, 0)).where(
            ConversationToolInvocation.run_id == run_id,
            ConversationToolInvocation.call_id == call.tool_call_id,
        )
    )
    invocation = new_invocation(
        run_id,
        call.tool_call_id,
        occurrence or 0,
        call.tool_name,
        call.args_as_dict(),
        invocation_id=message.id,
        parent_id=parent_id,
    )
    invocation.message_id = message.id
    invocation.viewer = {"input": invocation_evidence(viewer_input), "state": "running"}
    db.add(invocation)
    return message


async def finish_chat_call(
    db: AsyncSession,
    invocation_id: UUID,
    *,
    state: str,
    viewer_result: Any,
    evidence: dict[str, Any],
    duration_ms: int | None = None,
    model_content: str | None = None,
    subagent: dict[str, Any] | None = None,
) -> None:
    """Finalize a call exactly once and optionally add its model receipt."""
    invocation = (
        await db.scalars(
            select(ConversationToolInvocation)
            .where(ConversationToolInvocation.id == invocation_id)
            .with_for_update()
        )
    ).one()
    if "outcome" in invocation.audit:
        return
    message = await db.get_one(Message, invocation.message_id or invocation.id)
    if model_content is not None:
        model_message = await add_conversation_message(
            db,
            Message(
                id=uuid4(),
                conversation_id=message.conversation_id,
                role=MessageRole.TOOL,
                content=model_content,
                tool_call_id=message.tool_call_id,
                tool_name=message.tool_name,
                execution_id=message.execution_id,
                duration_ms=duration_ms,
            ),
        )
        # The invocation is already persistent. Flush the new projection
        # before assigning its FK so PostgreSQL never observes a dangling
        # model-message reference during the unit-of-work update phase.
        await db.flush()
        invocation.model_message_id = model_message.id
    invocation.audit = {**invocation.audit, **invocation_evidence(evidence)}
    if "effect" not in invocation.audit:
        viewer_input = (invocation.viewer or {}).get("input")
        invocation.viewer = {
            "input": viewer_input,
            "state": state,
            "result": invocation_evidence(viewer_result),
            "duration_ms": duration_ms,
            **({"subagent": subagent} if subagent else {}),
        }


async def record_chat_effect(
    db: AsyncSession,
    message: Message,
    *,
    state: str,
    viewer_result: dict[str, Any],
) -> None:
    """Attach an idempotent durable-effect receipt to a canonical invocation."""
    invocation = await db.get(ConversationToolInvocation, message.id, with_for_update=True)
    if invocation is None:
        raise ValueError("Tool-effect receipt requires a canonical invocation")
    if "effect" in invocation.audit:
        return
    job_id = viewer_result.get("job_id")
    status = viewer_result.get("status")
    if not isinstance(job_id, str) or not isinstance(status, str):
        raise ValueError("Tool-effect receipt requires string job_id and status")
    invocation.audit = {
        **invocation.audit,
        "effect": {"job_id": job_id, "status": status},
    }
    previous = invocation.viewer or {}
    invocation.viewer = {
        "input": previous.get("input"),
        "duration_ms": previous.get("duration_ms"),
        "state": state,
        "result": invocation_evidence(viewer_result),
    }


async def record_return(
    db: AsyncSession,
    origin_run_id: UUID,
    result: ToolReturnPart,
) -> None:
    """Settle a native tool return when its executor resumes a deferred call."""
    invocation_id = (
        await db.scalars(
            select(ConversationToolInvocation.id)
            .where(
                ConversationToolInvocation.run_id == origin_run_id,
                ConversationToolInvocation.call_id == result.tool_call_id,
                ConversationToolInvocation.audit["tool_name"].astext == result.tool_name,
            )
            .order_by(ConversationToolInvocation.occurrence.desc())
            .limit(1)
        )
    ).one_or_none()
    if invocation_id is None:
        raise ValueError("Tool return has no canonical invocation")
    await finish_chat_call(
        db,
        invocation_id,
        state="completed",
        viewer_result={"status": "answered"},
        evidence={"result": result.content, "outcome": result.outcome},
    )
