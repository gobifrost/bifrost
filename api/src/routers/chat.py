"""
Chat Router

Chat conversations and messaging for AI agents.
HTTP endpoints for conversations and messages.

For real-time streaming, use the WebSocket endpoint at /ws/connect
(see websocket.py) with chat:{conversation_id} channel subscription.
"""

import json
import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, cast
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import func, select, update
from sqlalchemy.orm import selectinload

from src.core.auth import CurrentActiveUser
from src.core.db_deps import DbSession
from src.services.authorization.enforce import (
    Caller,
    authorize_operation,
    load_caller,
    org_target,
)
from src.services.authorization.agent_runtime import (
    AgentRuntimeAuthorizationError,
    authorize_agent_execution,
)
from src.models.contracts.agents import (
    ChatRequest,
    ChatResponse,
    ChatRunCancelResponse,
    ChatRunCreateRequest,
    ChatRunCreateResponse,
    ChatRunStateResponse,
    ChatModelProfilePublic,
    ChatModelProfilesResponse,
    ChatSpaceCreate,
    ChatSpacePublic,
    ChatSpaceUpdate,
    ConversationSpaceUpdate,
    ChatWorkPreferencePublic,
    ChatWorkPreferenceWrite,
    ConversationCreate,
    ConversationPublic,
    ConversationSummary,
    MessagePublic,
    AttachmentPublic,
    AttachmentUploadResponse,
    ChatArtifactPublic,
    ChatArtifactUpdate,
    ToolCall,
)
from src.models.contracts.chat_routines import RoutineDefinition, RoutineList, RoutinePublic
from src.services import chat_routines
from src.models.enums import ADDRESSED_CHANNEL, MessageRole
from src.models.orm import Artifact, Agent, Conversation, Message, MessageAttachment
from src.services.ai_model_service import AIModelService
from src.services.chat_attachments import (
    MAX_FILES_PER_MESSAGE,
    ChatAttachmentError,
    ChatAttachmentService,
)
from src.services.memory_access import is_direct_memory_user
from src.services.chat_runs import (
    _viewer_content_by_message_id,
    cancel_chat_run,
    conversation_public,
    create_chat_run,
    get_chat_state,
    load_conversation_or_404,
    send_chat_message,
)
from src.services.chat_spaces import (
    create_space,
    delete_space,
    list_spaces,
    owned_space_or_404,
    update_space,
)
from src.services.chat_work_preferences import (
    ChatWorkPreferenceConflict,
    get_preference,
    save_preference,
)
from src.models.contracts.platform_jobs import PlatformJobAccepted
from src.services.chat_presentation import queue_presentation
from src.services.thread_access import (
    ThreadAccessUnavailable, accessible_threads, require_thread_access, shared_conversation_public,
    thread_messages, thread_title,
)

logger = logging.getLogger(__name__)


async def _authorize_chat_route(
    request: Request,
    db: DbSession,
    user: CurrentActiveUser,
) -> None:
    """Gate private Chat at the direct caller's home organization."""
    if not is_direct_memory_user(user):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Chat requires a direct user credential")
    caller = await load_caller(db, user)
    if caller.ctx is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Chat caller is unavailable")
    await authorize_operation(
        db,
        user,
        f"{request.method} {request.scope['route'].path}",
        org_target(caller.ctx.home_organization_id),
    )


router = APIRouter(
    prefix="/api/chat",
    tags=["Chat"],
    dependencies=[Depends(_authorize_chat_route)],
)


async def _chat_caller(db: DbSession, user: CurrentActiveUser) -> tuple[Caller, UUID]:
    """Load the original caller for ownership; principal remains effects-only."""
    caller = await load_caller(db, user)
    if caller.ctx is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Chat caller is unavailable")
    return caller, caller.ctx.user_id


@router.get("/routines")
async def get_routines(db: DbSession, user: CurrentActiveUser) -> RoutineList:
    caller, _ = await _chat_caller(db, user)
    return await chat_routines.list_routines(db, caller)


