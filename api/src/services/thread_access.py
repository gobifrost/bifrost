"""Authorization and durable sharing for externally addressed threads.

An addressed conversation remains the one transcript.  This module adds only
reader grants around its existing address row; it never creates a copied chat
or treats a display author as an identity.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.role_membership import load_role_memberships
from src.core.principal import UserPrincipal
from src.models.contracts.agents import (
    ConversationPublic,
    MessagePublic,
    ThreadGrantPublic,
    ThreadPublic,
    ThreadShareRequest,
    ThreadUpdateRequest,
)
from src.models.enums import ADDRESSED_CHANNEL
from src.models.orm.agent_intake import AgentConversationAddress, ChatSourceStyle
from src.models.orm.agents import Conversation, Message
from src.models.orm.thread_grants import ThreadGrant
from src.models.orm.users import Role, User
from src.services.agent_intake_address import thread_address
from src.services.chat_presentation import missing_source_fields, queue_presentation, source_join
from src.services.conversation_messages import correspondence_filter, thread_history
from src.services.authorization.enforce import Caller, load_caller, user_reach
from src.services.authorization.callers import CallerUnavailable, load_human_caller

class ThreadAccessUnavailable(ValueError):
    """The thread does not exist at the caller's allowed privacy boundary."""


class ThreadAccessConflict(ValueError):
    """The requested durable thread change is invalid."""


@dataclass(frozen=True)
class ThreadAccess:
    conversation: Conversation
    address: AgentConversationAddress
    is_owner: bool
    preview: str | None = None
    opening: str | None = None
    style: ChatSourceStyle | None = None


def _is_public_ticket(address: AgentConversationAddress) -> bool:
    return (address.address or {}).get("subject") == "ticket.public"


async def _load_address(
    db: AsyncSession, thread_id: UUID, *, lock: bool = False
) -> tuple[Conversation, AgentConversationAddress] | None:
    statement = (
        select(Conversation, AgentConversationAddress)
        .join(
            AgentConversationAddress,
            AgentConversationAddress.conversation_id == Conversation.id,
        )
        .where(Conversation.id == thread_id, Conversation.channel == ADDRESSED_CHANNEL)
    )
    if lock:
        statement = statement.with_for_update(of=(Conversation, AgentConversationAddress)).execution_options(populate_existing=True)
    return (await db.execute(statement)).tuples().one_or_none()


async def _has_grant(
    db: AsyncSession, thread_id: UUID, user_id: UUID
) -> bool:
    memberships = await load_role_memberships(db, user_id)
    statement = select(ThreadGrant.id).where(
        ThreadGrant.thread_id == thread_id,
        (ThreadGrant.user_id == user_id)
        | (ThreadGrant.role_id.in_(memberships.all_role_ids) if memberships.all_role_ids else False),
    )
    return await db.scalar(statement) is not None


async def require_thread_access(
    db: AsyncSession, caller: Caller, thread_id: UUID, *, require_grant: bool = False
) -> ThreadAccess:
    """Return a currently authorized addressed thread or its privacy boundary.

    Role membership is resolved live (including inherited roles), reach is
    reevaluated on every read and worker pickup, and external users receive
    only explicitly shared public-ticket threads.
    """
    if caller.ctx is None:
        raise ThreadAccessUnavailable("Thread is unavailable")
    loaded = await _load_address(db, thread_id)
    if loaded is None:
        raise ThreadAccessUnavailable("Thread is unavailable")
    conversation, address = loaded
    user_id = caller.ctx.user_id
    if address.private_memory_user_id is not None:
        from src.services.memory_access import is_direct_memory_user

        if address.private_memory_user_id != user_id or not is_direct_memory_user(caller.principal):
            raise ThreadAccessUnavailable("Thread is unavailable")
    is_owner = address.owner_id == user_id
    if not conversation.is_active or not user_reach(caller).covers(address.organization_id):
        raise ThreadAccessUnavailable("Thread is unavailable")
    # Global-thread collaboration is deliberately disabled. A global owner
    # still uses the same durable address and transcript.
    if address.organization_id is None:
        if not is_owner or require_grant:
            raise ThreadAccessUnavailable("Thread is unavailable")
        return ThreadAccess(conversation, address, True)
    granted = await _has_grant(db, conversation.id, user_id)
    if caller.principal.is_external:
        if not (_is_public_ticket(address) and granted):
            raise ThreadAccessUnavailable("Thread is unavailable")
    elif (not is_owner or require_grant) and not granted:
        raise ThreadAccessUnavailable("Thread is unavailable")
    return ThreadAccess(conversation, address, is_owner)


