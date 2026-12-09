"""Resolve an authorized external address without rewriting legacy receipt keys."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.sdk_agent_runs import SdkAgentRunError
from src.models.orm.agent_intake import AgentConversationAddress


async def _resolve_address(
    db: AsyncSession, owner_id: UUID, organization_id: UUID | None, address_data: dict,
) -> AgentConversationAddress | None:
    rows = (await db.scalars(
        select(AgentConversationAddress)
        .where(
            AgentConversationAddress.owner_id == owner_id,
            AgentConversationAddress.organization_id == organization_id,
            AgentConversationAddress.address == address_data,
        )
        .limit(2)
    )).all()
    if len(rows) > 1:
        raise SdkAgentRunError(409, "Multiple existing conversations match this external address")
    return rows[0] if rows else None