@router.post("/routines", status_code=201)
async def create_routine(data: RoutineDefinition, db: DbSession, user: CurrentActiveUser) -> RoutinePublic:
    caller, _ = await _chat_caller(db, user)
    return await chat_routines.create_routine(db, caller, data)


@router.put("/routines/{routine_id}")
async def edit_routine(
    routine_id: UUID, data: RoutineDefinition, db: DbSession, user: CurrentActiveUser,
) -> RoutinePublic:
    caller, _ = await _chat_caller(db, user)
    return await chat_routines.change_routine(db, caller, routine_id, "edit", data)


@router.post("/routines/{routine_id}/pause")
async def pause_routine(routine_id: UUID, db: DbSession, user: CurrentActiveUser) -> RoutinePublic:
    caller, _ = await _chat_caller(db, user)
    return await chat_routines.change_routine(db, caller, routine_id, "pause")


@router.post("/routines/{routine_id}/resume")
async def resume_routine(routine_id: UUID, db: DbSession, user: CurrentActiveUser) -> RoutinePublic:
    caller, _ = await _chat_caller(db, user)
    return await chat_routines.change_routine(db, caller, routine_id, "resume")


@router.delete("/routines/{routine_id}", status_code=204)
async def delete_routine(routine_id: UUID, db: DbSession, user: CurrentActiveUser) -> None:
    caller, _ = await _chat_caller(db, user)
    await chat_routines.change_routine(db, caller, routine_id, "remove")


@router.get("/spaces")
async def get_spaces(db: DbSession, user: CurrentActiveUser) -> list[ChatSpacePublic]:
    """List the caller's private Chat spaces."""
    _, owner_id = await _chat_caller(db, user)
    return await list_spaces(db, owner_id)


@router.post("/spaces", status_code=status.HTTP_201_CREATED)
async def create_space_route(
    data: ChatSpaceCreate,
    db: DbSession,
    user: CurrentActiveUser,
) -> ChatSpacePublic:
    """Create a private Chat space for the caller."""
    _, owner_id = await _chat_caller(db, user)
    return await create_space(db, owner_id, data)


@router.patch("/spaces/{space_id}")
async def update_space_route(
    space_id: UUID,
    data: ChatSpaceUpdate,
    db: DbSession,
    user: CurrentActiveUser,
) -> ChatSpacePublic:
    """Update a caller-owned Chat space's name or appearance."""
    _, owner_id = await _chat_caller(db, user)
    return await update_space(db, owner_id, space_id, data)


@router.delete("/spaces/{space_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_space_route(
    space_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
) -> None:
    """Delete a private space while preserving its conversations as unfiled chats."""
    _, owner_id = await _chat_caller(db, user)
    await delete_space(db, owner_id, space_id)


@router.get("/work-preferences", response_model_exclude_none=True)
async def get_work_preferences(
    db: DbSession,
    user: CurrentActiveUser,
) -> ChatWorkPreferencePublic:
    """Return the caller's private pin, snooze, and ordering state."""
    _, owner_id = await _chat_caller(db, user)
    return await get_preference(db, owner_id)


@router.put("/work-preferences", response_model_exclude_none=True)
async def update_work_preferences(
    data: ChatWorkPreferenceWrite,
    db: DbSession,
    user: CurrentActiveUser,
) -> ChatWorkPreferencePublic:
    """Save private Chat work organization with optimistic concurrency."""
    _, owner_id = await _chat_caller(db, user)
    try:
        return await save_preference(db, owner_id, data)
    except ChatWorkPreferenceConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "message": "Chat organization changed in another session.",
                "preference": exc.preference.model_dump(mode="json", exclude_none=True),
            },
        ) from exc


def _chat_file_kind(
    message_role: MessageRole | None,
) -> Literal["attachment", "artifact"]:
    """Classify files from their Chat binding, independent of their storage key."""
    return "attachment" if message_role in {None, MessageRole.USER} else "artifact"


