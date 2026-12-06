"""Manage outbound workload identity profiles with a dedicated platform permission."""

from dataclasses import asdict
from uuid import uuid4

from fastapi import APIRouter, HTTPException, status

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
    WorkloadIdentityDependencies,
    WorkloadIdentityDependency,
    WorkloadIdentityCreate,
    WorkloadIdentityPublic,
    WorkloadIdentityUpdate,
)
from src.models.orm.config import SystemConfig
from src.services.audit import emit_audit
from src.services.authorization.enforce import Caller, allows_permission, authorize_operation
from src.services.authorization.evaluator import GLOBAL
from src.services.oauth_assertion_bindings import (
    IDENTITY_CATEGORY,
    IdentityDependent,
    identity_dependents,
    identity_rows,
)

router = APIRouter(prefix="/api/admin/workload-identities", tags=["Workload Identities"])


def _dependency_counts(dependents: list[IdentityDependent]) -> WorkloadIdentityDependencies:
    return WorkloadIdentityDependencies(
        integration_connections=sum(item.kind == "integration" for item in dependents),
        mcp_connections=sum(item.kind == "mcp" for item in dependents),
    )


def _dependencies_for_caller(
    caller: Caller, dependents: list[IdentityDependent],
) -> WorkloadIdentityDependencies:
    dependencies = _dependency_counts(dependents)
    links: list[WorkloadIdentityDependency] = []
    for dependent in dependents:
        if dependent.kind == "integration":
            if not allows_permission(caller, "integrations.read", dependent.organization_id):
                continue
            href = f"/integrations/{dependent.id}"
        else:
            if not allows_permission(caller, "mcp.readbasic", dependent.organization_id):
                continue
            assert dependent.server_id is not None
            href = f"/mcp-servers/{dependent.server_id}/connections/{dependent.id}/edit"
        links.append(WorkloadIdentityDependency(
            kind=dependent.kind, id=dependent.id, name=dependent.name, href=href,
        ))
    dependencies.links = sorted(links, key=lambda link: (link.kind, link.name.casefold(), str(link.id)))
    return dependencies


def _validate_allowed_targets(profile: WorkloadIdentityPublic) -> None:
    if any(
        (target.kind == "integration") != (target.organization_id == "GLOBAL")
        for target in profile.allowed_targets
    ):
        raise HTTPException(
            status_code=422,
            detail="Choose Global for integrations or an organization for MCP connections.",
        )


def _validate_profile(profile: WorkloadIdentityPublic, *, verify_mounted_file: bool = True) -> None:
    _validate_allowed_targets(profile)
    try:
        parse_assertion_source(profile.model_dump(mode="json", exclude={"dependencies"}))
    except AssertionConfigurationError as exc:
        raise HTTPException(
            status_code=422,
            detail="Check the HTTPS endpoints, scopes, and eligible connection targets.",
        ) from exc
    if verify_mounted_file and not is_mounted_assertion(profile.file):
        raise HTTPException(status_code=422, detail="Choose an available JWT from the API mount.")


def _dependency_conflict(action: str, dependencies: WorkloadIdentityDependencies) -> HTTPException:
    parts = []
    if dependencies.integration_connections:
        parts.append(f"{dependencies.integration_connections} integration connection(s)")
    if dependencies.mcp_connections:
        parts.append(f"{dependencies.mcp_connections} MCP connection(s)")
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=f"Cannot {action} workload identity while it is used by {' and '.join(parts)}.",
    )


async def _identity_or_404(db: DbSession, source_id: str, *, for_update: bool = False) -> SystemConfig:
    rows = await identity_rows(db, source_id, for_update=for_update)
    if not rows:
        raise HTTPException(status_code=404, detail="Workload identity not found.")
    return rows[0]


@router.get("")
async def list_workload_identities(
    db: DbSession, user: CurrentActiveUser,
) -> list[WorkloadIdentityPublic]:
    caller = await authorize_operation(db, user, "GET /api/admin/workload-identities", GLOBAL)
    rows = await identity_rows(db)
    dependents_by_source = await identity_dependents(db, [row.key for row in rows])
    return [WorkloadIdentityPublic.model_validate({
        **(row.value_json or {}),
        "dependencies": _dependencies_for_caller(caller, dependents_by_source[row.key]),
    }) for row in rows]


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
    identity_id = uuid4()
    profile = WorkloadIdentityPublic(id=f"source-{identity_id.hex}", **request.model_dump())
    _validate_profile(profile)
    payload = profile.model_dump(mode="json", exclude={"dependencies"})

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


@router.patch("/{source_id}")
async def update_workload_identity(
    source_id: str,
    request: WorkloadIdentityUpdate,
    db: DbSession,
    user: CurrentActiveUser,
) -> WorkloadIdentityPublic:
    """Rename a bound identity or edit every field before it is in use."""
    caller = await authorize_operation(
        db, user, "PATCH /api/admin/workload-identities/{source_id}", GLOBAL,
    )
    changes = request.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="Provide at least one identity field to update.")
    row = await _identity_or_404(db, source_id, for_update=True)
    current = WorkloadIdentityPublic.model_validate(row.value_json)
    dependents = (await identity_dependents(db, [source_id]))[source_id]
    dependencies = _dependency_counts(dependents)
    changed_non_name = [
        field for field, value in changes.items()
        if field != "name" and value != getattr(current, field)
    ]
    if changed_non_name and (dependencies.integration_connections or dependencies.mcp_connections):
        raise _dependency_conflict("update", dependencies)
    payload = current.model_dump(mode="json", exclude={"id", "dependencies"})
    payload.update(changes)
    profile = WorkloadIdentityPublic(id=source_id, **payload)
    _validate_profile(profile, verify_mounted_file="file" in changed_non_name)
    row.value_json = profile.model_dump(mode="json", exclude={"dependencies"})
    row.updated_by = user.email
    await emit_audit(
        db, "workload_identity.update", resource_type="workload_identity", resource_id=row.id,
        details={"name": profile.name, "changed_fields": sorted(changes)},
    )
    await db.commit()
    profile.dependencies = _dependencies_for_caller(caller, dependents)
    return profile


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_workload_identity(
    source_id: str, db: DbSession, user: CurrentActiveUser,
) -> None:
    """Delete an identity only after every connection has been unbound."""
    await authorize_operation(db, user, "DELETE /api/admin/workload-identities/{source_id}", GLOBAL)
    row = await _identity_or_404(db, source_id, for_update=True)
    dependencies = _dependency_counts((await identity_dependents(db, [source_id]))[source_id])
    if dependencies.integration_connections or dependencies.mcp_connections:
        raise _dependency_conflict("delete", dependencies)
    profile = WorkloadIdentityPublic.model_validate(row.value_json)
    await db.delete(row)
    await emit_audit(
        db, "workload_identity.delete", resource_type="workload_identity", resource_id=row.id,
        details={"name": profile.name},
    )
    await db.commit()
