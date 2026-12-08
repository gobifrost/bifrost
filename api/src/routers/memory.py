"""Personal memory settings and personal and organization entry endpoints."""

from typing import Annotated, Never
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, status

from src.core.auth import CurrentActiveUser
from src.core.db_deps import DbSession
from src.models.contracts.memory import (
    MemoryDeleteResponse,
    MemoryEntryList,
    MemoryEntryPublic,
    MemoryPlatformSettings,
    MemoryPlatformSettingsUpdate,
    MemorySaveRequest,
    MemorySearchRequest,
    MemorySearchResponse,
    MemoryUserSettings,
    MemoryUserSettingsUpdate,
    SharedMemoryCorrectionRequest,
    SharedMemorySaveRequest,
    SharedMemorySearchRequest,
)
from src.services.memory import (
    MemoryConfigurationError,
    MemoryDisabledError,
    MemoryService,
    public_entry,
    public_search,
)
from src.models.orm import Organization
from src.services.authorization.enforce import authorize_operation, load_caller, org_target, require_operation
from src.services.memory_access import (
    MemoryAccessDenied,
    is_direct_memory_user,
    private_chat_memory_run,
    require_memory_organization,
)
from src.services.authorization.evaluator import GLOBAL

router = APIRouter(prefix="/api/memory", tags=["Memory"])
admin_router = APIRouter(
    prefix="/api/admin/memory",
    tags=["Memory"],
)


def _service(db: DbSession, user: CurrentActiveUser) -> MemoryService:
    return MemoryService(
        db,
        user_id=user.user_id,
        organization_id=user.organization_id,
    )


async def _personal_entries(db: DbSession, user: CurrentActiveUser) -> MemoryService:
    if is_direct_memory_user(user):
        return _service(db, user)
    caller = await load_caller(db, user)
    run = await private_chat_memory_run(db, caller)
    if run is None or caller.ctx is None:
        raise HTTPException(status_code=403, detail="Memory requires a private audience")
    service = MemoryService(db, user_id=caller.ctx.user_id, organization_id=caller.ctx.home_organization_id)
    if not (await service.settings())["effective_enabled"]:
        raise HTTPException(status_code=409, detail="Memory is disabled")
    return service


async def _shared_entries(
    organization_id: UUID, db: DbSession, user: CurrentActiveUser, request: Request,
) -> MemoryService:
    if not is_direct_memory_user(user):
        raise HTTPException(status_code=403, detail="Shared memory requires a direct user credential")
    caller = await authorize_operation(
        db, user, f"{request.method} {request.scope['route'].path}", org_target(organization_id),
    )
    try:
        require_memory_organization(caller, organization_id, run=None)
    except MemoryAccessDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if await db.get(Organization, organization_id) is None:
        raise HTTPException(status_code=404, detail="Organization not found")
    return MemoryService(db, user_id=user.user_id, organization_id=organization_id, shared=True)


PersonalMemory = Annotated[MemoryService, Depends(_personal_entries)]
SharedMemory = Annotated[MemoryService, Depends(_shared_entries)]