@router.get("/model-profiles")
async def get_model_profiles(db: DbSession, user: CurrentActiveUser) -> ChatModelProfilesResponse:
    """Return administrator-governed reusable model profiles available in Chat."""
    await _chat_caller(db, user)
    service = AIModelService(db)
    profiles, default_profile_id = await service.list_chat_profiles()
    return ChatModelProfilesResponse(
        profiles=[
            ChatModelProfilePublic(
                id=profile.id,
                name=profile.name,
                label=profile.name,
                capabilities=await service.profile_capabilities(profile),
            )
            for profile in profiles
        ],
        default_profile_id=default_profile_id,
    )


# =============================================================================
# Conversation CRUD
# =============================================================================


@router.post("/conversations", status_code=status.HTTP_201_CREATED)
async def create_conversation(
    request: ConversationCreate,
    db: DbSession,
    user: CurrentActiveUser,
) -> ConversationPublic:
    """Create a new conversation, optionally with an agent."""
    caller, owner_id = await _chat_caller(db, user)
    agent = None
    agent_name = None

    if request.space_id is not None:
        # Hold the selected private space through the insert, so a concurrent delete
        # cannot turn an apparently successful selected-space creation into unfiled chat.
        await owned_space_or_404(db, owner_id, request.space_id, lock=True)

    # If agent_id provided, verify agent exists and user has access
    if request.agent_id:
        result = await db.execute(
            select(Agent)
            .where(Agent.id == request.agent_id)
            .where(Agent.is_active.is_(True))
        )
        agent = result.scalar_one_or_none()

        if not agent:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Agent {request.agent_id} not found",
            )

        try:
            caller, agent = await authorize_agent_execution(db, caller, agent.id)
        except AgentRuntimeAuthorizationError as exc:
            raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc

        agent_name = agent.name

    # Create conversation (agent_id can be None for agentless chat)
    conversation_id = uuid4()
    now = datetime.now(timezone.utc)

    conversation = Conversation(
        id=conversation_id,
        agent_id=agent.id if agent else None,
        user_id=owner_id,
        space_id=request.space_id,
        channel=request.channel.value,
        title=request.title,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    db.add(conversation)
    await db.flush()

    return ConversationPublic(
        id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=None if conversation.channel == ADDRESSED_CHANNEL else conversation.user_id,
        space_id=conversation.space_id,
        channel=conversation.channel,
        title=conversation.title,
        is_active=conversation.is_active,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        message_count=0,
        agent_name=agent_name,
    )


@router.get("/conversations")
async def list_conversations(
    db: DbSession,
    user: CurrentActiveUser,
    agent_id: UUID | None = None,
    space_id: UUID | None = None,
    include_ids: list[UUID] = Query(default_factory=list, max_length=500),
    active_only: bool = True,
    limit: int = 50,
    offset: int = 0,
) -> list[ConversationSummary]:
    """List user's conversations."""
    caller, owner_id = await _chat_caller(db, user)
    last_message_preview = (
        select(Message.content)
        .where(Message.conversation_id == Conversation.id)
        .order_by(Message.sequence.desc())
        .limit(1)
        .scalar_subquery()
    )
    stmt = select(Conversation, Agent.name, last_message_preview).outerjoin(
        Agent, Conversation.agent_id == Agent.id
    ).where(
        Conversation.user_id == owner_id,
        Conversation.channel.not_in(("specialist", ADDRESSED_CHANNEL)),
    )

    if active_only:
        stmt = stmt.where(Conversation.is_active.is_(True))

    if agent_id:
        stmt = stmt.where(Conversation.agent_id == agent_id)

    if space_id is not None:
        stmt = stmt.where(Conversation.space_id == space_id)

    visible_limit = limit + offset
    recent_rows = list(
        await db.execute(
            stmt.order_by(Conversation.updated_at.desc()).limit(visible_limit)
        )
    )
    requested_rows = []
    if include_ids:
        requested_rows = list(
            await db.execute(
                stmt.where(Conversation.id.in_(include_ids)).order_by(
                    Conversation.updated_at.desc()
                )
            )
        )

    summaries = []
    included_ids: set[UUID] = set()
    for conv, agent_name, preview in [*recent_rows, *requested_rows]:
        if conv.id in included_ids:
            continue
        included_ids.add(conv.id)
        summaries.append(ConversationSummary(
            id=conv.id,
            agent_id=conv.agent_id,
            space_id=conv.space_id,
            agent_name=agent_name,
            title=conv.title,
            updated_at=conv.updated_at,
            last_message_preview=preview[:100] if preview else None,
        ))

    # Addressed conversations use the same durable transcript, but may be
    # exposed through an explicit thread grant. They are intentionally outside
    # spaces and native Chat can only read their safe correspondence projection.
    thread_ids = set(include_ids)
    thread_limit = visible_limit if space_id is None and agent_id is None else 0
    for access in await accessible_threads(
        db,
        caller,
        active_only=active_only,
        limit=thread_limit,
        include_ids=thread_ids,
    ):
        conversation = access.conversation
        if conversation.id in included_ids:
            continue
        included_ids.add(conversation.id)
        summaries.append(ConversationSummary(
            id=conversation.id,
            title=conversation.title or thread_title(access.opening),
            source_label=access.style.label if access.style and access.style.label else "External Chat",
            source_icon=access.style.icon if access.style else None,
            source_color=access.style.color if access.style else None,
            updated_at=conversation.updated_at,
            last_message_preview=access.preview[:100] if access.preview else None,
            read_only=True,
        ))

    requested = [summary for summary in summaries if summary.id in thread_ids]
    recent = sorted(
        (summary for summary in summaries if summary.id not in thread_ids),
        key=lambda summary: summary.updated_at,
        reverse=True,
    )
    return [*recent[offset:offset + limit], *requested]


@router.put("/conversations/{conversation_id}/space")
async def update_conversation_space(
    conversation_id: UUID,
    data: ConversationSpaceUpdate,
    db: DbSession,
    user: CurrentActiveUser,
) -> ConversationSummary:
    """Assign or clear a private space on one of the caller's own Chat conversations."""
    _, owner_id = await _chat_caller(db, user)
    if data.space_id is not None:
        await owned_space_or_404(db, owner_id, data.space_id)

    conversation = await db.scalar(
        select(Conversation)
        .options(selectinload(Conversation.agent))
        .where(
            Conversation.id == conversation_id,
            Conversation.user_id == owner_id,
            Conversation.is_active.is_(True),
            Conversation.channel.not_in(("specialist", ADDRESSED_CHANNEL)),
        )
        .with_for_update(of=Conversation)
    )
    if conversation is None:
        # A missing and another user's conversation intentionally have the same response.
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chat unavailable.")

    conversation.space_id = data.space_id
    await db.flush()
    last_message_preview = await db.scalar(
        select(Message.content)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.sequence.desc())
        .limit(1)
    )
    return ConversationSummary(
        id=conversation.id,
        agent_id=conversation.agent_id,
        space_id=conversation.space_id,
        agent_name=conversation.agent.name if conversation.agent else None,
        title=conversation.title,
        updated_at=conversation.updated_at,
        last_message_preview=(
            last_message_preview[:100] if last_message_preview else None
        ),
    )


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
) -> ConversationPublic:
    """Get conversation details."""
    caller, _ = await _chat_caller(db, user)
    conversation = await load_conversation_or_404(db, conversation_id, caller)

    if conversation.channel == ADDRESSED_CHANNEL:
        return await shared_conversation_public(db, conversation)

    # Get message count
    count_result = await db.execute(
        select(func.count(Message.id))
        .where(Message.conversation_id == conversation_id)
    )
    message_count = count_result.scalar() or 0

    # Get last message time
    last_msg_result = await db.execute(
        select(Message.created_at)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.sequence.desc())
        .limit(1)
    )
    last_message_at = last_msg_result.scalar_one_or_none()

    return conversation_public(conversation, message_count, last_message_at=last_message_at)


