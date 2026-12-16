"""Generate missing Chat metadata without starting an agent or sending a reply."""

from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select

from src.jobs.platform.base import PlatformJobContext, PlatformJobFailure, define_platform_job


class ChatPresentationPayload(BaseModel):
    conversation_id: UUID
    regenerate: bool = False


async def run_chat_presentation(context: PlatformJobContext, raw_payload: BaseModel) -> dict:
    from src.core.database import get_db_context
    from src.models.enums import ADDRESSED_CHANNEL
    from src.models.orm.agent_intake import AgentConversationAddress
    from src.models.orm.agents import Conversation
    from src.models.orm.thread_grants import ThreadGrant
    from src.services.chat_presentation import first_visible_text, generate_source, generate_title

    payload = ChatPresentationPayload.model_validate(raw_payload)
    async with get_db_context() as db:
        conversation = await db.get(Conversation, payload.conversation_id)
        if not conversation or not conversation.is_active:
            return {}
        address = None
        if conversation.channel == ADDRESSED_CHANNEL:
            address = await db.scalar(select(AgentConversationAddress).where(
                AgentConversationAddress.conversation_id == conversation.id,
                AgentConversationAddress.organization_id == context.organization_id,
            ))
            if not address or not await db.scalar(
                select(ThreadGrant.id).where(ThreadGrant.thread_id == conversation.id).limit(1)
            ):
                return {}
            if str(address.owner_id) != context.requested_by_user_id:
                from src.services.authorization.callers import load_human_caller
                from src.services.thread_access import require_thread_access

                if payload.regenerate:
                    return {}
                caller = await load_human_caller(db, UUID(context.requested_by_user_id))
                await require_thread_access(db, caller, conversation.id, require_grant=True)
        elif conversation.channel != "chat" or str(conversation.user_id) != context.requested_by_user_id:
            return {}

        # Keep the two generations independent. A failed style cannot discard
        # a successful title, and a shared style never sees the opening text.
        failed = False
        if address:
            try:
                async with db.begin_nested():
                    await generate_source(db, address, regenerate=payload.regenerate)
            except Exception:
                failed = True
        if not conversation.title or payload.regenerate:
            opening = await first_visible_text(db, conversation)
            if opening:
                try:
                    async with db.begin_nested():
                        await generate_title(db, conversation.id, opening, regenerate=payload.regenerate)
                except Exception:
                    failed = True
    if failed:
        raise PlatformJobFailure("chat_presentation_failed", "Could not generate all Chat details.")
    return {}


CHAT_PRESENTATION_DEFINITION = define_platform_job(
    "chat.presentation", ChatPresentationPayload, run_chat_presentation,
)
