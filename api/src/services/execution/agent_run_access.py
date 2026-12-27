"""Shared visibility policy for agent-run records."""

from sqlalchemy import and_, false, or_, select, true
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from src.models.enums import ADDRESSED_CHANNEL, ADDRESSED_TRIGGER
from src.models.orm.agents import Conversation
from src.models.orm.agent_runs import AgentRun
from src.models.orm.specialist_threads import SpecialistThread
from src.services.agent_write_policy import caller_user_id
from src.services.authorization.enforce import Caller, permitted_organizations, user_reach
from src.services.memory_access import PRIVATE_CHAT_MEMORY, is_direct_memory_user


def agent_run_visibility_conditions(
    caller: Caller,
) -> tuple[ColumnElement[bool], ...]:
    """Return SQL conditions limiting runs to those visible to ``caller``.

    A caller always sees their own run history.  Other callers' history
    requires ``agentruns.read.all`` at the run's actual organization.  The
    original run user drives both decisions for a typed runtime credential;
    the worker/actor identity never broadens history.
    """
    original_user_id = caller_user_id(caller)
    if original_user_id is None:
        return (AgentRun.id.is_(None),)
    caller_id = str(original_user_id)
    ParentRun = aliased(AgentRun)
    parent_is_caller = (
        select(1)
        .where(ParentRun.id == AgentRun.parent_run_id)
        .where(ParentRun.caller_user_id == caller_id)
        .exists()
    )
    # A historical run can outlive its conversation. Preserve its original
    # audit boundary even when the child control record has been removed.
    is_specialist_child = or_(
        AgentRun.trigger_type.in_(("specialist_lab", "specialist_thread")),
        select(1)
        .where(SpecialistThread.conversation_id == AgentRun.conversation_id)
        .exists(),
    )

    own = or_(
        AgentRun.caller_user_id == caller_id,
        and_(AgentRun.parent_run_id.is_not(None), parent_is_caller),
    )
    is_addressed = or_(
        AgentRun.trigger_type == ADDRESSED_TRIGGER,
        select(1).where(
            Conversation.id == AgentRun.conversation_id,
            Conversation.channel == ADDRESSED_CHANNEL,
        ).exists(),
    )
    is_memory_chat = and_(
        or_(AgentRun.trigger_type == "chat", and_(
            AgentRun.trigger_type == ADDRESSED_TRIGGER,
            AgentRun.trigger_source == "thread.chat",
        )),
        AgentRun.input.contains({PRIVATE_CHAT_MEMORY: True}).is_(True),
    )
    memory_chat_access = AgentRun.acting_user_id == original_user_id if is_direct_memory_user(caller.principal) else false()
    original_reach = user_reach(caller).where(AgentRun.org_id)
    other_reach = permitted_organizations(caller, "agentruns.read.all").where(
        AgentRun.org_id
    )
    # ``None`` means unrestricted, not absent.  The named-power branch is
    # still intersected with original reach below, so Full/runtime power and
    # a platform admin never make a row outside original reach visible.
    other = true() if other_reach is None else other_reach
    within_original_reach = true() if original_reach is None else original_reach
    # A specialist conversation has its own participant ACL.  Generic Agent
    # Run history must not expose a technician's private child activity or
    # turn a parent-history privilege into a transcript grant.  The original
    # parent caller retains only the direct child-run navigation needed for
    # the parent delegation record; every other child reader stays on Chat.
    return (
        and_(
            within_original_reach,
            or_(
                and_(is_memory_chat, memory_chat_access),
                and_(~is_memory_chat, ~is_specialist_child, or_(own, and_(~is_addressed, other))),
                and_(~is_memory_chat, is_specialist_child, parent_is_caller),
            ),
        ),
    )