@router.post("/conversations/{conversation_id}/presentation")
async def ensure_chat_presentation(
    conversation_id: UUID, db: DbSession, user: CurrentActiveUser, regenerate: bool = False,
) -> PlatformJobAccepted | None:
    """Fill missing display details. Only the owner may replace existing details."""
    caller, owner_id = await _chat_caller(db, user)
    conversation = await db.get(Conversation, conversation_id)
    if not conversation or not conversation.is_active:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation unavailable")
    address = None
    if conversation.channel == ADDRESSED_CHANNEL:
        # An owner can manage a shared source without granting themselves a Chat item.
        try:
            access = await require_thread_access(db, caller, conversation_id, require_grant=not regenerate)
        except ThreadAccessUnavailable as exc:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation unavailable") from exc
        if regenerate and not access.is_owner:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the owner can regenerate Chat details")
        address = access.address
    elif conversation.channel != "chat" or conversation.user_id != owner_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Conversation unavailable")
    return await queue_presentation(db, conversation, user, address=address, regenerate=regenerate)


@router.delete("/conversations/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_conversation(
    conversation_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
) -> None:
    """Delete a conversation (soft delete)."""
    _, owner_id = await _chat_caller(db, user)
    result = await db.execute(
        select(Conversation)
        .where(Conversation.id == conversation_id)
        .where(Conversation.user_id == owner_id, Conversation.channel.not_in(("specialist", ADDRESSED_CHANNEL)))
    )
    conversation = result.scalar_one_or_none()

    if not conversation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Conversation {conversation_id} not found",
        )

    await chat_routines.retire_chat_schedule(db, conversation.id)
    conversation.is_active = False
    conversation.updated_at = datetime.now(timezone.utc)
    await db.flush()


