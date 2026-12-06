"""Manage outbound workload identity profiles with a dedicated platform permission."""

from dataclasses import asdict
from uuid import uuid4

from fastapi import APIRouter, HTTPException

from shared.oauth_assertion_sources import (
    AssertionConfigurationError,
    discover_mounted_assertions,
    is_mounted_assertion,
    parse_assertion_source,
)
from src.core.auth import CurrentActiveUser
from src.core.db_deps import DbSession
from src.models.contracts.workload_identities import (
    MountedWorkloadIdentity,
    WorkloadIdentityCreate,
    WorkloadIdentityPublic,
)
from src.models.orm.config import SystemConfig
from src.services.audit import emit_audit
from src.services.authorization.enforce import authorize_operation
from src.services.authorization.evaluator import GLOBAL
from src.services.oauth_assertion_bindings import IDENTITY_CATEGORY, identity_rows

router = APIRouter(prefix="/api/admin/workload-identities", tags=["Workload Identities"])


@router.get("")
async def list_workload_identities(
    db: DbSession, user: CurrentActiveUser,
) -> list[WorkloadIdentityPublic]:
    await authorize_operation(db, user, "GET /api/admin/workload-identities", GLOBAL)
    return [
        WorkloadIdentityPublic.model_validate(row.value_json)
        for row in await identity_rows(db)
    ]


@router.get("/discover")
async def discover_workload_identities(
    db: DbSession, user: CurrentActiveUser,
) -> list[MountedWorkloadIdentity]:
    await authorize_operation(db, user, "GET /api/admin/workload-identities/discover", GLOBAL)
    return [MountedWorkloadIdentity(**asdict(candidate)) for candidate in discover_mounted_assertions()]


@router.post("", status_code=201)
async def create_workload_identity(
    request: WorkloadIdentityCreate, db: DbSession, user: CurrentActiveUser,
) -> WorkloadIdentityPublic:
    await authorize_operation(db, user, "POST /api/admin/workload-identities", GLOBAL)
    if any(
        (target.kind == "integration") != (target.organization_id == "GLOBAL")
        for target in request.allowed_targets
    ):
        raise HTTPException(
            status_code=422,
            detail="Choose Global for integrations or an organization for MCP connections.",
        )
    identity_id = uuid4()
    profile = WorkloadIdentityPublic(id=f"source-{identity_id.hex}", **request.model_dump())
    payload = profile.model_dump(mode="json")
    try:
        parse_assertion_source(payload)
    except AssertionConfigurationError as exc:
        raise HTTPException(
            status_code=422,
            detail="Check the HTTPS endpoints, scopes, and eligible connection targets.",
        ) from exc
    if not is_mounted_assertion(profile.file):
        raise HTTPException(status_code=422, detail="Choose an available JWT from the API mount.")

    db.add(SystemConfig(
        id=identity_id,
        category=IDENTITY_CATEGORY,
        key=profile.id,
        value_json=payload,
        created_by=user.email,
        updated_by=user.email,
    ))
    await emit_audit(
        db, "workload_identity.create", resource_type="workload_identity", resource_id=identity_id,
        details={
            "name": profile.name,
            "token_endpoint": profile.token_endpoint.partition("?")[0],
            "resource_url": profile.resource_url.partition("?")[0] if profile.resource_url else None,
            "allowed_targets": payload["allowed_targets"],
        },
    )
    await db.commit()
    return profile