async def _require_owner(
    db: AsyncSession, caller: Caller, thread_id: UUID
) -> ThreadAccess:
    access = await require_thread_access(db, caller, thread_id)
    if not access.is_owner:
        raise ThreadAccessUnavailable("Thread is unavailable")
    return access


def _grant_public(grant: ThreadGrant) -> ThreadGrantPublic:
    return ThreadGrantPublic(
        id=grant.id,
        user_id=grant.user_id,
        role_id=grant.role_id,
        granted_by_user_id=grant.granted_by_user_id,
        created_at=grant.created_at,
    )


async def _thread_public(db: AsyncSession, access: ThreadAccess) -> ThreadPublic:
    grants: list[ThreadGrantPublic] = []
    if access.is_owner:
        rows = await db.scalars(
            select(ThreadGrant)
            .where(ThreadGrant.thread_id == access.conversation.id)
            .order_by(ThreadGrant.created_at, ThreadGrant.id)
        )
        grants = [_grant_public(row) for row in rows]
    return ThreadPublic(
        id=access.conversation.id,
        address=thread_address(access.address.address),
        owner_id=access.address.owner_id,
        organization_id=access.address.organization_id,
        status=access.address.status,
        assignee_user_id=access.address.assignee_user_id,
        grants=grants,
        read_only=not access.is_owner,
    )


async def get_thread(
    db: AsyncSession, principal: UserPrincipal, thread_id: UUID
) -> ThreadPublic:
    caller = await load_caller(db, principal)
    return await _thread_public(db, await require_thread_access(db, caller, thread_id))


async def _require_valid_grantees(
    db: AsyncSession,
    organization_id: UUID,
    request: ThreadShareRequest,
    *,
    allow_external: bool,
) -> None:
    user_ids = set(request.user_ids)
    users = (
        await db.scalars(
            select(User).where(User.id.in_(user_ids), User.is_active.is_(True))
        )
    ).all()
    if {user.id for user in users} != user_ids:
        raise ThreadAccessConflict("A shared user is unavailable")
    for user in users:
        try:
            participant = await load_human_caller(db, user.id)
        except CallerUnavailable as exc:
            raise ThreadAccessConflict("A shared user is unavailable") from exc
        if not user_reach(participant).covers(organization_id):
            raise ThreadAccessConflict("A shared user cannot access this organization")
        if user.is_external and not allow_external:
            raise ThreadAccessConflict("External users may only access public tickets")
    role_ids = set(request.role_ids)
    found_roles = set(
        (await db.scalars(select(Role.id).where(Role.id.in_(role_ids)))).all()
    )
    if found_roles != role_ids:
        raise ThreadAccessConflict("A shared role is unavailable")