@router.post("/runs", status_code=status.HTTP_201_CREATED, response_model=ChatRunCreateResponse)
async def submit_chat_run(
    request: ChatRunCreateRequest,
    db: DbSession,
    user: CurrentActiveUser,
) -> ChatRunCreateResponse:
    """Persist a user message, queue a durable chat run, and return its snapshot."""
    caller, _ = await _chat_caller(db, user)
    return await create_chat_run(db, caller, request)


@router.get("/conversations/{conversation_id}/state", response_model=ChatRunStateResponse)
async def get_chat_conversation_state(
    conversation_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
) -> ChatRunStateResponse:
    """Return the authoritative chat conversation snapshot for reconnects."""
    caller, _ = await _chat_caller(db, user)
    return await get_chat_state(db, caller, conversation_id)


@router.post("/runs/{run_id}/cancel", response_model=ChatRunCancelResponse)
async def cancel_chat_run_route(
    run_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
) -> ChatRunCancelResponse:
    """Cancel a durable chat run."""
    caller, _ = await _chat_caller(db, user)
    return await cancel_chat_run(db, caller, run_id)


# =============================================================================
# Messages
# =============================================================================


@router.get("/artifacts")
async def list_chat_artifacts(
    db: DbSession,
    user: CurrentActiveUser,
    limit: int = 200,
) -> list[ChatArtifactPublic]:
    """List the current user's durable generated and uploaded Chat files."""
    _, owner_id = await _chat_caller(db, user)
    bounded_limit = min(max(limit, 1), 500)
    result = await db.execute(
        select(Artifact)
        .where(Artifact.created_by_user_id == owner_id)
        .order_by(Artifact.created_at.desc())
        .limit(bounded_limit)
    )
    artifacts = list(result.scalars().all())
    bindings: dict[UUID, tuple[MessageAttachment, str | None, MessageRole | None]] = {}
    if artifacts:
        binding_result = await db.execute(
            select(MessageAttachment, Conversation.title, Message.role)
            .join(Conversation, Conversation.id == MessageAttachment.conversation_id)
            .outerjoin(Message, Message.id == MessageAttachment.message_id)
            .where(
                MessageAttachment.artifact_id.in_(
                    [artifact.id for artifact in artifacts]
                )
            )
            .where(MessageAttachment.message_id.is_not(None))
            .where(Conversation.user_id == owner_id, Conversation.channel != ADDRESSED_CHANNEL)
            .order_by(MessageAttachment.created_at.desc())
        )
        for attachment, title, message_role in binding_result.all():
            bindings.setdefault(
                attachment.artifact_id,
                (attachment, title, message_role),
            )
    return [
        ChatArtifactPublic(
            id=artifact.id,
            conversation_id=(
                bindings[artifact.id][0].conversation_id
                if artifact.id in bindings
                else None
            ),
            message_id=(
                bindings[artifact.id][0].message_id if artifact.id in bindings else None
            ),
            conversation_title=(
                bindings[artifact.id][1] if artifact.id in bindings else None
            ),
            filename=artifact.filename,
            content_type=artifact.content_type,
            size_bytes=artifact.size_bytes,
            kind=_chat_file_kind(
                bindings[artifact.id][2] if artifact.id in bindings else None
            ),
            created_at=artifact.created_at,
        )
        for artifact in artifacts
    ]


