"""Authenticated resolution and admin settings for required instructions."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from src.core.auth import CurrentActiveUser
from src.core.db_deps import DbSession
from src.models.contracts.required_instructions import (
    RequiredInstructionsResponse,
    RequiredInstructionsSettings,
)
from src.services.memory import MemoryService
from src.services.memory_access import is_direct_memory_user, private_chat_memory_run
from src.services.required_instructions import RequiredInstructionsService
from src.services.authorization.enforce import load_caller, require_operation, org_target
from src.services.authorization.evaluator import GLOBAL

router = APIRouter(prefix="/api/required-instructions", tags=["Required Instructions"])
admin_router = APIRouter(
    prefix="/api/admin/required-instructions",
    tags=["Required Instructions"],
)


def _service(db: DbSession, organization_id: UUID | None) -> RequiredInstructionsService:
    return RequiredInstructionsService(db, organization_id=organization_id)


async def _require_organization(
    service: RequiredInstructionsService,
    organization_id: UUID,
) -> None:
    if not await service.organization_exists(organization_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )


@router.get("", response_model=RequiredInstructionsResponse)
async def get_required_instructions(
    db: DbSession,
    current_user: CurrentActiveUser,
) -> RequiredInstructionsResponse:
    memory_settings = await MemoryService(
        db,
        user_id=current_user.user_id,
        organization_id=current_user.organization_id,
    ).settings()
    private_audience = is_direct_memory_user(current_user) or (
        await private_chat_memory_run(db, await load_caller(db, current_user)) is not None
    )
    instructions = await _service(db, current_user.organization_id).resolved(
        memory_enabled=private_audience and memory_settings["effective_enabled"]
    )
    return RequiredInstructionsResponse(instructions=instructions)


@admin_router.get("", response_model=RequiredInstructionsSettings)
async def get_global_required_instructions(
    db: DbSession,
    current_user: CurrentActiveUser,
) -> RequiredInstructionsSettings:
    require_operation(
        await load_caller(db, current_user), "GET /api/admin/required-instructions", GLOBAL
    )
    instructions = await _service(db, current_user.organization_id).configured(None)
    return RequiredInstructionsSettings(instructions=instructions)


@admin_router.put("", response_model=RequiredInstructionsSettings)
async def update_global_required_instructions(
    request: RequiredInstructionsSettings,
    db: DbSession,
    current_user: CurrentActiveUser,
) -> RequiredInstructionsSettings:
    require_operation(
        await load_caller(db, current_user), "PUT /api/admin/required-instructions", GLOBAL
    )
    instructions = await _service(db, current_user.organization_id).set_configured(
        request.instructions,
        organization_id=None,
        updated_by=current_user.email,
    )
    await db.commit()
    return RequiredInstructionsSettings(instructions=instructions)


@admin_router.get(
    "/organizations/{organization_id}",
    response_model=RequiredInstructionsSettings,
)
async def get_organization_required_instructions(
    organization_id: UUID,
    db: DbSession,
    current_user: CurrentActiveUser,
) -> RequiredInstructionsSettings:
    require_operation(
        await load_caller(db, current_user),
        "GET /api/admin/required-instructions/organizations/{organization_id}",
        org_target(organization_id),
    )
    service = _service(db, current_user.organization_id)
    await _require_organization(service, organization_id)
    instructions = await service.configured(organization_id)
    return RequiredInstructionsSettings(instructions=instructions)


@admin_router.put(
    "/organizations/{organization_id}",
    response_model=RequiredInstructionsSettings,
)
async def update_organization_required_instructions(
    organization_id: UUID,
    request: RequiredInstructionsSettings,
    db: DbSession,
    current_user: CurrentActiveUser,
) -> RequiredInstructionsSettings:
    require_operation(
        await load_caller(db, current_user),
        "PUT /api/admin/required-instructions/organizations/{organization_id}",
        org_target(organization_id),
    )
    service = _service(db, current_user.organization_id)
    await _require_organization(service, organization_id)
    instructions = await service.set_configured(
        request.instructions,
        organization_id=organization_id,
        updated_by=current_user.email,
    )
    await db.commit()
    return RequiredInstructionsSettings(instructions=instructions)
