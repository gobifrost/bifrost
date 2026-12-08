"""Durable Chat video generation through the shared platform-job runner."""

from __future__ import annotations

import logging
from uuid import UUID

from pydantic import BaseModel, Field

from src.jobs.platform.base import (
    PlatformJobContext,
    PlatformJobFailure,
    define_platform_job,
)

VIDEO_GENERATION_JOB_TYPE = "chat.video_generation"
logger = logging.getLogger(__name__)


class VideoGenerationPayload(BaseModel):
    conversation_id: UUID
    message_id: UUID
    filename: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=20_000)


class SDKVideoGenerationPayload(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    prompt: str = Field(min_length=1, max_length=20_000)
    workspace_id: UUID | None = None
    execution_id: UUID | None = None


async def run_video_generation(
    context: PlatformJobContext,
    raw_payload: BaseModel,
) -> dict[str, object]:
    import httpx

    from src.core.database import get_db_context
    from src.models.orm import Conversation, Message
    from src.models.orm.agents import ConversationToolInvocation
    from src.services.artifacts import artifact_ref
    from src.services.chat_attachments import ChatAttachmentService
    from src.services.conversation_tool_invocations import record_chat_effect
    from src.services.media_generation import (
        MediaGenerationError,
        generate_video_with_config,
        get_media_provider_config,
        record_media_usage,
    )

    payload = VideoGenerationPayload.model_validate(raw_payload)
    try:
        async with get_db_context() as db:
            conversation = await db.get(Conversation, payload.conversation_id)
            message = await db.get(Message, payload.message_id)
            if (
                conversation is None
                or str(conversation.user_id) != context.requested_by_user_id
                or message is None
                or message.conversation_id != conversation.id
            ):
                raise PlatformJobFailure(
                    "chat_target_not_found",
                    "The Chat message for this video no longer exists.",
                )

            invocation = await db.get(ConversationToolInvocation, message.id)
            if invocation is None or invocation.message_id != message.id:
                raise PlatformJobFailure(
                    "chat_invocation_missing", "The video request has no recorded tool invocation."
                )
            if "effect" in invocation.audit:
                result = (invocation.viewer or {}).get("result") or {}
                if result.get("job_id") != str(context.job_id) or result.get("status") != "succeeded":
                    raise PlatformJobFailure("video_already_settled", "This video request already settled.")
                return {
                    "conversation_id": str(conversation.id),
                    "message_id": str(message.id),
                    "artifact": result["artifact"],
                }

            provider_config = await get_media_provider_config(db, "video")

        async def report(phase: str, percent: float | None) -> None:
            await context.report(phase, percent=percent)

        artifact = await generate_video_with_config(
            provider_config,
            filename=payload.filename,
            prompt=payload.prompt,
            report=report,
        )
        async with get_db_context() as db:
            conversation = await db.get(Conversation, payload.conversation_id)
            message = await db.get(Message, payload.message_id)
            if (
                conversation is None
                or str(conversation.user_id) != context.requested_by_user_id
                or message is None
                or message.conversation_id != conversation.id
            ):
                raise PlatformJobFailure(
                    "chat_target_not_found",
                    "The Chat message for this video no longer exists.",
                )
            attachment = await ChatAttachmentService(db).store_generated(
                conversation_id=conversation.id,
                message_id=message.id,
                filename=artifact.filename,
                content_type=artifact.content_type,
                content=artifact.content,
            )
            await record_media_usage(
                db,
                artifact,
                conversation_id=conversation.id,
                message_id=message.id,
                organization_id=context.organization_id,
                user_id=conversation.user_id,
            )
            ref = artifact_ref(attachment.artifact)
            message.token_count_input = artifact.input_tokens
            message.token_count_output = artifact.output_tokens
            await record_chat_effect(db, message, state="completed", viewer_result={
                "type": "platform_job",
                "job_id": str(context.job_id),
                "status": "succeeded",
                "kind": "video_generation",
                "conversation_id": str(conversation.id),
                "message_id": str(message.id),
                "artifact": ref.model_dump(mode="json"),
            })
            await db.commit()

        return {
            "conversation_id": str(payload.conversation_id),
            "message_id": str(payload.message_id),
            "artifact": ref.model_dump(mode="json"),
        }
    except PlatformJobFailure:
        raise
    except (MediaGenerationError, httpx.HTTPError, TypeError, ValueError) as exc:
        try:
            async with get_db_context() as db:
                conversation = await db.get(Conversation, payload.conversation_id)
                message = await db.get(Message, payload.message_id)
                if (
                    conversation is not None
                    and str(conversation.user_id) == context.requested_by_user_id
                    and message is not None
                    and message.conversation_id == conversation.id
                ):
                    await record_chat_effect(db, message, state="error", viewer_result={
                        "type": "platform_job",
                        "job_id": str(context.job_id),
                        "status": "failed",
                        "kind": "video_generation",
                        "conversation_id": str(payload.conversation_id),
                        "message_id": str(payload.message_id),
                        "error": str(exc)[:500],
                    })
        except Exception:
            logger.warning(
                "Could not project video generation failure onto its Chat message",
                extra={"platform_job_id": str(context.job_id)},
                exc_info=True,
            )
        raise PlatformJobFailure(
            "video_generation_failed",
            str(exc),
            retryable=False,
        ) from exc


VIDEO_GENERATION_DEFINITION = define_platform_job(
    VIDEO_GENERATION_JOB_TYPE, VideoGenerationPayload, run_video_generation
)


async def run_sdk_video_generation(
    context: PlatformJobContext,
    raw_payload: BaseModel,
) -> dict[str, object]:
    import httpx

    from src.core.database import get_db_context
    from src.services.artifacts import ArtifactService, artifact_ref
    from src.services.media_generation import (
        MediaGenerationError,
        generate_video_with_config,
        get_media_provider_config,
        record_media_usage,
    )

    payload = SDKVideoGenerationPayload.model_validate(raw_payload)
    try:
        async with get_db_context() as db:
            provider_config = await get_media_provider_config(db, "video")

        async def report(phase: str, percent: float | None) -> None:
            await context.report(phase, percent=percent)

        artifact = await generate_video_with_config(
            provider_config,
            filename=payload.filename,
            prompt=payload.prompt,
            report=report,
        )
        async with get_db_context() as db:
            stored = await ArtifactService(db).store_trusted_job(
                filename=artifact.filename,
                content_type=artifact.content_type,
                content=artifact.content,
                created_by_user_id=UUID(context.requested_by_user_id),
                organization_id=context.organization_id,
                workspace_id=payload.workspace_id,
                logical_path=artifact.filename,
            )
            ref = artifact_ref(stored)
            await record_media_usage(
                db,
                artifact,
                execution_id=payload.execution_id,
                organization_id=context.organization_id,
                user_id=UUID(context.requested_by_user_id),
            )
        return {"artifact": ref.model_dump(mode="json")}
    except (MediaGenerationError, httpx.HTTPError, ValueError) as exc:
        raise PlatformJobFailure(
            "video_generation_failed",
            str(exc),
            retryable=False,
        ) from exc


SDK_VIDEO_GENERATION_DEFINITION = define_platform_job(
    "sdk.video_generation", SDKVideoGenerationPayload, run_sdk_video_generation
)
