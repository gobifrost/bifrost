"""Resolve an authorized external address without rewriting legacy receipt keys."""

from uuid import UUID

from sqlalchemy import literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.sdk_agent_runs import SdkAgentRunError
from bifrost.models import ThreadTrigger
from src.models.enums import ADDRESSED_TRIGGER
from src.models.orm import AgentRun, Conversation
from src.models.orm.agent_intake import AgentConversationAddress, AgentIntakeReceipt
from src.services.authorization.enforce import Caller
from src.services.authorization.impersonation import recheck_run_as


def thread_address(stored: dict) -> dict:
    # Pre-cutover rows keep the original JSON so their receipt hashes can be verified.
    return {key: value for key, value in stored.items() if key != "connection_id"}


async def _matching_addresses(
    db: AsyncSession, owner_id: UUID, organization_id: UUID | None, address_data: dict,
) -> list[AgentConversationAddress]:
    rows = (await db.scalars(
        select(AgentConversationAddress)
        .join(Conversation, Conversation.id == AgentConversationAddress.conversation_id)
        .where(
            AgentConversationAddress.owner_id == owner_id,
            AgentConversationAddress.organization_id == organization_id,
            AgentConversationAddress.address.op("-")(literal_column("'connection_id'::text")) == address_data,
        )
        .order_by(Conversation.created_at, Conversation.id)
    )).all()
    if len({row.address.get("connection_id") for row in rows}) > 1:
        raise SdkAgentRunError(409, "Multiple historical addresses match this external conversation")
    return list(rows)


async def workflow_thread_trigger(
    db: AsyncSession, caller: Caller, organization_id: UUID | None,
) -> ThreadTrigger | None:
    """Find the exact inbound action for this tool's authenticated run or delegating parent."""
    runtime = caller.principal.runtime_authority
    if runtime is None or runtime.kind != "agent_run" or runtime.organization_id != organization_id:
        return None
    actor = caller.principal.user_id
    # Follow only live delegation edges under the same actor and tenant.
    runs = select(
        AgentRun.id, AgentRun.parent_run_id, AgentRun.trigger_type,
        AgentRun.trigger_source, AgentRun.conversation_id,
    ).where(
        AgentRun.status == "running", AgentRun.acting_user_id == actor,
        AgentRun.org_id == organization_id,
    )
    lineage = runs.where(AgentRun.id == runtime.credential_id).cte("tool_lineage", recursive=True)
    lineage = lineage.union(
        runs.join(lineage, AgentRun.id == lineage.c.parent_run_id)
        .where(lineage.c.trigger_type == "delegation")
    )
    result = (await db.execute(
        select(AgentConversationAddress.address, AgentIntakeReceipt.external_message_id, AgentIntakeReceipt.author_grant)
        .select_from(lineage)
        .join(AgentIntakeReceipt, AgentIntakeReceipt.run_id == lineage.c.id)
        .join(AgentConversationAddress, AgentConversationAddress.key == AgentIntakeReceipt.address_key)
        .where(
            lineage.c.trigger_type == ADDRESSED_TRIGGER,
            lineage.c.trigger_source == "thread.chat",
            AgentIntakeReceipt.message_id.is_not(None),
            AgentIntakeReceipt.author_id == actor,
            AgentConversationAddress.conversation_id == lineage.c.conversation_id,
            AgentConversationAddress.organization_id == organization_id,
        )
    )).one_or_none()
    if result is None:
        return None
    address, external_message_id, grant = result
    if grant and await recheck_run_as(db, grant) is not None:
        raise SdkAgentRunError(403, "The original author grant is no longer valid")
    return ThreadTrigger.model_validate({
        "address": thread_address(address),
        "external_message_id": external_message_id,
        "organization_id": str(organization_id) if organization_id else None,
    })