@router.patch("/artifacts/{attachment_id}")
async def rename_chat_artifact(
    attachment_id: UUID,
    request: ChatArtifactUpdate,
    db: DbSession,
    user: CurrentActiveUser,
) -> ChatArtifactPublic:
    """Rename a Chat file without changing its immutable storage object."""
    _, owner_id = await _chat_caller(db, user)
    artifact = (
        await db.execute(
            select(Artifact)
            .where(Artifact.id == attachment_id)
            .where(Artifact.created_by_user_id == owner_id)
        )
    ).scalar_one_or_none()
    if artifact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")
    if Path(request.filename).suffix.casefold() != Path(artifact.filename).suffix.casefold():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Keep the file's existing extension when renaming it.",
        )
    artifact.filename = request.filename
    await db.execute(
        update(MessageAttachment)
        .where(MessageAttachment.artifact_id == artifact.id)
        .values(filename=request.filename)
    )
    await db.flush()
    binding = (
        await db.execute(
            select(MessageAttachment, Conversation.title, Message.role)
            .join(Conversation, Conversation.id == MessageAttachment.conversation_id)
            .outerjoin(Message, Message.id == MessageAttachment.message_id)
            .where(MessageAttachment.artifact_id == artifact.id)
            .where(Conversation.user_id == owner_id, Conversation.channel != ADDRESSED_CHANNEL)
            .limit(1)
        )
    ).one_or_none()
    attachment = binding[0] if binding else None
    return ChatArtifactPublic(
        id=artifact.id,
        conversation_id=attachment.conversation_id if attachment else None,
        message_id=attachment.message_id if attachment else None,
        conversation_title=binding[1] if binding else None,
        filename=artifact.filename,
        content_type=artifact.content_type,
        size_bytes=artifact.size_bytes,
        kind=_chat_file_kind(binding[2] if binding else None),
        created_at=artifact.created_at,
    )


@router.delete("/artifacts/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_chat_artifact(
    attachment_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
) -> Response:
    """Delete one Chat file owned by the current user."""
    _, owner_id = await _chat_caller(db, user)
    artifact = await db.scalar(
        select(Artifact)
        .where(Artifact.id == attachment_id)
        .where(Artifact.created_by_user_id == owner_id)
    )
    if artifact is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")

    from src.services.artifacts import ArtifactService

    await ArtifactService(db).delete(artifact)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/conversations/{conversation_id}/attachments")
