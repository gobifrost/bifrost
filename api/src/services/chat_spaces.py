"""Persistence and ownership checks for private Chat spaces."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.contracts.agents import ChatSpaceCreate, ChatSpacePublic, ChatSpaceUpdate
from src.models.orm import ChatSpace


def public(space: ChatSpace) -> ChatSpacePublic:
    return ChatSpacePublic.model_validate(space)


async def list_spaces(db: AsyncSession, owner_id: UUID) -> list[ChatSpacePublic]:
    spaces = await db.scalars(
        select(ChatSpace)
        .where(ChatSpace.owner_id == owner_id)
        .order_by(ChatSpace.updated_at.desc(), ChatSpace.id)
    )
    return [public(space) for space in spaces]


async def owned_space_or_404(
    db: AsyncSession,
    owner_id: UUID,
    space_id: UUID,
    *,
    lock: bool = False,
) -> ChatSpace:
    statement = select(ChatSpace).where(
        ChatSpace.id == space_id, ChatSpace.owner_id == owner_id
    )
    if lock:
        statement = statement.with_for_update(of=ChatSpace)
    space = await db.scalar(statement)
    if space is None:
        # A missing and another user's private space intentionally have the same response.
        raise HTTPException(404, "Chat space unavailable.")
    return space


async def create_space(
    db: AsyncSession,
    owner_id: UUID,
    data: ChatSpaceCreate,
) -> ChatSpacePublic:
    space = ChatSpace(
        owner_id=owner_id,
        name=data.name,
        appearance=data.appearance,
    )
    db.add(space)
    await db.flush()
    return public(space)


async def update_space(
    db: AsyncSession,
    owner_id: UUID,
    space_id: UUID,
    data: ChatSpaceUpdate,
) -> ChatSpacePublic:
    space = await owned_space_or_404(db, owner_id, space_id, lock=True)
    if data.name is not None:
        space.name = data.name
    if data.appearance is not None:
        space.appearance = data.appearance
    await db.flush()
    return public(space)


async def delete_space(
    db: AsyncSession,
    owner_id: UUID,
    space_id: UUID,
) -> None:
    """Delete a private space; the database clears, but never deletes, its chats."""
    space = await owned_space_or_404(db, owner_id, space_id, lock=True)
    await db.delete(space)
    await db.flush()
