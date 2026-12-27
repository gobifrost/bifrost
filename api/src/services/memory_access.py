"""Durably resolve the private, interactive audience for Chat memory."""

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.system_account_guard import is_system_account
from src.core.principal import UserPrincipal
from src.models.enums import ADDRESSED_CHANNEL, ADDRESSED_TRIGGER
from src.models.orm import AgentRun, Conversation
from src.models.orm.agent_intake import AgentConversationAddress, AgentIntakeReceipt
from src.services.authorization.enforce import Caller

PRIVATE_CHAT_MEMORY = "owner_only_memory"


class MemoryAccessDenied(ValueError):
    """The caller has no attested private-memory audience."""


def is_direct_memory_user(principal: UserPrincipal) -> bool:
    """Whether this is an un-delegated human interaction, not a workload."""
    return not (
        principal.embed
        or principal.runtime_authority is not None
        or principal.workload_credential_id is not None
        or principal.impersonated_by_user_id is not None
        or principal.impersonation_session_id is not None
        or principal.engine_execution_id is not None
        or principal.service_id is not None
        or is_system_account(principal.user_id)
    )


async def private_chat_memory_run(db: AsyncSession, caller: Caller) -> AgentRun | None:
    """Return the live run only when its durable audience is one person.

    A user ID in a request is never sufficient.  The persisted marker is set
    by the admission path after it verifies the interactive person, and this
    lookup rechecks the run, participant binding, organization, and lineage
    before every memory tool exposure or invocation.
    """
    runtime = caller.principal.runtime_authority
    if (
        caller.ctx is None
        or runtime is None
        or runtime.kind != "agent_run"
        or runtime.impersonated_by_user_id is not None
        or runtime.run_user.identity_kind is not None
        or caller.ctx.user_id != runtime.acting_user_id
    ):
        return None

    owner_id = caller.ctx.user_id
    home_organization_id = caller.ctx.home_organization_id
    common = (
        AgentRun.id == runtime.credential_id,
        AgentRun.status == "running",
        AgentRun.run_user_id == owner_id,
        AgentRun.acting_user_id == owner_id,
        AgentRun.parent_run_id.is_(None),
        AgentRun.permission_workflow_id.is_(None),
        AgentRun.impersonated_by_user_id.is_(None),
        AgentRun.impersonation_session_id.is_(None),
        AgentRun.org_id.is_not_distinct_from(home_organization_id),
        AgentRun.input.contains({PRIVATE_CHAT_MEMORY: True}).is_(True),
    )
    native_chat = and_(
        AgentRun.trigger_type == "chat",
        AgentRun.caller_user_id == str(owner_id),
        AgentRun.run_as_user_id.is_(None),
        Conversation.user_id == owner_id,
        Conversation.channel == "chat",
        Conversation.is_active.is_(True),
    )
    addressed_chat = and_(
        AgentRun.trigger_type == ADDRESSED_TRIGGER,
        AgentRun.trigger_source == "thread.chat",
        # Continuations retain the privacy marker for transcript visibility,
        # but are never a fresh memory-tool audience.
        AgentRun.input["input_request_id"].astext.is_(None),
        Conversation.channel == ADDRESSED_CHANNEL,
        Conversation.is_active.is_(True),
        AgentConversationAddress.organization_id.is_not_distinct_from(
            home_organization_id
        ),
        AgentConversationAddress.conversation_id == Conversation.id,
        AgentConversationAddress.private_memory_user_id == owner_id,
        AgentIntakeReceipt.author_id == owner_id,
        AgentIntakeReceipt.respondent_id == owner_id,
        or_(
            and_(
                AgentConversationAddress.address["subject"].astext == "personal",
                AgentConversationAddress.owner_id == owner_id,
                AgentRun.caller_user_id == str(owner_id),
                AgentRun.run_as_user_id.is_(None),
            ),
            and_(
                AgentConversationAddress.address["subject"].astext == "teams.dm",
                or_(
                    AgentRun.run_as_user_id == owner_id,
                    and_(
                        AgentRun.run_as_user_id.is_(None),
                        AgentRun.caller_user_id == str(owner_id),
                    ),
                ),
            ),
        ),
    )
    return await db.scalar(
        select(AgentRun)
        .join(Conversation, Conversation.id == AgentRun.conversation_id)
        .outerjoin(
            AgentIntakeReceipt, AgentIntakeReceipt.run_id == AgentRun.id
        )
        .outerjoin(
            AgentConversationAddress,
            AgentConversationAddress.key == AgentIntakeReceipt.address_key,
        )
        .where(*common, or_(native_chat, addressed_chat))
    )
