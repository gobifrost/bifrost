"""Instance maintenance for planned full stops."""
from uuid import UUID

from fastapi import APIRouter

from shared.models import InstanceDrainStatus
from src.core.auth import CurrentActiveUser
from src.core.db_deps import DbSession
from src.services import maintenance
from src.services.authorization.enforce import authorize_operation
from src.services.authorization.evaluator import GLOBAL

router = APIRouter(prefix="/api/platform/maintenance", tags=["Platform Admin - Maintenance"])


@router.get("/status")
async def maintenance_status(db: DbSession, user: CurrentActiveUser) -> InstanceDrainStatus:
    await authorize_operation(db, user, "GET /api/platform/maintenance/status", GLOBAL)
    return await maintenance.status(db)


@router.post("/drain")
async def maintenance_drain(db: DbSession, user: CurrentActiveUser) -> InstanceDrainStatus:
    await authorize_operation(db, user, "POST /api/platform/maintenance/drain", GLOBAL)
    return await maintenance.transition(db)


@router.post("/resume/{generation}")
async def maintenance_resume(generation: UUID, db: DbSession, user: CurrentActiveUser) -> InstanceDrainStatus:
    await authorize_operation(db, user, "POST /api/platform/maintenance/resume/{generation}", GLOBAL)
    return await maintenance.transition(db, resume=generation)
