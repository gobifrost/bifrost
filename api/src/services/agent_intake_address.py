"""Resolve an authorized external address without rewriting legacy receipt keys."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.orm import Conversation
from src.models.orm.agent_intake import AgentConversationAddress


async def _matching_addresses(
    db: AsyncSession, owner_id: UUID, organization_id: UUID | None, address_data: dict,
) -> list[AgentConversationAddress]:
    rows = (await db.scalars(
        select(AgentConversationAddress)
        .join(Conversation, Conversation.id == AgentConversationAddress.conversation_id)
        .where(
            AgentConversationAddress.owner_id == owner_id,
            AgentConversationAddress.organization_id == organization_id,
            AgentConversationAddress.address == address_data,
        )
        .order_by(Conversation.created_at, Conversation.id)
    )).all()
    return list(rows)