async def upload_attachments(
    conversation_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
    files: list[UploadFile] = File(...),
) -> AttachmentUploadResponse:
    """Validate and store files for the next message in this conversation."""
    _, owner_id = await _chat_caller(db, user)
    conversation = (
        await db.execute(
            select(Conversation)
            .where(Conversation.id == conversation_id)
            .where(Conversation.user_id == owner_id, Conversation.channel != ADDRESSED_CHANNEL)
        )
    ).scalar_one_or_none()
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
    if len(files) > MAX_FILES_PER_MESSAGE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Attach no more than {MAX_FILES_PER_MESSAGE} files per message.",
        )

    service = ChatAttachmentService(db)
    stored: list[MessageAttachment] = []
    try:
        for upload in files:
            stored.append(
                await service.store(
                    conversation_id=conversation_id,
                    filename=upload.filename or "attachment",
                    content_type=upload.content_type or "application/octet-stream",
                    content=await upload.read(),
                )
            )
    except ChatAttachmentError as exc:
        from src.services.file_storage.service import get_file_storage_service

        storage = get_file_storage_service(db)
        for attachment in stored:
            await storage.delete_raw_from_s3(attachment.s3_key)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return AttachmentUploadResponse(
        attachments=[
            AttachmentPublic(
                id=attachment.artifact_id,
                filename=attachment.filename,
                content_type=attachment.content_type,
                size_bytes=attachment.size_bytes,
                kind="attachment",
            )
            for attachment in stored
        ]
    )


@router.delete(
    "/conversations/{conversation_id}/attachments/{attachment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_unbound_attachment(
    conversation_id: UUID,
    attachment_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
) -> Response:
    """Delete an uploaded attachment that was never bound to a message."""
    _, owner_id = await _chat_caller(db, user)
    attachment = (
        await db.execute(
            select(MessageAttachment)
            .join(Conversation, Conversation.id == MessageAttachment.conversation_id)
            .where(MessageAttachment.artifact_id == attachment_id)
            .where(MessageAttachment.conversation_id == conversation_id)
            .where(MessageAttachment.message_id.is_(None))
            .where(Conversation.user_id == owner_id, Conversation.channel != ADDRESSED_CHANNEL)
        )
    ).scalar_one_or_none()
    if attachment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found")

    from src.services.artifacts import ArtifactService

    artifact = await db.get(Artifact, attachment.artifact_id)
    if artifact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found"
        )
    await ArtifactService(db).delete(artifact)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/conversations/{conversation_id}/attachments/{attachment_id}/content")
