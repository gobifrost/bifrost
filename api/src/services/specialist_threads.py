"""Durable control-plane operations for private specialist child threads.

The thread is deliberately separate from the parent Chat conversation.  Its
participants may discuss the delegated work, but that grant never exposes the
parent's transcript or changes the identity used when a continuation runs.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.run_lineage import run_user_lineage
from src.models.enums import MessageRole
from src.models.orm import Agent, AgentRun, Message, Organization
from src.services.authorization.agent_runtime import (
    authorize_agent_execution,
    authorize_chat_execution,
)
from src.services.authorization.callers import CallerUnavailable, load_human_caller
from src.services.authorization.enforce import Caller, user_reach
from src.services.conversation_messages import add_conversation_message
from src.services.execution.agent_run_service import (
    StagedAgentRun,
    stage_agent_run_request,
)

if TYPE_CHECKING:
    from pydantic_ai.conversation import Conversation as NativeConversation
    from pydantic_ai.tools import DeferredToolResults


SPECIALIST_THREAD_TRIGGER = "specialist_thread"


class SpecialistThreadUnavailable(ValueError):
    """Raised when a private child thread is absent or no longer accessible."""


class SpecialistThreadConflict(ValueError):
    """Raised when a child cannot accept another turn in its current state."""


@dataclass(frozen=True)
class SpecialistThreadAccess:
    """The two human participants and immutable delegating-run lineage.

    ``resume_user_id`` is the currently assigned respondent.  It controls who
    may contribute, not which identity executes the continuation: callers
    must reload the stored authority from the control row before staging work.
    """

    author_user_id: UUID
    resume_user_id: UUID | None
    parent_run_id: UUID | None

    @classmethod
    def from_thread(cls, thread: object) -> "SpecialistThreadAccess":
        author_user_id = getattr(thread, "author_user_id", None)
        if not isinstance(author_user_id, UUID):
            raise SpecialistThreadUnavailable("Specialist thread is unavailable")
        resume_user_id = getattr(thread, "resume_user_id", None)
        if resume_user_id is not None and not isinstance(resume_user_id, UUID):
            raise SpecialistThreadUnavailable("Specialist thread is unavailable")
        parent_run_id = getattr(thread, "parent_run_id", None)
        if parent_run_id is not None and not isinstance(parent_run_id, UUID):
            raise SpecialistThreadUnavailable("Specialist thread is unavailable")
        return cls(
            author_user_id=author_user_id,
            resume_user_id=resume_user_id,
            parent_run_id=parent_run_id,
        )

    def can_read(self, user_id: UUID | None) -> bool:
        return user_id is not None and user_id in {
            self.author_user_id,
            self.resume_user_id,
        }

    def can_submit(self, user_id: UUID | None) -> bool:
        return self.can_read(user_id)


@dataclass(frozen=True)
class SpecialistTurn:
    """The durable child state consumed by a specialist executor.

    The control plane restores the native checkpoint only after current
    authority and respondent checks. Chat routing remains independent of the
    model runtime while the executor receives its typed continuation state.
    """

    thread_id: UUID
    profile_id: UUID
    prompt: str | None
    conversation: NativeConversation | None
    deferred_results: DeferredToolResults | None
    delivered_message_ids: tuple[UUID, ...]
    authority: dict[str, Any]


@dataclass(frozen=True)
class SpecialistThreadSubmission:
    """Persisted Chat input and optional committed dispatch for a child."""

    message: Message
    run: AgentRun
    staged: StagedAgentRun | None
    duplicate: bool


def _as_uuid(value: object, field: str) -> UUID:
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            pass
    raise SpecialistThreadUnavailable("Specialist thread is unavailable")


async def _load_thread(
    db: AsyncSession,
    conversation_id: UUID,
    *,
    lock: bool = False,
):
    from src.models.orm.specialist_threads import SpecialistThread

    statement = select(SpecialistThread).where(
        SpecialistThread.conversation_id == conversation_id
    )
    if lock:
        statement = statement.with_for_update()
    return await db.scalar(statement)


async def is_specialist_thread(db: AsyncSession, conversation_id: UUID | None) -> bool:
    """Whether a conversation is a relationally recognized child thread."""
    if conversation_id is None:
        return False
    return await _load_thread(db, conversation_id) is not None


async def authorize_specialist_thread(
    db: AsyncSession,
    caller: Caller,
    conversation_id: UUID,
    *,
    submit: bool = False,
):
    """Reload participant, Chat, tenant, and specialist-agent access.

    A privacy refusal deliberately shares the ordinary Chat not-found boundary.
    The parent conversation is never consulted for its transcript or viewers.
    """
    thread = await _load_thread(db, conversation_id)
    if thread is None or caller.ctx is None:
        raise SpecialistThreadUnavailable("Specialist thread is unavailable")
    access = SpecialistThreadAccess.from_thread(thread)
    allowed = access.can_submit(caller.ctx.user_id) if submit else access.can_read(caller.ctx.user_id)
    if not allowed:
        raise SpecialistThreadUnavailable("Specialist thread is unavailable")
    authority = thread.authority or {}
    try:
        agent_id = _as_uuid(authority.get("agent_id"), "agent_id")
        selected_org_id = _as_uuid(authority.get("audience_org_id"), "audience_org_id")
        refreshed, _agent = await authorize_agent_execution(
            db,
            caller,
            agent_id,
            selected_organization_id=selected_org_id,
        )
        if not user_reach(refreshed).covers(selected_org_id) or not await db.scalar(
            select(Organization.id).where(Organization.id == selected_org_id, Organization.is_active)
        ):
            raise SpecialistThreadUnavailable("Specialist thread is unavailable")
        refreshed = await authorize_chat_execution(db, refreshed)
    except CallerUnavailable as exc:
        raise SpecialistThreadUnavailable("Specialist thread is unavailable") from exc
    return thread, refreshed


async def _authorize_stored_authority(
    db: AsyncSession,
    authority: dict[str, Any],
) -> tuple[Caller, Agent]:
    """Reload original execution authority independently of thread respondents."""
    try:
        actor_id = _as_uuid(authority.get("acting_user_id"), "acting_user_id")
        caller = await load_human_caller(db, actor_id)
        agent_id = _as_uuid(authority.get("agent_id"), "agent_id")
        raw_org_id = authority.get("org_id")
        selected_org_id = _as_uuid(raw_org_id, "org_id") if raw_org_id else None
        caller, agent = await authorize_agent_execution(
            db, caller, agent_id, selected_organization_id=selected_org_id
        )
        caller = await authorize_chat_execution(db, caller)
    except CallerUnavailable as exc:
        raise SpecialistThreadUnavailable("Specialist thread is unavailable") from exc
    return caller, agent


async def prepare_turn(db: AsyncSession, run_id: UUID) -> SpecialistTurn | None:
    """Load a recognized specialist child under its stored execution authority.

    Trigger strings alone are deliberately insufficient: migrated legacy runs
    are admitted only when their conversation has a relational thread row.
    Consumer integration must call this after it has claimed the AgentRun.
    """
    from pydantic_ai.conversation import ConversationTypeAdapter
    from pydantic_ai_harness.ask_user import AskUserAnswer, AskUserRequest, AskUserResponse, ask_user_result

    run = await db.get(AgentRun, run_id)
    if run is None or run.conversation_id is None:
        return None
    thread = await _load_thread(db, run.conversation_id, lock=True)
    if thread is None:
        return None
    authority = thread.authority or {}
    _caller, agent = await _authorize_stored_authority(db, authority)
    if agent.llm_profile_id is None:
        raise SpecialistThreadUnavailable("Specialist thread is unavailable")

    try:
        native = (
            ConversationTypeAdapter.validate_python(thread.checkpoint)
            if thread.checkpoint is not None
            else None
        )
    except ValueError as exc:
        raise SpecialistThreadUnavailable("Specialist thread is unavailable") from exc
    deferred_results = None
    prompts: list[str] = []
    delivered: list[UUID] = []
    rejected_input = False
    inputs = await db.scalars(
        select(Message)
        .where(Message.conversation_id == thread.conversation_id)
        .where(Message.thread_input.is_not(None))
        .order_by(Message.sequence)
    )
    for message in inputs:
        receipt = message.thread_input or {}
        if receipt.get("delivery_status") != "accepted" or receipt.get("run_id") != str(run.id):
            continue
        try:
            author_id = _as_uuid(receipt.get("author_user_id"), "author_user_id")
            author = await load_human_caller(db, author_id)
            await authorize_specialist_thread(
                db, author, thread.conversation_id, submit=True
            )
        except (CallerUnavailable, SpecialistThreadUnavailable):
            message.thread_input = {**receipt, "delivery_status": "rejected"}
            rejected_input = True
            continue
        call_id = receipt.get("pending_tool_call_id")
        if call_id:
            if native is None or call_id != thread.pending_tool_call_id:
                message.thread_input = {**receipt, "delivery_status": "rejected"}
                rejected_input = True
                continue
            call = next(
                (item for item in (native.deferred_tool_requests.calls if native.deferred_tool_requests else ())
                 if item.tool_call_id == call_id),
                None,
            )
            if call is None:
                message.thread_input = {**receipt, "delivery_status": "rejected"}
                rejected_input = True
                continue
            try:
                request = AskUserRequest.from_tool_call(call)
                answer = AskUserAnswer(
                    header=request.questions[0].header,
                    custom_answer=message.content or "",
                )
                deferred_results = native.deferred_tool_requests.build_results(  # type: ignore[union-attr]
                    calls={call_id: ask_user_result(request, AskUserResponse(answers=(answer,)))}
                )
            except (IndexError, ValueError):
                message.thread_input = {**receipt, "delivery_status": "rejected"}
                rejected_input = True
                continue
        elif message.content:
            prompts.append(message.content)
        delivered.append(message.id)
    if rejected_input:
        if thread.pending_question is not None:
            thread.pending_question = {
                **thread.pending_question,
                "status": "open",
            }
            thread.pending_question.pop("reply_run_id", None)
        thread.status = "awaiting_input" if thread.pending_tool_call_id else "pending"
        raise SpecialistThreadUnavailable("Specialist thread input is no longer authorized")
    handoff = json.dumps(thread.handoff, sort_keys=True) if native is None and thread.handoff else None
    prompt = "\n".join(part for part in (handoff, *prompts) if part)
    return SpecialistTurn(
        thread_id=thread.conversation_id,
        profile_id=agent.llm_profile_id,
        prompt=prompt or None,
        conversation=native,
        deferred_results=deferred_results,
        delivered_message_ids=tuple(delivered),
        authority=authority,
    )


async def finish(
    db: AsyncSession,
    run: AgentRun,
    turn: SpecialistTurn | None,
    native: NativeConversation | None,
) -> None:
    """Persist a post-turn native checkpoint without opening parent history.

    The runtime supplies the native checkpoint; this service atomically writes
    its deferred AskUser invocation/return receipt. A failed authorization
    cannot advance a pending checkpoint or consume a question.
    """
    if run.conversation_id is None:
        return
    if turn is None:
        await _recover_unfinished_turn(db, run)
        return
    if run.conversation_id != turn.thread_id:
        return
    thread = await _load_thread(db, turn.thread_id, lock=True)
    if thread is None:
        return
    authority = thread.authority or {}
    if native is None:
        await _recover_unfinished_turn(db, run)
        return
    # A turn can outlive its grant. Recheck in the transaction that publishes
    # the finding to the child and the receipt to the parent.
    inputs = []
    try:
        if authority != turn.authority or thread.status in {"closed", "cancelled"}:
            raise SpecialistThreadUnavailable("Specialist thread is unavailable")
        await _authorize_stored_authority(db, authority)
        for message_id in turn.delivered_message_ids:
            message = await db.get(Message, message_id)
            if message is None or message.conversation_id != turn.thread_id:
                raise SpecialistThreadUnavailable("Specialist thread input is unavailable")
            author_id = _as_uuid((message.thread_input or {}).get("author_user_id"), "author_user_id")
            author = await load_human_caller(db, author_id)
            await authorize_specialist_thread(db, author, turn.thread_id, submit=True)
            inputs.append(message)
    except (CallerUnavailable, SpecialistThreadUnavailable):
        run.status = "failed"
        run.output = None
        run.error = "Specialist thread access changed before the result was published"
        await _recover_unfinished_turn(db, run)
        return

    from pydantic_ai.conversation import ConversationTypeAdapter
    from pydantic_ai.messages import ModelRequest, ToolReturnPart
    from pydantic_ai_harness.ask_user import AskUserRequest

    from src.services.conversation_tool_invocations import record_call, record_return

    thread.checkpoint = ConversationTypeAdapter.dump_python(native, mode="json")
    for message in inputs:
        message.thread_input = {
            **(message.thread_input or {}),
            "delivery_status": "delivered_to_runtime",
        }
    if turn.deferred_results is not None and thread.pending_question is not None:
        origin_run_id = _as_uuid(thread.pending_question.get("run_id"), "run_id")
        previous_message_count = len(turn.conversation.messages) if turn.conversation else 0
        for message in native.messages[previous_message_count:]:
            if not isinstance(message, ModelRequest):
                continue
            for part in message.parts:
                if (
                    isinstance(part, ToolReturnPart)
                    and part.tool_call_id == thread.pending_tool_call_id
                ):
                    await record_return(db, origin_run_id, part)
                    break
    requests = native.deferred_tool_requests
    if requests is None:
        thread.pending_tool_call_id = None
        thread.pending_question = None
        await _record_terminal_finding(db, thread, run)
        thread.status = "completed"
        return
    for call in requests.calls:
        try:
            request = AskUserRequest.from_tool_call(call)
        except ValueError:
            continue
        question = request.questions[0].question
        await record_call(
            db,
            thread.conversation_id,
            run.id,
            call,
            viewer_input={"question": question},
        )
        question_message = await add_conversation_message(
            db,
            Message(
                id=uuid4(),
                conversation_id=thread.conversation_id,
                role=MessageRole.ASSISTANT,
                content=question,
            ),
        )
        await db.flush([question_message])
        thread.pending_tool_call_id = call.tool_call_id
        thread.pending_question = {
            "tool_call_id": call.tool_call_id,
            "run_id": str(run.id),
            "status": "open",
        }
        thread.pending_question_message_id = question_message.id
        thread.status = "awaiting_input"
        return
    await _record_terminal_finding(db, thread, run)
    thread.status = "completed"


async def _recover_unfinished_turn(db: AsyncSession, run: AgentRun) -> None:
    """Fail a known child safely when no turn can be prepared.

    This covers revoked grants, a deleted stored actor, and cancellation before
    an accepted answer reached the specialist.  It never advances a native
    checkpoint or executes a deferred tool; a pending question remains
    answerable after a failed continuation.
    """
    assert run.conversation_id is not None
    thread = await _load_thread(db, run.conversation_id, lock=True)
    if thread is None:
        return
    status = "cancelled" if run.status == "cancelled" else "rejected"
    messages = await db.scalars(
        select(Message)
        .where(Message.conversation_id == thread.conversation_id)
        .where(Message.thread_input.is_not(None))
    )
    for message in messages:
        receipt = message.thread_input or {}
        if receipt.get("run_id") == str(run.id) and receipt.get("delivery_status") == "accepted":
            message.thread_input = {**receipt, "delivery_status": status}
    if thread.status in {"closed", "cancelled"}:
        return
    if thread.pending_question is not None and thread.pending_question.get("reply_run_id") == str(run.id):
        thread.pending_question = {
            **thread.pending_question,
            "status": "open",
        }
        thread.pending_question.pop("reply_run_id", None)
        thread.status = "awaiting_input"
        return
    thread.status = "cancelled" if run.status == "cancelled" else "failed"


async def _record_terminal_finding(db: AsyncSession, thread: Any, run: AgentRun) -> None:
    """Anchor a terminal specialist result once in child and parent history."""
    output = (run.output or {}).get("text")
    receipt = (run.run_metadata or {}).get("specialist_finding_message_id")
    if not isinstance(output, str) or not output.strip() or isinstance(receipt, str):
        return
    finding = await add_conversation_message(
        db,
        Message(
            id=uuid4(),
            conversation_id=thread.conversation_id,
            role=MessageRole.ASSISTANT,
            content=output,
        ),
    )
    await db.flush([finding])
    thread.finding_message_id = finding.id
    run.run_metadata = {
        **(run.run_metadata or {}),
        "specialist_finding_message_id": str(finding.id),
    }
    if thread.parent_conversation_id is None:
        return
    receipt = await add_conversation_message(
        db,
        Message(
            id=uuid4(),
            conversation_id=thread.parent_conversation_id,
            role=MessageRole.ASSISTANT,
            content=(
                "Specialist finding: "
                + output
                + f"\n\n[Open specialist thread](/chat/{thread.conversation_id}#chat-message-{finding.id})"
            ),
        ),
    )
    await db.flush([receipt])
    thread.receipt_message_id = receipt.id
    run.run_metadata = {
        **(run.run_metadata or {}),
        "specialist_finding_message_id": str(finding.id),
        "specialist_parent_receipt_message_id": str(receipt.id),
    }


async def submit_specialist_message(
    db: AsyncSession,
    caller: Caller,
    *,
    conversation_id: UUID,
    content: str,
    message_id: UUID | None,
    run_id: UUID | None,
    reply_to_tool_call_id: str | None,
) -> SpecialistThreadSubmission:
    """Atomically accept a private reply and stage it under stored authority."""
    thread = await _load_thread(db, conversation_id, lock=True)
    if thread is None:
        raise SpecialistThreadUnavailable("Specialist thread is unavailable")
    thread, refreshed = await authorize_specialist_thread(
        db, caller, conversation_id, submit=True
    )
    if not content.strip():
        raise SpecialistThreadConflict("A specialist reply requires text")
    existing_run = await db.get(AgentRun, run_id) if run_id is not None else None
    if existing_run is not None:
        stored_id = (existing_run.input or {}).get("user_message_id")
        if (
            existing_run.conversation_id != conversation_id
            or not stored_id
            or (message_id is not None and str(message_id) != stored_id)
        ):
            raise SpecialistThreadConflict("Run id is already in use")
        message_id = UUID(stored_id)
    message_id = message_id or uuid4()
    message = await db.get(Message, message_id)
    if message is not None:
        receipt = message.thread_input or {}
        if (
            message.conversation_id != conversation_id or message.content != content
            or receipt.get("author_user_id") != str(refreshed.ctx.user_id)
            or (run_id is not None and receipt.get("run_id") != str(run_id))
            or (reply_to_tool_call_id is not None and receipt.get("pending_tool_call_id") != reply_to_tool_call_id)
        ):
            raise SpecialistThreadConflict("Message id is already in use")
        stored_run_id = receipt.get("run_id")
        if stored_run_id and existing_run is None:
            existing_run = await db.get(AgentRun, UUID(stored_run_id))
        if existing_run is None:
            raise SpecialistThreadConflict("The original execution is unavailable")
        return SpecialistThreadSubmission(message, existing_run, None, True)
    if existing_run is not None:
        raise SpecialistThreadConflict("Run id is already in use")
    if thread.status in {"closed", "cancelled", "queued", "running", "cancelling"}:
        raise SpecialistThreadConflict("The specialist cannot accept a turn in its current state")
    expected_call_id = thread.pending_tool_call_id
    if reply_to_tool_call_id is not None and reply_to_tool_call_id != expected_call_id:
        raise SpecialistThreadConflict("That question is no longer open")

    authority = thread.authority or {}
    agent_id = _as_uuid(authority.get("agent_id"), "agent_id")
    actor_id = _as_uuid(authority.get("acting_user_id"), "acting_user_id")
    run_user_id = authority.get("run_user_id")
    lineage = run_user_lineage(_as_uuid(run_user_id, "run_user_id")) if run_user_id else None
    staged = await stage_agent_run_request(
        db,
        str(agent_id),
        SPECIALIST_THREAD_TRIGGER,
        {
            "content": content,
            "user_message_id": str(message_id),
            "reply_to_tool_call_id": expected_call_id,
            "specialist_thread": True,
        },
        trigger_source=authority.get("trigger_source"),
        org_id=authority.get("org_id"),
        caller_user_id=authority.get("caller_user_id") or str(actor_id),
        caller_email=authority.get("caller_email"),
        caller_name=authority.get("caller_name"),
        conversation_id=str(conversation_id),
        run_id=str(run_id or uuid4()),
        lineage=lineage,
        run_as_user_id=(
            _as_uuid(authority["run_as_user_id"], "run_as_user_id")
            if authority.get("run_as_user_id")
            else None
        ),
        permission_workflow_id=(
            _as_uuid(authority["permission_workflow_id"], "permission_workflow_id")
            if authority.get("permission_workflow_id")
            else None
        ),
        parent_run_id=thread.parent_run_id,
    )
    message = await add_conversation_message(
        db,
        Message(
            id=message_id,
            conversation_id=conversation_id,
            role=MessageRole.USER,
            content=content,
            local_id=str(message_id),
            thread_input={
                "author_user_id": str(refreshed.ctx.user_id),
                "accepted_at": datetime.now(timezone.utc).isoformat(),
                "run_id": staged.run_id,
                "pending_tool_call_id": expected_call_id,
                "delivery_status": "accepted",
            },
        ),
    )
    thread.status = "queued"
    if thread.pending_question is not None:
        thread.pending_question = {
            **thread.pending_question,
            "status": "answered",
            "reply_run_id": staged.run_id,
        }
    await db.flush()
    run = await db.get(AgentRun, UUID(staged.run_id))
    if run is None:
        raise SpecialistThreadUnavailable("Specialist thread is unavailable")
    return SpecialistThreadSubmission(message, run, staged, False)
