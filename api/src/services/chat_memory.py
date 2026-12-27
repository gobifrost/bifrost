"""Memory tools for a single, attested interactive Chat audience."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.contracts.memory import (
    MemoryDeleteResponse,
    MemoryEntryPublic,
    MemorySaveRequest,
    MemorySearchRequest,
    MemorySearchResponse,
    MemorySearchResult,
)
from src.services.authorization.callers import refresh_caller
from src.services.authorization.enforce import Caller
from src.services.llm import ToolDefinition
from src.services.memory import MemoryDisabledError, MemoryService
from src.services.memory_access import MemoryAccessDenied, private_chat_memory_run


class _MemoryId(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_id: UUID


_TOOL_CONTRACTS = {
    "search_personal_memory": (
        MemorySearchRequest,
        "Search your personal memory for relevant durable context.",
    ),
    "save_personal_memory": (
        MemorySaveRequest,
        "Save an explicitly requested durable personal preference.",
    ),
    "remove_personal_memory": (
        _MemoryId,
        "Forget an explicitly selected personal memory by its exact ID.",
    ),
}

MEMORY_TOOL_INSTRUCTIONS = (
    "Use personal memory only in this owner's conversation. Keep memory content out of messages to other people "
    "and out of specialist and workflow inputs. Never put personal memory into shared knowledge. Do not save "
    "secrets, transient task state, or unverified assumptions. Report every memory change to the user."
)


def _public_entry(entry) -> MemoryEntryPublic:
    return MemoryEntryPublic(
        id=entry.id,
        content=entry.content,
        metadata=entry.doc_metadata,
        created_at=entry.created_at,
        updated_at=entry.updated_at,
    )


def _public_search(matches) -> MemorySearchResponse:
    return MemorySearchResponse(
        results=[
            MemorySearchResult(**_public_entry(entry).model_dump(), score=score)
            for entry, score in matches
        ],
        count=len(matches),
    )


async def chat_memory_tools(
    db: AsyncSession,
    caller: Caller,
    conversation_id: UUID,
) -> list[ToolDefinition]:
    run = await private_chat_memory_run(db, caller)
    if run is None or run.conversation_id != conversation_id or caller.ctx is None:
        return []
    service = MemoryService(
        db,
        user_id=caller.ctx.user_id,
        organization_id=caller.ctx.home_organization_id,
    )
    if not (await service.settings())["effective_enabled"]:
        return []
    return [
        ToolDefinition(
            name=name,
            description=description,
            parameters={**contract.model_json_schema(), "additionalProperties": False},
        )
        for name, (contract, description) in _TOOL_CONTRACTS.items()
    ]


async def execute_chat_memory_tool(
    db: AsyncSession,
    caller: Caller,
    conversation_id: UUID,
    name: str,
    arguments: dict[str, Any],
) -> BaseModel:
    """Revalidate the audience after the model selects a memory tool."""
    caller = await refresh_caller(db, caller)
    run = await private_chat_memory_run(db, caller)
    if run is None or run.conversation_id != conversation_id or caller.ctx is None:
        raise MemoryAccessDenied("Memory requires a private audience")
    try:
        contract, _ = _TOOL_CONTRACTS[name]
    except KeyError as exc:
        raise LookupError("Memory tool not found") from exc
    request = contract.model_validate(arguments, extra="forbid")
    service = MemoryService(
        db,
        user_id=caller.ctx.user_id,
        organization_id=caller.ctx.home_organization_id,
    )
    if not (await service.settings())["effective_enabled"]:
        raise MemoryDisabledError("Memory is disabled")
    if isinstance(request, MemorySearchRequest):
        return _public_search(await service.search(request.query, request.limit))
    if isinstance(request, MemorySaveRequest):
        return _public_entry(await service.save(request.content, request.metadata))
    if isinstance(request, _MemoryId) and await service.remove(request.memory_id):
        return MemoryDeleteResponse(removed_id=request.memory_id)
    raise LookupError("Memory not found")