def _raise_memory_error(exc: Exception) -> Never:
    if isinstance(exc, MemoryDisabledError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if isinstance(exc, MemoryConfigurationError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    raise exc


@admin_router.get("/settings", response_model=MemoryPlatformSettings)
async def get_platform_memory_settings(
    db: DbSession,
    current_user: CurrentActiveUser,
) -> MemoryPlatformSettings:
    require_operation(
        await load_caller(db, current_user), "GET /api/admin/memory/settings", GLOBAL
    )
    return MemoryPlatformSettings(enabled=await _service(db, current_user).platform_enabled())


@admin_router.put("/settings", response_model=MemoryPlatformSettings)
async def update_platform_memory_settings(
    request: MemoryPlatformSettingsUpdate,
    db: DbSession,
    current_user: CurrentActiveUser,
) -> MemoryPlatformSettings:
    require_operation(
        await load_caller(db, current_user), "PUT /api/admin/memory/settings", GLOBAL
    )
    service = _service(db, current_user)
    await service.set_platform_enabled(request.enabled, updated_by=current_user.email)
    await db.commit()
    return MemoryPlatformSettings(enabled=request.enabled)


@router.get("/settings", response_model=MemoryUserSettings)
async def get_user_memory_settings(
    db: DbSession,
    current_user: CurrentActiveUser,
) -> MemoryUserSettings:
    return MemoryUserSettings(**await _service(db, current_user).settings())


@router.put("/settings", response_model=MemoryUserSettings)
async def update_user_memory_settings(
    request: MemoryUserSettingsUpdate,
    db: DbSession,
    current_user: CurrentActiveUser,
) -> MemoryUserSettings:
    if not is_direct_memory_user(current_user):
        raise HTTPException(status_code=403, detail="Memory settings require a direct user credential")
    service = _service(db, current_user)
    try:
        await service.set_user_enabled(request.enabled)
    except Exception as exc:
        _raise_memory_error(exc)
    await db.commit()
    return MemoryUserSettings(**await service.settings())


@router.get("", response_model=MemoryEntryList)
async def list_memories(service: PersonalMemory) -> MemoryEntryList:
    entries = await service.list_entries()
    return MemoryEntryList(entries=[public_entry(entry) for entry in entries], count=len(entries))


@router.post("", response_model=MemoryEntryPublic, status_code=status.HTTP_201_CREATED)
async def save_memory(
    request: MemorySaveRequest, db: DbSession, service: PersonalMemory,
) -> MemoryEntryPublic:
    try:
        entry = await service.save(request.content, request.metadata)
    except Exception as exc:
        _raise_memory_error(exc)
    await db.commit()
    return public_entry(entry)


@router.post("/search", response_model=MemorySearchResponse)
async def search_memory(request: MemorySearchRequest, service: PersonalMemory) -> MemorySearchResponse:
    try:
        return public_search(await service.search(request.query, request.limit))
    except Exception as exc:
        _raise_memory_error(exc)


@router.delete("/{memory_id}", response_model=MemoryDeleteResponse)
async def remove_memory(
    memory_id: UUID, db: DbSession, service: PersonalMemory,
) -> MemoryDeleteResponse:
    return await _remove_memory(memory_id, db, service)


@router.get("/organizations/{organization_id}", response_model=MemoryEntryList)
async def list_shared_memories(service: SharedMemory) -> MemoryEntryList:
    entries = await service.list_entries()
    return MemoryEntryList(entries=[public_entry(entry) for entry in entries], count=len(entries))


@router.post(
    "/organizations/{organization_id}", response_model=MemoryEntryPublic, status_code=status.HTTP_201_CREATED,
)
async def save_shared_memory(
    request: SharedMemorySaveRequest, db: DbSession, service: SharedMemory,
) -> MemoryEntryPublic:
    try:
        entry = await service.save(request.content, request.metadata, subject=request.subject)
    except Exception as exc:
        _raise_memory_error(exc)
    await db.commit()
    return public_entry(entry)


@router.post("/organizations/{organization_id}/search", response_model=MemorySearchResponse)
async def search_shared_memory(
    request: SharedMemorySearchRequest, service: SharedMemory,
) -> MemorySearchResponse:
    try:
        return public_search(await service.search(request.query, request.limit, subject=request.subject))
    except Exception as exc:
        _raise_memory_error(exc)


@router.patch("/organizations/{organization_id}/{memory_id}", response_model=MemoryEntryPublic)
async def correct_shared_memory(
    memory_id: UUID, request: SharedMemoryCorrectionRequest, db: DbSession, service: SharedMemory,
) -> MemoryEntryPublic:
    try:
        entry = await service.correct(memory_id, request.content)
    except Exception as exc:
        _raise_memory_error(exc)
    if entry is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    await db.commit()
    return public_entry(entry)


@router.delete("/organizations/{organization_id}/{memory_id}", response_model=MemoryDeleteResponse)
async def remove_shared_memory(
    memory_id: UUID, db: DbSession, service: SharedMemory,
) -> MemoryDeleteResponse:
    return await _remove_memory(memory_id, db, service)


async def _remove_memory(
    memory_id: UUID, db: DbSession, service: MemoryService,
) -> MemoryDeleteResponse:
    if not await service.remove(memory_id):
        raise HTTPException(status_code=404, detail="Memory not found")
    await db.commit()
    return MemoryDeleteResponse(removed_id=memory_id)
