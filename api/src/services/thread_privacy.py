"""Keep a private interactive address single-user after memory is enabled."""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.sdk_agent_runs import SdkAgentRunError
from src.models.orm.agent_intake import AgentConversationAddress, AgentIntakeReceipt
from src.models.orm.thread_grants import ThreadGrant
from src.models.orm.users import User
from src.services.memory import MemoryService


async def bind_private_audience(
    db: AsyncSession,
    address: AgentConversationAddress,
    author_id: UUID | None,
    respondent: UUID | None,
    *,
    eligible: bool,
    automation: bool,
) -> bool:
    """Serialize against sharing. A later opt-out never releases old correspondence."""
    if address.private_memory_user_id is None:
        # Enqueue holds the per-address advisory lock. Refresh after waiting
        # for a concurrent first turn that may have bound the address.
        await db.refresh(address, ["private_memory_user_id"])
    owner = address.private_memory_user_id
    if owner is not None:
        if not eligible or automation or author_id != owner or respondent != owner:
            raise SdkAgentRunError(409, "Private conversation requires its original participant")
        participant = await db.get(User, owner)
        if participant is None or participant.organization_id != address.organization_id:
            raise SdkAgentRunError(409, "Private conversation requires its original organization")
        return True
    if not eligible or automation or author_id is None or respondent != author_id:
        return False
    user = await db.get(User, author_id)
    if user is None or user.organization_id != address.organization_id:
        return False
    memory = MemoryService(db, user_id=author_id, organization_id=user.organization_id)
    if not (await memory.settings())["effective_enabled"]:
        return False

    await db.refresh(address, with_for_update=True)
    if address.assignee_user_id is not None:
        return False
    shared = await db.scalar(select(ThreadGrant.id).where(
        ThreadGrant.thread_id == address.conversation_id
    ).limit(1))
    if shared is not None:
        return False
    other = await db.scalar(select(AgentIntakeReceipt.id).where(
        AgentIntakeReceipt.address_key == address.key,
        or_(
            AgentIntakeReceipt.author_id.is_distinct_from(author_id),
            AgentIntakeReceipt.respondent_id.is_distinct_from(author_id),
        ),
    ).limit(1))
    if other is not None:
        return False
    address.private_memory_user_id = author_id
    return True