async def get_attachment_content(
    conversation_id: UUID,
    attachment_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
    download: bool = False,
    preview: bool = False,
) -> Response:
    """Preview or download an attachment after enforcing conversation ownership."""
    _, owner_id = await _chat_caller(db, user)
    attachment = (
        await db.execute(
            select(MessageAttachment)
            .join(Conversation, Conversation.id == MessageAttachment.conversation_id)
            .where(MessageAttachment.artifact_id == attachment_id)
            .where(MessageAttachment.conversation_id == conversation_id)
            .where(Conversation.user_id == owner_id, Conversation.channel != ADDRESSED_CHANNEL)
            .limit(1)
        )
    ).scalar_one_or_none()
    if attachment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found")

    from src.services.artifacts import ArtifactService, is_browser_active_content_type

    artifact = await db.get(Artifact, attachment.artifact_id)
    if artifact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found"
        )
    content = await ArtifactService(db).read(artifact)
    if preview:
        from shared.artifact_preview import preview_office_artifact

        preview_html = await asyncio.to_thread(
            preview_office_artifact, content, attachment.content_type
        )
        if preview_html is not None:
            return Response(
                content=preview_html,
                media_type="text/html",
                headers={
                    "Content-Security-Policy": (
                        "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
                    ),
                    "X-Content-Type-Options": "nosniff",
                },
            )
    disposition = (
        "attachment"
        if download or is_browser_active_content_type(attachment.content_type)
        else "inline"
    )
    encoded_filename = quote(attachment.filename, safe="")
    return Response(
        content=content,
        media_type=attachment.content_type,
        headers={
            "Content-Disposition": (
                f"{disposition}; filename*=UTF-8''{encoded_filename}"
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/conversations/{conversation_id}/messages")
async def get_messages(
    conversation_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
    limit: int = 100,
    before_sequence: int | None = None,
) -> list[MessagePublic]:
    """Get messages in a conversation."""
    caller, _ = await _chat_caller(db, user)
    conversation = await load_conversation_or_404(db, conversation_id, caller)

    if conversation.channel == ADDRESSED_CHANNEL:
        return await thread_messages(
            db, conversation.id, before_sequence=before_sequence, limit=limit
        )

    # Get messages
    stmt = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
    )

    if before_sequence is not None:
        stmt = stmt.where(Message.sequence < before_sequence)

    bounded_limit = min(max(limit, 1), 200)
    stmt = stmt.order_by(Message.sequence.desc()).limit(bounded_limit)

    result = await db.execute(stmt)
    messages = list(reversed(result.scalars().all()))
    viewer_content = (
        await _viewer_content_by_message_id(db, messages)
        if conversation.channel == "specialist"
        else {}
    )

    attachments_by_message: dict[UUID, list[MessageAttachment]] = {}
    message_ids = [message.id for message in messages]
    if message_ids:
        attachment_result = await db.execute(
            select(MessageAttachment)
            .where(MessageAttachment.message_id.in_(message_ids))
            .order_by(MessageAttachment.created_at)
        )
        for attachment in attachment_result.scalars().all():
            if attachment.message_id is not None:
                attachments_by_message.setdefault(attachment.message_id, []).append(attachment)

    return [
        MessagePublic(
            id=m.id,
            conversation_id=m.conversation_id,
            role=m.role,
            scheduled_at=(m.thread_input or {}).get("scheduled_at"),
            content=(
                viewer_content.get(m.id)
                if conversation.channel == "specialist" and m.role == MessageRole.TOOL
                else m.content
            ),
            attachments=[
                AttachmentPublic(
                    id=attachment.artifact_id,
                    filename=attachment.filename,
                    content_type=attachment.content_type,
                    size_bytes=attachment.size_bytes,
                    kind=_chat_file_kind(m.role),
                )
                for attachment in attachments_by_message.get(m.id, [])
            ],
            tool_calls=None if conversation.channel == "specialist" else [
                ToolCall(
                    id=tc["id"],
                    name=tc["name"],
                    arguments=json.loads(tc.get("arguments", "{}"))
                    if isinstance(tc.get("arguments"), str)
                    else tc.get("arguments", {}),
                )
                for tc in (m.tool_calls or [])
            ] if m.tool_calls else None,
            tool_call_id=m.tool_call_id,
            tool_name=m.tool_name,
            execution_id=m.execution_id,
            tool_state=cast(Literal["running", "completed", "error"] | None, m.viewer_tool_state),
            tool_result=m.viewer_tool_result,
            subagent=None if conversation.channel == "specialist" else (m.viewer_tool or {}).get("subagent"),
            tool_input=m.viewer_tool_input,
            token_count_input=m.token_count_input,
            token_count_output=m.token_count_output,
            model=m.model,
            duration_ms=m.viewer_duration_ms,
            sequence=m.sequence,
            created_at=m.created_at,
        )
        for m in messages
    ]


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: UUID,
    request: ChatRequest,
    db: DbSession,
    user: CurrentActiveUser,
) -> ChatResponse:
    """
    Send a message to a conversation (non-streaming).

    For streaming responses, use the WebSocket endpoint.
    """
    # The turn is a chat run on a worker, like POST /api/chat/runs; this waits for it.
    caller, _ = await _chat_caller(db, user)
    return await send_chat_message(db, caller, conversation_id, request)
