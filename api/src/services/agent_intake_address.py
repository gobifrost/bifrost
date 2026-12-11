"""Resolve an authorized external address without rewriting legacy receipt keys."""

from uuid import UUID

from sqlalchemy import literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.sdk_agent_runs import SdkAgentRunError
from src.models.orm import Conversation
from src.models.orm.agent_intake import AgentConversationAddress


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
