"""Private, revisioned organization state for a user's own Chat conversations."""

from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.contracts.agents import (
    ChatWorkPreferencePublic,
    ChatWorkPreferenceState,
    ChatWorkPreferenceWrite,
)
from src.models.enums import ADDRESSED_CHANNEL
from src.models.orm import Conversation, UserChatWorkPreference


class ChatWorkPreferenceConflict(Exception):
    def __init__(self, preference: ChatWorkPreferencePublic):
        self.preference = preference


def empty_preference() -> ChatWorkPreferencePublic:
    return ChatWorkPreferencePublic(revision=0, state=ChatWorkPreferenceState())


def public(row: UserChatWorkPreference) -> ChatWorkPreferencePublic:
    return ChatWorkPreferencePublic(
        revision=row.revision,
        state=ChatWorkPreferenceState.model_validate(row.state),
    )


async def _owned_active_ids(
    db: AsyncSession,
    owner_id: UUID,
    state: ChatWorkPreferenceState,
) -> set[UUID]:
    requested = {*state.marks, *state.order}
    if not requested:
        return set()
    return set(
        await db.scalars(
            select(Conversation.id).where(
                Conversation.id.in_(requested),
                Conversation.user_id == owner_id,
                Conversation.is_active.is_(True),
                Conversation.channel.not_in(("specialist", ADDRESSED_CHANNEL)),
            )
        )
    )


async def normalized_state(
    db: AsyncSession,
    owner_id: UUID,
    state: ChatWorkPreferenceState,
    *,
    ignore_unavailable: bool,
) -> ChatWorkPreferenceState:
    owned = await _owned_active_ids(db, owner_id, state)
    requested = {*state.marks, *state.order}
    if requested - owned and not ignore_unavailable:
        # Do not reveal whether an unavailable UUID belongs to another user.
        raise HTTPException(404, "One or more chats are unavailable.")
    marks = {
        conversation_id: mark
        for conversation_id, mark in state.marks.items()
        if conversation_id in owned
    }
    order = [
        conversation_id
        for conversation_id in state.order
        if conversation_id in marks and marks[conversation_id].next_up
    ]
    return ChatWorkPreferenceState(marks=marks, order=order)


async def get_preference(
    db: AsyncSession,
    owner_id: UUID,
) -> ChatWorkPreferencePublic:
    row = await db.get(UserChatWorkPreference, owner_id)
    if row is None:
        return empty_preference()
    current = public(row)
    return ChatWorkPreferencePublic(
        revision=current.revision,
        state=await normalized_state(db, owner_id, current.state, ignore_unavailable=True),
    )


async def save_preference(
    db: AsyncSession,
    owner_id: UUID,
    data: ChatWorkPreferenceWrite,
) -> ChatWorkPreferencePublic:
    state = await normalized_state(db, owner_id, data.state, ignore_unavailable=False)
    await db.execute(
        insert(UserChatWorkPreference)
        .values(user_id=owner_id, revision=0, state={})
        .on_conflict_do_nothing(index_elements=["user_id"])
    )
    row = await db.scalar(
        select(UserChatWorkPreference)
        .where(UserChatWorkPreference.user_id == owner_id)
        .with_for_update()
    )
    assert row is not None
    current = public(row)
    if data.expected_revision != current.revision:
        raise ChatWorkPreferenceConflict(current)
    row.state = state.model_dump(mode="json")
    row.revision += 1
    await db.flush()
    return public(row)