async def share(
    db: AsyncSession,
    principal: UserPrincipal,
    thread_id: UUID,
    request: ThreadShareRequest,
) -> ThreadPublic:
    caller = await load_caller(db, principal)
    access = await _require_owner(db, caller, thread_id)
    if access.address.organization_id is None:
        raise ThreadAccessConflict("Global threads cannot be shared")
    locked = await _load_address(db, thread_id, lock=True)
    if locked is None:
        raise ThreadAccessUnavailable("Thread is unavailable")
    if locked[1].private_memory_user_id is not None:
        raise ThreadAccessConflict("A private memory conversation cannot be shared")
    await _require_valid_grantees(
        db,
        access.address.organization_id,
        request,
        allow_external=_is_public_ticket(access.address),
    )
    existing = (
        await db.scalars(select(ThreadGrant).where(ThreadGrant.thread_id == thread_id))
    ).all()
    existing_users = {grant.user_id for grant in existing if grant.user_id is not None}
    existing_roles = {grant.role_id for grant in existing if grant.role_id is not None}
    for user_id in request.user_ids:
        if user_id not in existing_users:
            db.add(ThreadGrant(
                thread_id=thread_id,
                user_id=user_id,
                granted_by_user_id=access.address.owner_id,
            ))
    for role_id in request.role_ids:
        if role_id not in existing_roles:
            db.add(ThreadGrant(
                thread_id=thread_id,
                role_id=role_id,
                granted_by_user_id=access.address.owner_id,
            ))
    await db.flush()
    if not existing and (request.user_ids or request.role_ids):
        # Sharing is the first point at which connector correspondence belongs in Chat.
        await queue_presentation(db, access.conversation, principal, address=access.address)
    return await _thread_public(db, access)


async def revoke(
    db: AsyncSession, principal: UserPrincipal, thread_id: UUID, grant_id: UUID
) -> None:
    caller = await load_caller(db, principal)
    await _require_owner(db, caller, thread_id)
    grant = await db.scalar(select(ThreadGrant).where(
        ThreadGrant.id == grant_id, ThreadGrant.thread_id == thread_id
    ))
    if grant is None:
        raise ThreadAccessUnavailable("Thread grant is unavailable")
    await db.delete(grant)
    await db.flush()


async def update_thread(
    db: AsyncSession,
    principal: UserPrincipal,
    thread_id: UUID,
    request: ThreadUpdateRequest,
) -> ThreadPublic:
    caller = await load_caller(db, principal)
    access = await _require_owner(db, caller, thread_id)
    if "assignee_user_id" in request.model_fields_set and request.assignee_user_id is not None:
        locked = await _load_address(db, thread_id, lock=True)
        if locked is None or locked[1].private_memory_user_id is not None:
            raise ThreadAccessConflict("A private memory conversation cannot be assigned")
        assignee = await db.get(User, request.assignee_user_id)
        if assignee is None or not assignee.is_active:
            raise ThreadAccessConflict("Assignee is unavailable")
        try:
            assignee_caller = await load_human_caller(db, assignee.id)
            await require_thread_access(db, assignee_caller, thread_id)
        except (CallerUnavailable, ThreadAccessUnavailable) as exc:
            raise ThreadAccessConflict("Assignee must have thread access") from exc
    if request.status is not None:
        access.address.status = request.status
    if "assignee_user_id" in request.model_fields_set:
        access.address.assignee_user_id = request.assignee_user_id
    await db.flush()
    return await _thread_public(db, access)


async def thread_messages(
    db: AsyncSession,
    thread_id: UUID,
    *,
    before_sequence: int | None = None,
    limit: int = 200,
) -> list[MessagePublic]:
    """Safe addressed-thread projection: textual user/final assistant turns only."""
    rows = await thread_history(
        db, thread_id, before_sequence - 1 if before_sequence is not None else None,
        limit=min(max(limit, 1), 200),
    )
    return [
        MessagePublic(
            id=row.id,
            conversation_id=row.conversation_id,
            role=row.role,
            content=row.content,
            author=(row.thread_input or {}).get("author"),
            sequence=row.sequence,
            created_at=row.created_at,
        )
        for row in rows
    ]


def thread_title(opening: str | None) -> str:
    """Use only correspondence already visible to the reader, never address IDs."""
    text = re.sub(r"<@!?[0-9]+>", "", opening or "")
    text = " ".join(text.split())
    if not text:
        return "Shared Conversation"
    return text if len(text) <= 96 else text[:95].rstrip() + "…"


