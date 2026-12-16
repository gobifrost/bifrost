"""Dispatch due private turns through the existing Chat worker."""

import logging
from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.run_lineage import person_lineage
from src.core.database import get_db_context
from src.jobs.schedulers.cron_scheduler import MAX_CATCH_UP
from src.models.enums import MessageRole
from src.models.orm import AgentRun, ChatRoutine, Conversation, Message
from src.scheduler.registry import ScheduledTaskOutcome
from src.services.authorization.callers import CallerUnavailable, load_human_caller
from src.services.chat_routines import next_occurrence, pause, scheduling_allowed
from src.services.conversation_messages import add_conversation_message
from src.services.execution.agent_run_service import (
    StagedAgentRun,
    hand_off_staged_agent_run,
    stage_agent_run_request,
)

logger = logging.getLogger(__name__)


async def stage_due_turn(
    db: AsyncSession, routine_id: UUID, now: datetime
) -> StagedAgentRun | None:
    """Claim, advance, append and stage together. A competing scan sees a future due time."""
    row = await db.scalar(
        select(ChatRoutine)
        .where(ChatRoutine.id == routine_id, ChatRoutine.next_run_at <= now)
        .with_for_update(skip_locked=True)
    )
    if row is None or row.next_run_at is None:
        return None
    try:
        caller = await load_human_caller(db, row.owner_id)
    except CallerUnavailable:
        pause(row)
        return None
    if not await scheduling_allowed(
        db, caller, row.organization_id, agent_id=row.agent_id
    ):
        pause(row)
        return None
    chat = await db.get(Conversation, row.conversation_id, with_for_update=True)
    if (
        chat is None
        or not chat.is_active
        or chat.user_id != row.owner_id
        or chat.channel != "chat"
        or chat.agent_id != row.agent_id
    ):
        pause(row)
        return None
    due = row.next_run_at
    once = row.cadence == "once"
    if not once:
        row.next_run_at = next_occurrence(row, now)
    if due < now - MAX_CATCH_UP:
        if once:
            row.next_run_at = None
            row.ended_at = now
            row.last_run_id = None
        return None
    busy = await db.scalar(
        select(AgentRun.id)
        .where(
            AgentRun.conversation_id == chat.id,
            AgentRun.status.in_(("queued", "running", "cancelling")),
        )
        .limit(1)
    )
    if busy is not None:
        return None
    if once:
        row.next_run_at = None
        row.ended_at = now
    run_id = uuid4()
    message_id = uuid4()
    await add_conversation_message(
        db,
        Message(
            id=message_id,
            conversation_id=chat.id,
            role=MessageRole.USER,
            content=row.instructions,
            local_id=str(message_id),
            thread_input={"scheduled_at": due.isoformat()},
        ),
    )
    principal = caller.principal
    staged = await stage_agent_run_request(
        db,
        str(row.agent_id) if row.agent_id else None,
        "chat",
        input_data={
            "client_run_id": str(run_id),
            "conversation_id": str(chat.id),
            "user_message_id": str(message_id),
            "content": row.instructions,
            "routine_id": str(row.id),
            "routine_revision": row.revision,
            "scheduled_at": due.isoformat(),
        },
        trigger_source="chat.routine",
        run_id=str(run_id),
        conversation_id=str(chat.id),
        org_id=str(row.organization_id),
        caller_user_id=str(row.owner_id),
        caller_email=principal.email,
        caller_name=principal.name,
        lineage=person_lineage(row.owner_id),
    )
    row.last_run_id = run_id
    return staged


async def dispatch_routines() -> ScheduledTaskOutcome:
    now = datetime.now(timezone.utc)
    async with get_db_context() as db:
        ids = (
            await db.scalars(
                select(ChatRoutine.id)
                .where(ChatRoutine.next_run_at <= now)
                .order_by(ChatRoutine.next_run_at)
                .limit(100)
            )
        ).all()
    queued = failures = 0
    for routine_id in ids:
        try:
            async with get_db_context() as db:
                staged = await stage_due_turn(db, routine_id, now)
            if staged:
                queued += 1
                await hand_off_staged_agent_run(staged)
        except Exception:
            logger.exception("Unable to dispatch personal routine %s", routine_id)
            failures += 1
    return ScheduledTaskOutcome(
        f"Queued {queued} personal routines, {failures} failed", failed=failures > 0
    )
