"""Memory tools for owner-only Chat turns, including agentless turns."""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.contracts.memory import (
    MemoryDeleteResponse,
    MemorySaveRequest,
    MemorySearchRequest,
    SharedMemoryCorrectionRequest,
    SharedMemorySaveRequest,
    SharedMemorySearchRequest,
)
from src.services.authorization.callers import refresh_caller
from src.services.authorization.enforce import (
    Caller,
    allows_permission,
    require_named_permission,
)
from src.services.llm import ToolDefinition
from src.services.memory import (
    MemoryDisabledError,
    MemoryService,
    public_entry,
    public_search,
)
from src.services.memory_access import (
    MEMORY_READ,
    MEMORY_WRITE,
    MemoryAccessDenied,
    private_chat_memory_run,
    require_memory_organization,
)


class _MemoryId(BaseModel):
    memory_id: UUID


class _OrganizationTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")
    organization_id: UUID


class _SharedSearch(_OrganizationTarget, SharedMemorySearchRequest):
    pass


class _SharedSave(_OrganizationTarget, SharedMemorySaveRequest):
    pass


class _SharedCorrect(_OrganizationTarget, _MemoryId, SharedMemoryCorrectionRequest):
    pass


class _SharedRemove(_OrganizationTarget, _MemoryId):
    pass


_TOOL_CONTRACTS = {
    "search_personal_memory": (
        MemorySearchRequest,
        None,
        "Search your personal memory for relevant durable context.",
    ),
    "save_personal_memory": (
        MemorySaveRequest,
        None,
        "Save an explicitly requested durable personal preference.",
    ),
    "remove_personal_memory": (
        _MemoryId,
        None,
        "Forget an explicitly selected personal memory by its exact ID.",
    ),
    "search_shared_memory": (
        _SharedSearch,
        MEMORY_READ,
        "Search memory in the active organization for an exact subject. Use a known subject ID.",
    ),
    "save_shared_memory": (
        _SharedSave,
        MEMORY_WRITE,
        "Save a durable instruction only when the user explicitly requests sharing it in this organization and names its subject.",
    ),
    "correct_shared_memory": (
        _SharedCorrect,
        MEMORY_WRITE,
        "Correct a shared memory by exact ID when the user explicitly requests the change in this organization.",
    ),
    "remove_shared_memory": (
        _SharedRemove,
        MEMORY_WRITE,
        "Remove a shared memory by exact ID when the user explicitly requests removal in this organization.",
    ),
}

MEMORY_TOOL_INSTRUCTIONS = (
    "Use personal memory only in this owner's conversation. Keep memory content out of messages to other people "
    "and out of specialist and workflow inputs. Never copy a personal memory into shared memory. "
    "Ask which store and subject the user means when a write target is unclear. "
    "Do not save secrets, transient task state, or unverified assumptions. Report every memory change to the user."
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
        db, user_id=caller.ctx.user_id, organization_id=caller.ctx.home_organization_id
    )
    if not (await service.settings())["effective_enabled"]:
        return []
    tools: list[ToolDefinition] = []
    for name, (contract, permission, description) in _TOOL_CONTRACTS.items():
        if permission is not None and (
            run.org_id is None or not allows_permission(caller, permission, run.org_id)
        ):
            continue
        parameters = contract.model_json_schema()
        parameters["additionalProperties"] = False
        if permission is not None:
            parameters["properties"]["organization_id"]["enum"] = [str(run.org_id)]
        tools.append(
            ToolDefinition(name=name, description=description, parameters=parameters)
        )
    return tools


async def execute_chat_memory_tool(
    db: AsyncSession,
    caller: Caller,
    conversation_id: UUID,
    name: str,
    arguments: dict[str, Any],
) -> BaseModel:
    caller = await refresh_caller(db, caller)
    run = await private_chat_memory_run(db, caller)
    if run is None or run.conversation_id != conversation_id or caller.ctx is None:
        raise MemoryAccessDenied("Memory requires a private audience")
    contract, permission, _ = _TOOL_CONTRACTS[name]
    request = contract.model_validate(arguments, extra="forbid")
    source = {"surface": "chat", "run_id": str(run.id)}
    if isinstance(request, _OrganizationTarget):
        assert permission is not None
        require_memory_organization(caller, request.organization_id, run=run)
        require_named_permission(caller, permission, request.organization_id)
        service = MemoryService(
            db,
            user_id=caller.ctx.user_id,
            organization_id=request.organization_id,
            shared=True,
            source=source,
        )
    else:
        service = MemoryService(
            db,
            user_id=caller.ctx.user_id,
            organization_id=caller.ctx.home_organization_id,
        )
    if not (await service.settings())["effective_enabled"]:
        raise MemoryDisabledError("Memory is disabled")

    if isinstance(request, MemorySearchRequest):
        subject = (
            request.subject if isinstance(request, SharedMemorySearchRequest) else None
        )
        return public_search(
            await service.search(request.query, request.limit, subject=subject)
        )
    if isinstance(request, MemorySaveRequest):
        subject = (
            request.subject if isinstance(request, SharedMemorySaveRequest) else None
        )
        return public_entry(
            await service.save(request.content, request.metadata, subject=subject)
        )
    if isinstance(request, _SharedCorrect):
        entry = await service.correct(request.memory_id, request.content)
        if entry is not None:
            return public_entry(entry)
    elif isinstance(request, _MemoryId) and await service.remove(request.memory_id):
        return MemoryDeleteResponse(removed_id=request.memory_id)
    raise LookupError("Memory not found")