def _opening_message():
    # Keep the title stable across pagination, including outbound-first threads.
    return (
        select(Message.content)
        .where(Message.conversation_id == Conversation.id, correspondence_filter(), Message.content.is_not(None))
        .order_by(Message.sequence).limit(1).correlate(Conversation).scalar_subquery()
    )


async def shared_conversation_public(
    db: AsyncSession, conversation: Conversation,
) -> ConversationPublic:
    """Project an already authorized shared thread the same way in Chat and on reload."""
    count = (
        select(func.count(Message.id))
        .where(Message.conversation_id == Conversation.id, correspondence_filter())
        .correlate(Conversation).scalar_subquery()
    )
    subject, opening, message_count, style = (await db.execute(
        select(AgentConversationAddress.address["subject"].astext, _opening_message(), count, ChatSourceStyle)
        .select_from(Conversation)
        .join(AgentConversationAddress, AgentConversationAddress.conversation_id == Conversation.id)
        .outerjoin(ChatSourceStyle, source_join())
        .where(Conversation.id == conversation.id)
    )).one()
    return ConversationPublic(
        id=conversation.id,
        channel=conversation.channel,
        title=conversation.title or thread_title(opening),
        source_label=style.label if style and style.label else "External Chat",
        source_icon=style.icon if style else None,
        source_color=style.color if style else None,
        needs_presentation=bool(
            (opening and not conversation.title) or
            (subject and subject.strip() and missing_source_fields(style))
        ),
        is_active=conversation.is_active,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        message_count=message_count,
        read_only=True,
    )


async def accessible_threads(
    db: AsyncSession,
    caller: Caller,
    *,
    active_only: bool = True,
    limit: int,
    include_ids: set[UUID],
) -> list[ThreadAccess]:
    """Addressed threads with a live reader grant, selected in SQL.

    The native Chat list deliberately does not include every address owned by
    a connector.  Owners manage those through the thread API; Chat shows only
    a deliberately granted correspondence view.
    """
    if caller.ctx is None:
        return []
    memberships = await load_role_memberships(db, caller.ctx.user_id)
    grant_subject = or_(
        ThreadGrant.user_id == caller.ctx.user_id,
        ThreadGrant.role_id.in_(memberships.all_role_ids)
        if memberships.all_role_ids else false(),
    )
    preview = (
        select(Message.content)
        .where(Message.conversation_id == Conversation.id, correspondence_filter())
        .order_by(Message.sequence.desc()).limit(1).scalar_subquery()
    )
    statement = (
        select(Conversation, AgentConversationAddress, preview, _opening_message(), ChatSourceStyle)
        .join(
            AgentConversationAddress,
            AgentConversationAddress.conversation_id == Conversation.id,
        )
        .outerjoin(ChatSourceStyle, source_join())
        .join(ThreadGrant, ThreadGrant.thread_id == Conversation.id)
        .where(
            Conversation.channel == ADDRESSED_CHANNEL,
            AgentConversationAddress.organization_id.is_not(None),
            AgentConversationAddress.private_memory_user_id.is_(None),
            grant_subject,
        )
        .order_by(Conversation.updated_at.desc(), Conversation.id)
        .distinct()
    )
    reach = user_reach(caller).where(AgentConversationAddress.organization_id)
    if reach is not None:
        statement = statement.where(reach)
    if active_only:
        statement = statement.where(Conversation.is_active.is_(True))
    if caller.principal.is_external:
        statement = statement.where(
            AgentConversationAddress.address["subject"].astext == "ticket.public"
        )
    rows = (await db.execute(statement.limit(limit))).all()
    if include_ids:
        requested = (await db.execute(
            statement.where(Conversation.id.in_(include_ids))
        )).all()
        seen = {row[0].id for row in rows}
        rows.extend(row for row in requested if row[0].id not in seen)
    return [
        ThreadAccess(conversation, address, address.owner_id == caller.ctx.user_id, text, opening, style)
        for conversation, address, text, opening, style in rows
    ]
