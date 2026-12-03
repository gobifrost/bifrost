"""
Unified Files Router

File operations with two storage modes:
- local: Local filesystem (CWD, /tmp/bifrost/temp, /tmp/bifrost/uploads)
- cloud: S3 storage (default)

Auth: named workspace permissions and scoped file policy management.
"""

import asyncio
import base64
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.auth import Context, CurrentActiveUser
from src.core.principal import UserPrincipal
from src.models.contracts.files import (
    FilePullRequest,
    FilePullResponse,
    WatchSessionRequest,
)
from src.models.contracts.policies import FileAction
from src.models.contracts.policies import FilePolicies
from src.core.database import get_db
from src.jobs.platform.file_move import MAX_FILE_MOVE_ITEMS, MAX_FILE_MOVE_PATH_CHARS
from src.models.contracts.platform_jobs import PlatformJobAccepted
from src.models import (
    AffectedEntity,
    AvailableReplacement,
    FileContentRequest,
    FileContentResponse,
    FileConflictResponse,
    FileDiagnostic,
    FileMetadata,
    FileType,
    FileStatResponse,
    PendingDeactivation,
    SearchRequest,
    SearchResponse,
    WorkflowIdConflict,
)
from shared.file_access import (
    FileCaller,
    FileServiceError,
    authorize_file_policy as _authorize_file_policy,
    content_version,
    ctx_solution_id as _ctx_solution_id,
    deny_file_policy as _deny_file_policy,
    file_org_id as _file_org_id,
    filter_listed_paths as _filter_listed_paths,
    install_org_id as _install_org_id,
    lock_file_mutation as _lock_file_mutation,
    require_declared_solution_file_location as _require_declared_solution_file_location,
    require_file_policy as _require_file_policy,
    resolve_effective_scope as _resolve_effective_scope,
    tiers_for_backend_mode as _tiers_for_backend_mode,
)
from src.services.operation_catalog import operation_route
from src.services.authorization.enforce import Caller, load_caller, require_permission, require_operation, authorize_operation, org_target, GLOBAL, allows_permission, user_reach

# Watch session TTL — must be > CLI heartbeat interval (WATCH_HEARTBEAT_SECONDS in bifrost.cli)
WATCH_SESSION_TTL_SECONDS = 120

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/files", tags=["Files"])


# =============================================================================
# Request Models with Mode Parameter
# =============================================================================

Mode = Literal["local", "cloud"]

# Location is now a free string; managed-vs-freeform validation lives in
# `shared.file_paths.validate_location_name` and is applied by the resolver.
FILE_LOCATION_DESCRIPTION = (
    "Storage location. Special values: workspace (default), temp, uploads. "
    "Custom names like reports are accepted; internal prefixes _repo, _tmp, "
    "and _apps are blocked."
)


class FileReadRequest(BaseModel):
    """Request to read a file."""
    path: str = Field(..., description="File path relative to location root")
    location: str = Field(default="workspace", description=FILE_LOCATION_DESCRIPTION)
    scope: str | None = Field(default=None, description="Org scope. Required for non-workspace, non-uploads locations.")
    mode: Mode = Field(default="cloud", description="Storage mode: local or cloud")
    binary: bool = Field(default=False, description="If true, return base64-encoded content")


class FileWriteRequest(BaseModel):
    """Request to write a file."""
    path: str = Field(..., description="File path relative to location root")
    content: str = Field(..., description="File content (text or base64 for binary)")
    location: str = Field(default="workspace", description=FILE_LOCATION_DESCRIPTION)
    scope: str | None = Field(default=None, description="Org scope. Required for non-workspace, non-uploads locations.")
    mode: Mode = Field(default="cloud", description="Storage mode: local or cloud")
    binary: bool = Field(default=False, description="If true, content is base64-encoded")
    expected_version: str | None = Field(
        default=None,
        description="Write only when the current content has this version",
    )
    create_only: bool = Field(
        default=False,
        description="Create the file only when the path does not already exist",
    )


class FileDeleteRequest(BaseModel):
    """Request to delete a file."""
    path: str = Field(..., description="File path relative to location root")
    location: str = Field(default="workspace", description=FILE_LOCATION_DESCRIPTION)
    scope: str | None = Field(default=None, description="Org scope. Required for non-workspace, non-uploads locations.")
    mode: Mode = Field(default="cloud", description="Storage mode: local or cloud")
    expected_version: str | None = Field(
        default=None,
        description="Delete only when the current content has this version",
    )


class FileMoveItem(BaseModel):
    """One file to move within the request's location."""
    source: str = Field(..., description="Current path relative to the location root")
    destination: str = Field(..., description="New path relative to the location root")


def _check_move_path_budget(paths: list[str]) -> None:
    if sum(len(path) for path in paths) > MAX_FILE_MOVE_PATH_CHARS:
        raise ValueError(
            f"source and destination paths total more than {MAX_FILE_MOVE_PATH_CHARS} characters"
        )


_ON_CONFLICT_DESCRIPTION = (
    "error: fail an item whose destination exists. rename: use the first free "
    "'name (n).ext' instead."
)


class FileMoveRequest(BaseModel):
    """Move one file within a non-workspace location (a durable platform job)."""
    source: str = Field(..., description="Current path relative to the location root")
    destination: str = Field(..., description="New path relative to the location root")
    location: str = Field(..., description=FILE_LOCATION_DESCRIPTION)
    scope: str | None = Field(default=None, description="Org scope; Solution context wins.")
    on_conflict: Literal["error", "rename"] = Field(default="error", description=_ON_CONFLICT_DESCRIPTION)

    @model_validator(mode="after")
    def _bounded_paths(self) -> "FileMoveRequest":
        _check_move_path_budget([self.source, self.destination])
        return self


class FileMoveBatchRequest(BaseModel):
    """Move up to 500 files within one non-workspace location (one platform job)."""
    items: list[FileMoveItem] = Field(..., min_length=1, max_length=MAX_FILE_MOVE_ITEMS)
    location: str = Field(..., description=FILE_LOCATION_DESCRIPTION)
    scope: str | None = Field(default=None, description="Org scope; Solution context wins.")
    on_conflict: Literal["error", "rename"] = Field(default="error", description=_ON_CONFLICT_DESCRIPTION)

    @model_validator(mode="after")
    def _bounded_paths(self) -> "FileMoveBatchRequest":
        _check_move_path_budget([p for item in self.items for p in (item.source, item.destination)])
        return self


class FileListRequest(BaseModel):
    """Request to list files."""
    directory: str = Field(default="", description="Directory path relative to location root")
    location: str = Field(default="workspace", description=FILE_LOCATION_DESCRIPTION)
    scope: str | None = Field(default=None, description="Org scope. Required for non-workspace, non-uploads locations.")
    mode: Mode = Field(default="cloud", description="Storage mode: local or cloud")
    include_metadata: bool = Field(default=False, description="If true, return ETags + last_modified per file")


class FileExistsRequest(BaseModel):
    """Request to check file existence."""
    path: str = Field(..., description="File path relative to location root")
    location: str = Field(default="workspace", description=FILE_LOCATION_DESCRIPTION)
    scope: str | None = Field(default=None, description="Org scope. Required for non-workspace, non-uploads locations.")
    mode: Mode = Field(default="cloud", description="Storage mode: local or cloud")


class FileReadResponse(BaseModel):
    """Response for file read."""
    content: str = Field(..., description="File content (text or base64)")
    binary: bool = Field(default=False, description="True if content is base64-encoded")
    version: str = Field(
        ...,
        description="Opaque version of exactly these bytes; the value files.stat reports and expected_version accepts",
    )


class FileListMetadataItem(BaseModel):
    """File metadata item with path, etag, and last_modified."""
    path: str
    etag: str
    last_modified: str  # ISO 8601
    updated_by: str | None = None


class FileListResponse(BaseModel):
    """Response for file listing."""
    files: list[str] = Field(default_factory=list, description="List of file/folder paths")
    files_metadata: list[FileListMetadataItem] = Field(default_factory=list, description="Per-file metadata (when include_metadata=true)")


class FileExistsResponse(BaseModel):
    """Response for file existence check."""
    exists: bool = Field(..., description="True if file exists")


class SignedUrlRequest(BaseModel):
    """Request to generate a presigned S3 URL."""
    path: str = Field(..., description="File path relative to location root (NOT including scope segment)")
    method: Literal["PUT", "GET"] = Field(default="PUT", description="HTTP method: PUT for upload, GET for download")
    content_type: str = Field(default="application/octet-stream", description="MIME type (only used for PUT)")
    location: str = Field(default="uploads", description="Storage location. Defaults to 'uploads' for backwards compatibility with form upload flows.")
    scope: str | None = Field(default=None, description="Org scope. Required for non-workspace, non-uploads locations.")
    expires_in: int = Field(
        default=600,
        ge=1,
        le=604800,
        description="URL expiration in seconds (maximum 7 days)",
    )


class SignedUrlResponse(BaseModel):
    """Response with presigned URL."""
    url: str = Field(..., description="Signed object storage URL")
    headers: dict[str, str] = Field(default_factory=dict, description="Required signed-request headers")
    path: str = Field(..., description="Full S3 path")
    expires_in: int = Field(default=600, description="URL expiration in seconds")


class SignedUrlBatchRequest(BaseModel):
    """Request to generate several presigned URLs."""
    requests: list[SignedUrlRequest] = Field(..., min_length=1, max_length=100)


class SignedUrlBatchResult(BaseModel):
    """Per-path presigned URL result."""
    path: str = Field(..., description="Original request path")
    resolved_path: str | None = Field(default=None, description="Resolved S3 path")
    method: Literal["PUT", "GET"]
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    expires_in: int = 600
    error: str | None = None
    status_code: int = 200


class SignedUrlBatchResponse(BaseModel):
    """Batch presigned URL response."""
    results: list[SignedUrlBatchResult]


class SignedUploadCompleteRequest(BaseModel):
    """Request to finalize metadata after a successful browser presigned PUT."""
    path: str = Field(..., description="File path relative to location root")
    content_type: str = Field(default="application/octet-stream", description="Uploaded MIME type")
    size_bytes: int | None = Field(default=None, ge=0)
    sha256: str | None = Field(default=None, min_length=64, max_length=64)
    location: str = Field(default="uploads", description=FILE_LOCATION_DESCRIPTION)
    scope: str | None = Field(default=None, description="Org scope. Required for non-workspace, non-uploads locations.")


class FileStructureRequest(BaseModel):
    """Request for the admin-only structural listing endpoint."""
    location: str | None = Field(default=None, description="Location to list; omit to discover shares")
    prefix: str = Field(default="", description="Prefix under the location")
    scope: str | None = Field(default=None, description="Org scope: None/'global' or a UUID")


class FileStructureResponse(BaseModel):
    """Structural listing result. `shares` for discover mode, `entries` for a prefix."""
    shares: list[dict] | None = None
    entries: list[dict] | None = None


class FilePolicyPublic(BaseModel):
    id: str
    organization_id: str | None = None
    location: str
    path: str
    policies: FilePolicies
    # Non-null for deploy-owned solution-tier rows (read-only via CRUD).
    solution_id: str | None = None


class FilePolicyListResponse(BaseModel):
    policies: list[FilePolicyPublic] = Field(default_factory=list)


class FilePolicySetRequest(BaseModel):
    policies: FilePolicies | list[dict]


class FilePolicyAccessTestRequest(BaseModel):
    path: str
    location: str = "workspace"
    action: FileAction
    scope: str | None = None
    user_id: str | None = None


class FilePolicyAccessTestResponse(BaseModel):
    allowed: bool
    path: str
    location: str
    action: FileAction
    matched_policy: str | None = None
    matched_rule: str | None = None
    denial_reason: str | None = None


# =============================================================================
# File Policy Helpers
# =============================================================================


# `_file_org_id`, `_storage_scope`, `_resolve_effective_scope`,
# `_ctx_solution_id`, and `_install_org_id` live in `shared.file_access`
# (imported as module aliases above) so the HTTP router and the shared SDK
# service share one implementation.


def _parse_solution_param(solution: str | None) -> UUID | None:
    """Parse the admin ``solution`` query param (an install UUID) or None.

    Used by the policy-management endpoints to address an
    install's deploy-owned solution tier explicitly (reads only — writes are
    refused as deploy-owned)."""
    if solution is None or solution == "":
        return None
    try:
        return UUID(solution)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"invalid solution id: {solution!r}",
        ) from exc


_SOLUTION_POLICY_READONLY = (
    "Solution-tier file policies are managed by deployment methods and cannot be "
    "edited directly."
)


# `_authorize_file_policy`, `_deny_file_policy`, `_require_file_policy`,
# `_require_declared_solution_file_location`, `_lock_file_mutation`,
# `_tiers_for_backend_mode`, and `_filter_listed_paths` live in
# `shared.file_access` (imported as module aliases above) so the HTTP router
# and the shared SDK service share one implementation. They raise
# `FileServiceError`; route handlers translate it to `HTTPException`.


def _policy_public(row) -> FilePolicyPublic:
    return FilePolicyPublic(
        id=str(row.id),
        organization_id=str(row.organization_id) if row.organization_id else None,
        location=row.location,
        path=row.path,
        policies=FilePolicies.model_validate(row.policies),
        solution_id=str(row.solution_id) if getattr(row, "solution_id", None) else None,
    )


def _policy_document(raw: FilePolicies | list[dict]) -> FilePolicies:
    if isinstance(raw, FilePolicies):
        return raw
    return FilePolicies.model_validate({"policies": raw})


async def _authorize_solution_policy(
    db: AsyncSession, caller: Caller, solution_id: UUID, operation: str
) -> None:
    from src.models.orm.solutions import Solution

    scope = (await db.execute(
        select(Solution.organization_id).where(Solution.id == solution_id)
    )).one_or_none()
    if scope is None or not user_reach(caller).covers(scope.organization_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Solution file context not found")
    require_operation(caller, operation, org_target(scope.organization_id))


async def _test_principal(
    ctx: Context,
    db: AsyncSession,
    user_id: str | None,
) -> UserPrincipal:
    from shared.role_cache import get_user_roles

    if not user_id:
        return ctx.user

    from src.models.orm.users import User

    target_id = UUID(user_id)
    target = (await db.execute(select(User).where(User.id == target_id))).scalar_one_or_none()
    if target is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User not found: {user_id}",
        )
    require_permission(await load_caller(db, ctx.user), "filepolicies.read", target.organization_id)
    role_ids, role_names = await get_user_roles(target.id, db)
    return UserPrincipal(
        user_id=target.id,
        email=target.email,
        organization_id=target.organization_id,
        name=target.name or "",
        is_active=target.is_active,
        is_superuser=target.is_superuser,
        is_verified=target.is_verified,
        is_external=target.is_external,
        role_ids=role_ids,
        role_names=role_names,
    )


# =============================================================================
# File Policy Admin Endpoints
# =============================================================================


@router.get("/policies", response_model=FilePolicyListResponse, **operation_route("files.policies.list"))
async def list_file_policies(
    ctx: Context,
    user: CurrentActiveUser,
    location: str | None = Query(default=None),
    scope: str | None = Query(default=None),
    organization_id: str | None = Query(default=None),
    solution: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FilePolicyListResponse:
    """List file policies for a location and optional org/solution scope.

    ``solution`` (an install UUID) lists that install's deploy-owned solution
    tier — admins may SEE these; edits stay blocked (deploy-owned)."""
    from src.services.file_policy_service import FilePolicyService

    caller = await load_caller(db, ctx.user)

    solution_id = _parse_solution_param(solution)
    if solution_id is not None:
        await _authorize_solution_policy(db, caller, solution_id, "files.policies.list")
        rows = await FilePolicyService(db).list_policies(
            organization_id=None,
            location=location,
            solution_id=solution_id,
        )
        return FilePolicyListResponse(policies=[_policy_public(row) for row in rows])

    target_scope = organization_id if organization_id is not None else scope
    try:
        org_id = await _file_org_id(ctx, location or "files", target_scope)
    except FileServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    require_operation(caller, "files.policies.list", org_target(org_id))

    rows = await FilePolicyService(db).list_policies(
        organization_id=org_id,
        location=location,
    )
    return FilePolicyListResponse(policies=[_policy_public(row) for row in rows])


@router.post("/policies/test", response_model=FilePolicyAccessTestResponse, **operation_route("files.policies.test"))
async def test_file_policy_access(
    request: FilePolicyAccessTestRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FilePolicyAccessTestResponse:
    """Evaluate effective access for a path using the real file policy service."""
    from src.services.file_policy_service import FilePolicyService

    try:
        solution_id = _ctx_solution_id(ctx, request.location)
        org_id = (
            await _install_org_id(ctx, solution_id)
            if solution_id is not None
            else await _file_org_id(ctx, request.location, request.scope)
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except FileServiceError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc

    caller = await load_caller(db, ctx.user)
    require_operation(caller, "files.policies.test", org_target(org_id))
    principal = await _test_principal(ctx, db, request.user_id)

    # Workspace uses the same named repository gate as file reads and writes.
    if request.location == "workspace":
        permission = "repository.read" if request.action in {"read", "list"} else "repository.readwrite"
        allowed = allows_permission(await load_caller(db, principal), permission, None)
        return FilePolicyAccessTestResponse(
            allowed=allowed,
            path=request.path,
            location=request.location,
            action=request.action,
            matched_policy=None,
            matched_rule=permission if allowed else None,
            denial_reason=None if allowed else "The user does not have the required workspace permission",
        )

    if not user_reach(await load_caller(db, principal)).covers(org_id):
        return FilePolicyAccessTestResponse(
            allowed=False, path=request.path, location=request.location,
            action=request.action, denial_reason="The user's access does not reach this organization",
        )

    service = FilePolicyService(db)
    matched = await service.load_policy(
        organization_id=org_id,
        solution_id=solution_id,
        location=request.location,
        path=request.path,
    )
    allowed = await service.is_allowed(
        request.action,
        organization_id=org_id,
        location=request.location,
        path=request.path,
        user=principal,
        solution_id=solution_id,
    )
    return FilePolicyAccessTestResponse(
        allowed=allowed,
        path=request.path,
        location=request.location,
        action=request.action,
        matched_policy=str(matched.id) if matched is not None else None,
        matched_rule="allowing rule" if allowed else None,
        denial_reason=None if allowed else "No matching file policy rule allowed the action",
    )


@router.post("/structure", response_model=FileStructureResponse, **operation_route("files.structure.list"))
async def list_file_structure(
    request: FileStructureRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FileStructureResponse:
    """Admin-only STRUCTURAL listing (not policy-gated): what physically exists
    in a scope, so the explorer tree never orphans a file. Excludes reserved
    workspace/temp; flags uploads read-only. Omit `location` to discover shares."""
    from src.services.file_structure_service import FileStructureService

    try:
        solution_id = _ctx_solution_id(ctx, request.location or "files")
        org_id = (
            await _install_org_id(ctx, solution_id)
            if solution_id is not None
            else await _file_org_id(ctx, request.location or "files", request.scope)
        )
    except FileServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    caller = await load_caller(db, user)
    if solution_id is not None and not user_reach(caller).covers(org_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Solution file context not found")
    require_operation(caller, "files.structure.list", org_target(org_id))
    svc = FileStructureService(db)
    if request.location is None:
        shares = await svc.list_shares(org_id=org_id, solution_id=solution_id)
        return FileStructureResponse(shares=[s.model_dump() for s in shares])
    if request.location in {"workspace", "temp"}:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Reserved location")
    try:
        entries = await svc.list_prefix(
            org_id=org_id, location=request.location, prefix=request.prefix,
            solution_id=solution_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return FileStructureResponse(entries=[e.model_dump() for e in entries])


@router.get("/policies/{policy_path:path}", response_model=FilePolicyPublic, **operation_route("files.policies.get"))
async def get_file_policy(
    policy_path: str,
    ctx: Context,
    user: CurrentActiveUser,
    location: str = Query(default="workspace"),
    scope: str | None = Query(default=None),
    solution: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FilePolicyPublic:
    """Get the exact file policy for a location/path prefix.

    ``solution`` reads the install's deploy-owned solution tier (read-only)."""
    from src.services.file_policy_service import FilePolicyService

    caller = await load_caller(db, ctx.user)

    solution_id = _parse_solution_param(solution)
    if solution_id is not None:
        await _authorize_solution_policy(db, caller, solution_id, "files.policies.get")
        row = await FilePolicyService(db).get_solution_policy_exact(
            solution_id=solution_id,
            location=location,
            path=unquote(policy_path).strip("/"),
        )
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File policy not found")
        return _policy_public(row)

    try:
        org_id = await _file_org_id(ctx, location, scope)
    except FileServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    require_operation(caller, "files.policies.get", org_target(org_id))
    row = await FilePolicyService(db).get_policy_exact(
        organization_id=org_id,
        location=location,
        path=unquote(policy_path).strip("/"),
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File policy not found")
    return _policy_public(row)


@router.put("/policies/{policy_path:path}", response_model=FilePolicyPublic, **operation_route("files.policies.set"))
async def set_file_policy(
    policy_path: str,
    request: FilePolicySetRequest,
    ctx: Context,
    user: CurrentActiveUser,
    location: str = Query(default="workspace"),
    scope: str | None = Query(default=None),
    solution: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FilePolicyPublic:
    """Create or replace the file policy for a location/path prefix.

    Solution-tier rows (``solution`` set) are deploy-owned and refused (409)."""
    from src.services.file_policy_service import FilePolicyService

    if _parse_solution_param(solution) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_SOLUTION_POLICY_READONLY,
        )

    try:
        org_id = await _file_org_id(ctx, location, scope)
    except FileServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    await authorize_operation(db, user, "files.policies.set", org_target(org_id))
    # Validate policy refs before persisting — raises 422 for unresolvable $ref names.
    parsed_doc = _policy_document(request.policies)
    from shared.policy_rules import PolicyRuleDomainMismatch, PolicyRuleNotFound, resolve_policy_refs
    from src.repositories.policy_rule import PolicyRuleRepository
    ref_repo = PolicyRuleRepository(db, org_id=org_id)
    try:
        await resolve_policy_refs(parsed_doc.model_copy(deep=True), repo=ref_repo, action_domain="file")
    except (PolicyRuleNotFound, PolicyRuleDomainMismatch) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"errors": [{"path": "$.policies", "message": str(exc)}]},
        ) from exc
    row = await FilePolicyService(db).upsert_policy(
        organization_id=org_id,
        location=location,
        path=unquote(policy_path).strip("/"),
        policies=_policy_document(request.policies),
        created_by=user.user_id,
    )
    changed_path = row.path
    await db.commit()
    from src.core.pubsub import publish_file_policy_changed

    await publish_file_policy_changed(
        location=location,
        scope=str(org_id) if org_id is not None else None,
        path=changed_path,
    )
    return _policy_public(row)


@router.delete("/policies/{policy_path:path}", status_code=status.HTTP_204_NO_CONTENT, **operation_route("files.policies.delete"))
async def delete_file_policy(
    policy_path: str,
    ctx: Context,
    user: CurrentActiveUser,
    location: str = Query(default="workspace"),
    scope: str | None = Query(default=None),
    solution: str | None = Query(default=None),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> None:
    """Delete the exact file policy for a location/path prefix.

    Solution-tier rows (``solution`` set) are deploy-owned and refused (409)."""
    from src.services.file_policy_service import FilePolicyService

    if _parse_solution_param(solution) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_SOLUTION_POLICY_READONLY,
        )

    try:
        org_id = await _file_org_id(ctx, location, scope)
    except FileServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    await authorize_operation(db, user, "files.policies.delete", org_target(org_id))
    deleted = await FilePolicyService(db).delete_policy(
        organization_id=org_id,
        location=location,
        path=unquote(policy_path).strip("/"),
    )
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File policy not found")
    await db.commit()
    from src.core.pubsub import publish_file_policy_changed

    await publish_file_policy_changed(
        location=location,
        scope=str(org_id) if org_id is not None else None,
        path=unquote(policy_path).strip("/"),
    )


async def _build_signed_url(
    request: SignedUrlRequest,
    ctx: Context,
    db: AsyncSession,
) -> SignedUrlResponse:
    """Thin adapter: DTO in, shared signed-URL service, DTO out."""
    from shared.sdk_files import sdk_signed_url

    try:
        result = await sdk_signed_url(
            FileCaller.from_context(ctx),
            path=request.path,
            location=request.location,
            scope=request.scope,
            method=request.method,
            content_type=request.content_type,
            expires_in=request.expires_in,
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
    return SignedUrlResponse(
        url=result.url,
        headers=result.headers,
        path=result.path,
        expires_in=result.expires_in,
    )


async def _record_completed_signed_upload(
    request: SignedUploadCompleteRequest,
    ctx: Context,
    db: AsyncSession,
) -> None:
    """Record file metadata and publish changes after a browser PUT succeeds."""
    from shared.file_paths import resolve_s3_key
    from src.services.file_storage import FileStorageService

    try:
        effective_scope = await _resolve_effective_scope(ctx, request.location, request.scope)
        solution_id = _ctx_solution_id(ctx, request.location)
        await _require_declared_solution_file_location(
            ctx,
            solution_id=solution_id,
            location=request.location,
        )
        await _require_file_policy(
            ctx,
            action="write",
            location=request.location,
            scope=effective_scope,
            path=request.path,
            content_type=request.content_type,
            solution_id=solution_id,
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
    try:
        s3_path = resolve_s3_key(request.location, effective_scope, request.path)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    file_storage = FileStorageService(db)
    if not await file_storage.file_exists(s3_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Uploaded object not found")

    await file_storage.record_signed_upload_metadata(
        location=request.location,
        scope=effective_scope,
        path=request.path,
        s3_path=s3_path,
        content_type=request.content_type,
        size_bytes=request.size_bytes,
        sha256=request.sha256,
        updated_by=ctx.user.email,
        user_id=str(ctx.user.user_id),
        solution_id=solution_id,
        org_id=await _install_org_id(ctx, solution_id),
    )
    await db.commit()

    from src.core.pubsub import publish_file_change

    await publish_file_change(
        location=request.location,
        scope=effective_scope,
        path=request.path,
        action="upload",
    )


# =============================================================================
# Basic CRUD Endpoints (SDK-focused)
# =============================================================================


@router.post("/read", response_model=FileReadResponse, **operation_route("workspace.files.read"))
async def read_file(
    request: FileReadRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FileReadResponse:
    """Read a file from a managed or custom location."""
    from shared.sdk_files import sdk_read_file

    try:
        result = await sdk_read_file(
            FileCaller.from_context(ctx),
            path=request.path,
            location=request.location,
            scope=request.scope,
            mode=request.mode,
            binary=request.binary,
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
    version = content_version(result.content)
    if request.binary:
        return FileReadResponse(
            content=base64.b64encode(result.content).decode(), binary=True, version=version
        )
    return FileReadResponse(content=result.content.decode("utf-8"), binary=False, version=version)


@router.post("/write", status_code=status.HTTP_204_NO_CONTENT, **operation_route("workspace.files.write"))
async def write_file(
    request: FileWriteRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> None:
    """Write a file to a managed or custom location."""
    from shared.sdk_files import sdk_write_file

    try:
        await sdk_write_file(
            FileCaller.from_context(ctx),
            path=request.path,
            content=request.content,
            binary=request.binary,
            location=request.location,
            scope=request.scope,
            mode=request.mode,
            expected_version=request.expected_version,
            create_only=request.create_only,
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e


@router.post("/delete", status_code=status.HTTP_204_NO_CONTENT, **operation_route("workspace.files.delete"))
async def delete_file(
    request: FileDeleteRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> None:
    """Delete a file from a managed or custom location."""
    from shared.sdk_files import sdk_delete_file

    try:
        await sdk_delete_file(
            FileCaller.from_context(ctx),
            path=request.path,
            location=request.location,
            scope=request.scope,
            mode=request.mode,
            expected_version=request.expected_version,
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e


async def _enqueue_file_moves(
    ctx: Context,
    response: Response,
    *,
    items: list[tuple[str, str]],
    location: str,
    scope: str | None,
    on_conflict: str,
) -> PlatformJobAccepted:
    from shared import sdk_files
    from src.services import platform_jobs

    caller = FileCaller.from_context(ctx)
    try:
        job, reused = await sdk_files.sdk_enqueue_file_moves(
            caller, items=items, location=location, scope=scope, on_conflict=on_conflict
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
    # Commit and publish before the 202: the SDK polls the job immediately.
    await platform_jobs.finalize_enqueued_platform_job(caller.db, job, log_label="File move")
    response.headers["Location"] = f"/api/platform-jobs/{job.id}"
    return PlatformJobAccepted(
        job_id=job.id,
        notification_id=job.notification_id,
        status=job.status,  # type: ignore[arg-type]
        reused=reused,
    )


@router.post(
    "/move",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    **operation_route("workspace.files.move"),
)
async def move_file(
    request: FileMoveRequest,
    ctx: Context,
    user: CurrentActiveUser,
    response: Response,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PlatformJobAccepted:
    """Move one file within a location as a durable platform job."""
    return await _enqueue_file_moves(
        ctx,
        response,
        items=[(request.source, request.destination)],
        location=request.location,
        scope=request.scope,
        on_conflict=request.on_conflict,
    )


@router.post(
    "/move-many",
    response_model=PlatformJobAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    **operation_route("workspace.files.move_many"),
)
async def move_files(
    request: FileMoveBatchRequest,
    ctx: Context,
    user: CurrentActiveUser,
    response: Response,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> PlatformJobAccepted:
    """Move up to 500 files within a location as one durable platform job."""
    return await _enqueue_file_moves(
        ctx,
        response,
        items=[(item.source, item.destination) for item in request.items],
        location=request.location,
        scope=request.scope,
        on_conflict=request.on_conflict,
    )


@router.post("/list", response_model=FileListResponse, **operation_route("workspace.files.list"))
async def list_files_simple(
    request: FileListRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FileListResponse:
    """List files in a directory (simple SDK-focused endpoint)."""
    # The workspace `include_metadata=True` branch stays in the router for
    # now; the Python SDK never requests it.
    if request.include_metadata and request.mode == "cloud" and request.location == "workspace":
        return await _list_files_workspace_metadata(request, ctx, db)
    from shared.sdk_files import sdk_list_files

    try:
        files = await sdk_list_files(
            FileCaller.from_context(ctx),
            directory=request.directory,
            location=request.location,
            scope=request.scope,
            mode=request.mode,
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
    return FileListResponse(files=files)


async def _list_files_workspace_metadata(
    request: FileListRequest,
    ctx: Context,
    db: AsyncSession,
) -> FileListResponse:
    """Workspace `include_metadata=True` listing via RepoStorage (router-only)."""
    from src.services.solution_scope import file_read_tiers

    try:
        tiers = _tiers_for_backend_mode(
            await file_read_tiers(db, ctx, request.location, request.scope),
            request.mode,
        )
        if not tiers:
            return FileListResponse(files=[])
        primary_tier = tiers[0]
        directory_allowed = await _authorize_file_policy(
            ctx,
            action="list",
            location=request.location,
            scope=primary_tier.scope,
            path=request.directory,
            solution_id=primary_tier.solution_id,
            organization_id=primary_tier.organization_id,
        )
        # Return ETags + last_modified via RepoStorage
        from src.services.repo_storage import RepoStorage

        repo = RepoStorage()
        s3_metadata = await repo.list_with_metadata(request.directory)

        # Filter out .git/ objects
        s3_metadata = {
            path: meta for path, meta in s3_metadata.items()
            if not path.startswith(".git/")
        }
        allowed_paths = set(
            await _filter_listed_paths(
                ctx,
                paths=list(s3_metadata.keys()),
                location=request.location,
                scope=primary_tier.scope,
                action="list",
                solution_id=primary_tier.solution_id,
                organization_id=primary_tier.organization_id,
            )
        )
        s3_metadata = {
            path: meta for path, meta in s3_metadata.items()
            if path in allowed_paths
        }
        if not directory_allowed and not s3_metadata:
            await _deny_file_policy(
                ctx,
                action="list",
                location=request.location,
                path=request.directory,
                scope=request.scope,
                solution_id=primary_tier.solution_id,
            )

        # Look up updated_by from file_index
        from src.models.orm.file_index import FileIndex
        fi_result = await db.execute(
            select(FileIndex.path, FileIndex.updated_by).where(
                FileIndex.path.in_(list(s3_metadata.keys()))
            )
        )
        author_lookup = {row.path: row.updated_by for row in fi_result.all()}

        return FileListResponse(
            files=sorted(s3_metadata.keys()),
            files_metadata=[
                FileListMetadataItem(
                    path=path,
                    etag=meta.version,
                    last_modified=meta.last_modified.isoformat(),
                    updated_by=author_lookup.get(path),
                )
                for path, meta in sorted(s3_metadata.items())
            ],
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@router.post("/exists", response_model=FileExistsResponse, **operation_route("workspace.files.exists"))
async def file_exists(
    request: FileExistsRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FileExistsResponse:
    """Check if a file exists."""
    from shared.sdk_files import sdk_file_exists

    try:
        exists = await sdk_file_exists(
            FileCaller.from_context(ctx),
            path=request.path,
            location=request.location,
            scope=request.scope,
            mode=request.mode,
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
    return FileExistsResponse(exists=exists)


@router.post("/stat", response_model=FileStatResponse, **operation_route("workspace.files.stat"))
async def file_stat(
    request: FileReadRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FileStatResponse:
    """Return file metadata for guarded CLI workflows."""
    from shared.sdk_files import sdk_file_stat

    try:
        return await sdk_file_stat(
            FileCaller.from_context(ctx),
            path=request.path,
            location=request.location,
            scope=request.scope,
            mode=request.mode,
        )
    except FileServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e


@router.post("/signed-url", response_model=SignedUrlResponse)
async def get_signed_url(
    request: SignedUrlRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> SignedUrlResponse:
    """Generate a presigned S3 URL for direct file upload or download.

    Path resolution goes through `shared.file_paths.resolve_s3_key`, so the
    URL targets the same key as a `files.read`/`files.write` to the same
    `(location, scope, path)`.
    """
    return await _build_signed_url(request, ctx, db)


@router.post("/complete-upload", status_code=status.HTTP_204_NO_CONTENT)
async def complete_signed_upload(
    request: SignedUploadCompleteRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> None:
    """Finalize a successful direct browser upload."""
    await _record_completed_signed_upload(request, ctx, db)


@router.post("/signed-urls", response_model=SignedUrlBatchResponse)
async def get_signed_urls(
    request: SignedUrlBatchRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> SignedUrlBatchResponse:
    """Generate presigned URLs with per-path allow/deny results."""
    results: list[SignedUrlBatchResult] = []
    for item in request.requests:
        try:
            signed = await _build_signed_url(item, ctx, db)
            results.append(
                SignedUrlBatchResult(
                    path=item.path,
                    resolved_path=signed.path,
                    method=item.method,
                    url=signed.url,
                    headers=signed.headers,
                    expires_in=signed.expires_in,
                    status_code=200,
                )
            )
        except HTTPException as exc:
            error = "forbidden" if exc.status_code == status.HTTP_403_FORBIDDEN else str(exc.detail)
            results.append(
                SignedUrlBatchResult(
                    path=item.path,
                    method=item.method,
                    error=error,
                    status_code=exc.status_code,
                )
            )
    return SignedUrlBatchResponse(results=results)


# =============================================================================
# Pull & Manifest Endpoints (CLI-focused)
# =============================================================================


@router.post("/pull", response_model=FilePullResponse, **operation_route("workspace.files.pull"))
async def pull_files(
    request: FilePullRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FilePullResponse:
    """
    Pull manifest files from server that differ from local state.

    Only returns regenerated .bifrost/*.yaml from DB state.
    Code file reconciliation is handled by git, not by this endpoint.
    """
    await authorize_operation(db, user, "workspace.files.pull", GLOBAL)
    from src.services.manifest_generator import generate_manifest
    from bifrost.manifest import serialize_manifest_dir

    manifest_files: dict[str, str] = {}
    try:
        manifest = await generate_manifest(db)
        all_manifest_files = serialize_manifest_dir(manifest)
        for filename, content in all_manifest_files.items():
            content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
            local_hash = None
            for key_candidate in [
                f".bifrost/{filename}",
                f"{request.prefix}/.bifrost/{filename}" if request.prefix else None,
                f"{request.prefix.rstrip('/')}/.bifrost/{filename}" if request.prefix else None,
            ]:
                if key_candidate and key_candidate in request.local_hashes:
                    local_hash = request.local_hashes[key_candidate]
                    break
            if local_hash != content_hash:
                manifest_files[filename] = content
    except Exception as e:
        logger.warning(f"Error generating manifest: {e}")

    return FilePullResponse(
        files={},
        deleted=[],
        manifest_files=manifest_files,
    )


@router.get("/manifest", **operation_route("workspace.files.manifest"))
async def get_manifest(
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> dict[str, str]:
    """Return regenerated manifest files from DB state."""
    await authorize_operation(db, user, "workspace.files.manifest", GLOBAL)
    from src.services.manifest_generator import generate_manifest
    from bifrost.manifest import serialize_manifest_dir

    manifest = await generate_manifest(db)
    return serialize_manifest_dir(manifest)


# =============================================================================
# Watch Session Endpoints (CLI watch mode)
# =============================================================================


@router.post("/watch", **operation_route("workspace.files.watch"))
async def manage_watch_session(
    request: WatchSessionRequest,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> dict:
    """Register, heartbeat, or deregister a CLI watch session."""
    await authorize_operation(db, user, "workspace.files.watch", GLOBAL)
    from src.core.cache.redis_client import get_shared_redis
    from src.core.pubsub import publish_file_activity

    session_id = request.session_id or "unknown"
    key = f"bifrost:watch:{user.user_id}:{request.prefix}"
    r = await get_shared_redis()

    if request.action in ("start", "heartbeat"):
        await r.setex(key, WATCH_SESSION_TTL_SECONDS, json.dumps({
            "user_id": str(user.user_id),
            "user_name": user.name or user.email or "CLI",
            "prefix": request.prefix,
            "session_id": session_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }))
        if request.action == "start":
            await publish_file_activity(
                user_id=str(user.user_id),
                user_name=user.name or user.email or "CLI",
                activity_type="watch_start",
                prefix=request.prefix,
                session_id=session_id,
            )
    elif request.action == "stop":
        await r.delete(key)
        await publish_file_activity(
            user_id=str(user.user_id),
            user_name=user.name or user.email or "CLI",
            activity_type="watch_stop",
            prefix=request.prefix,
            session_id=session_id,
        )
    return {"ok": True}


@router.get("/watchers", **operation_route("workspace.files.watchers"))
async def list_active_watchers(
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> dict:
    """List active CLI watch sessions."""
    await authorize_operation(db, user, "workspace.files.watchers", GLOBAL)
    from src.core.cache.redis_client import get_shared_redis

    r = await get_shared_redis()
    keys = [k async for k in r.scan_iter("bifrost:watch:*")]
    watchers = []
    for key in keys:
        data = await r.get(key)
        if data:
            watchers.append(json.loads(data))
    return {"watchers": watchers}


# =============================================================================
# Editor Endpoints (Cloud mode only, with rich metadata)
# These endpoints are used by the browser-based editor and maintain
# backward compatibility with /api/editor/files/* functionality.
# =============================================================================



@router.get(
    "/editor",
    response_model=list[FileMetadata],
    summary="List directory contents (editor)",
**operation_route("workspace.files.editor.list"))
async def list_files_editor(
    ctx: Context,
    user: CurrentActiveUser,
    path: str = Query(..., description="Directory path relative to workspace root"),
    recursive: bool = Query(default=False, description="If true, return all files recursively"),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> list[FileMetadata]:
    """
    List files and folders in a directory with rich metadata.

    Cloud mode only - used by browser editor.
    Lists directly from S3 via RepoStorage (source of truth).
    """
    await authorize_operation(db, user, "workspace.files.editor.list", GLOBAL)
    from src.services.repo_storage import RepoStorage

    try:
        repo = RepoStorage()

        # Normalize path: "." or "" means root
        prefix = "" if path in (".", "") else path.rstrip("/") + "/"

        if recursive:
            from src.services.editor.file_filter import is_excluded_path
            all_paths = await repo.list(prefix)
            return [
                FileMetadata(
                    path=p,
                    name=p.split("/")[-1],
                    type=FileType.FILE,
                    size=None,
                    extension=p.split(".")[-1] if "." in p.split("/")[-1] else None,
                    modified=datetime.now(timezone.utc).isoformat(),
                )
                for p in sorted(all_paths)
                if not is_excluded_path(p)
            ]

        # Non-recursive: get direct children
        child_files, child_folders = await repo.list_directory(prefix)

        files: list[FileMetadata] = []

        # Folders first
        for folder_path in child_folders:
            # SeaweedFS can briefly retain an empty CommonPrefix after deleting
            # every object under it. Treat the non-delimited object list as the
            # source of truth before showing a folder in the editor.
            if not await repo.list(folder_path):
                continue

            clean = folder_path.rstrip("/")
            files.append(FileMetadata(
                path=clean,
                name=clean.split("/")[-1],
                type=FileType.FOLDER,
                size=None,
                extension=None,
                modified=datetime.now(timezone.utc).isoformat(),
            ))

        # Then files
        for file_path in child_files:
            name = file_path.split("/")[-1]
            files.append(FileMetadata(
                path=file_path,
                name=name,
                type=FileType.FILE,
                size=None,
                extension=name.split(".")[-1] if "." in name else None,
                modified=datetime.now(timezone.utc).isoformat(),
            ))

        return files

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get(
    "/editor/content",
    response_model=FileContentResponse,
    summary="Read file content (editor)",
**operation_route("workspace.files.editor.read"))
async def get_file_content_editor(
    ctx: Context,
    user: CurrentActiveUser,
    path: str = Query(..., description="File path relative to workspace root"),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FileContentResponse:
    """
    Read file content with rich metadata.

    Cloud mode only - used by browser editor.
    """
    from src.services.file_storage import FileStorageService

    await authorize_operation(db, user, "workspace.files.editor.read", GLOBAL)
    try:
        storage = FileStorageService(db)
        content, _ = await storage.read_file(path)

        # Determine encoding
        encoding = "utf-8"
        try:
            content_str = content.decode("utf-8")
        except UnicodeDecodeError:
            encoding = "base64"
            content_str = base64.b64encode(content).decode("ascii")

        etag = hashlib.sha256(content).hexdigest()

        return FileContentResponse(
            path=path,
            content=content_str,
            encoding=encoding,
            size=len(content),
            etag=etag,
            modified=datetime.now(timezone.utc).isoformat(),
        )

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"File not found: {path}")


@router.put(
    "/editor/content",
    response_model=FileContentResponse,
    summary="Write file content (editor)",
    responses={409: {"model": FileConflictResponse, "description": "File conflict"}},
**operation_route("workspace.files.editor.write"))
async def put_file_content_editor(
    request: FileContentRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FileContentResponse:
    """
    Write file content with conflict detection.

    Cloud mode only - used by browser editor.
    """
    from src.services.file_storage import FileStorageService

    await authorize_operation(db, user, "workspace.files.editor.write", GLOBAL)
    try:
        storage = FileStorageService(db)
        await _lock_file_mutation(
            db,
            location="workspace",
            scope=None,
            path=request.path,
        )

        # Convert content to bytes
        if request.encoding == "base64":
            content = base64.b64decode(request.content)
        else:
            content = request.content.encode("utf-8")

        if request.create_only and request.expected_etag:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Create-only and expected ETag cannot be combined",
            )
        # Handle etag validation
        if request.expected_etag:
            try:
                existing_content, _ = await storage.read_file(request.path)
                existing_etag = hashlib.sha256(existing_content).hexdigest()
                if existing_etag != request.expected_etag:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={"reason": "content_changed", "message": "File has been modified"}
                    )
            except FileNotFoundError:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={"reason": "path_not_found", "message": "File was deleted"}
                )

        # Write file with deactivation protection
        updated_by = user.email if user else "system"
        try:
            write_result = await storage.write_file(
                request.path,
                content,
                updated_by,
                force_deactivation=request.force_deactivation,
                replacements=request.replacements,
                workflows_to_deactivate=request.workflows_to_deactivate,
                create_only=request.create_only,
            )
        except FileExistsError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"reason": "path_exists", "message": str(exc)},
            ) from exc

        # Check for pending deactivations - return 409 if any
        if write_result.pending_deactivations:
            pending = [
                PendingDeactivation(
                    id=pd.id,
                    name=pd.name,
                    function_name=pd.function_name,
                    path=pd.path,
                    description=pd.description,
                    decorator_type=pd.decorator_type,  # type: ignore[arg-type]
                    has_executions=pd.has_executions,
                    last_execution_at=pd.last_execution_at,
                    endpoint_enabled=pd.endpoint_enabled,
                    affected_entities=[
                        AffectedEntity(
                            entity_type=ae["entity_type"],  # type: ignore[arg-type]
                            id=ae["id"],
                            name=ae["name"],
                            reference_type=ae["reference_type"],
                        )
                        for ae in pd.affected_entities
                    ],
                )
                for pd in write_result.pending_deactivations
            ]
            replacements = [
                AvailableReplacement(
                    function_name=ar.function_name,
                    name=ar.name,
                    decorator_type=ar.decorator_type,  # type: ignore[arg-type]
                    similarity_score=ar.similarity_score,
                )
                for ar in (write_result.available_replacements or [])
            ]
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "reason": "workflows_would_deactivate",
                    "message": f"{len(pending)} workflow(s) would be deactivated",
                    "pending_deactivations": [p.model_dump() for p in pending],
                    "available_replacements": [r.model_dump() for r in replacements],
                }
            )

        etag = hashlib.sha256(write_result.final_content).hexdigest()

        if write_result.content_modified:
            response_content = write_result.final_content.decode("utf-8")
            response_encoding = "utf-8"
            response_size = len(write_result.final_content)
        else:
            response_content = request.content
            response_encoding = request.encoding
            response_size = len(content)

        # Convert conflicts to response model
        conflicts = []
        if write_result.workflow_id_conflicts:
            for c in write_result.workflow_id_conflicts:
                conflicts.append(WorkflowIdConflict(
                    name=c.name,
                    function_name=c.function_name,
                    existing_id=c.existing_id,
                    file_path=c.file_path,
                ))

        # Convert diagnostics to response model
        diagnostics = []
        if write_result.diagnostics:
            for d in write_result.diagnostics:
                diagnostics.append(FileDiagnostic(
                    severity=d.severity,  # type: ignore[arg-type]
                    message=d.message,
                    line=d.line,
                    column=d.column,
                    source=d.source,
                ))

        return FileContentResponse(
            path=request.path,
            content=response_content,
            encoding=response_encoding,
            size=response_size,
            etag=etag,
            modified=datetime.now(timezone.utc).isoformat(),
            content_modified=write_result.content_modified,
            needs_indexing=write_result.needs_indexing,
            workflow_id_conflicts=conflicts,
            diagnostics=diagnostics,
        )

    except HTTPException:
        raise
    except ValueError as e:
        error_msg = str(e)
        if error_msg.startswith("CONFLICT:"):
            parts = error_msg.split(":", 2)
            if len(parts) == 3:
                _, reason, message = parts
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={"reason": reason, "message": message}
                )
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=error_msg)


@router.post(
    "/editor/folder",
    response_model=FileMetadata,
    status_code=status.HTTP_201_CREATED,
    summary="Create folder (editor)",
**operation_route("workspace.files.editor.folder.create"))
async def create_folder_editor(
    ctx: Context,
    user: CurrentActiveUser,
    path: str = Query(..., description="Folder path relative to workspace root"),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FileMetadata:
    """
    Create a new folder.

    Cloud mode only - used by browser editor.
    """
    from src.services.file_storage import FileStorageService

    await authorize_operation(db, user, "workspace.files.editor.folder.create", GLOBAL)
    try:
        storage = FileStorageService(db)
        updated_by = user.email if user else "system"
        await storage.create_folder(path, updated_by)

        clean_path = path.rstrip("/")
        return FileMetadata(
            path=clean_path,
            name=clean_path.split("/")[-1],
            type=FileType.FOLDER,
            size=None,
            extension=None,
            modified=datetime.now(timezone.utc).isoformat(),
        )

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.delete(
    "/editor",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete file or folder (editor)",
**operation_route("workspace.files.editor.delete"))
async def delete_file_editor(
    ctx: Context,
    user: CurrentActiveUser,
    path: str = Query(..., description="File or folder path"),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> None:
    """
    Delete a file or folder recursively.

    Cloud mode only - used by browser editor.
    Uses S3 prefix listing to detect folders (no file_index markers needed).
    """
    from src.services.editor.file_filter import normalize_workspace_delete_path
    from src.services.file_storage import FileStorageService

    await authorize_operation(db, user, "workspace.files.editor.delete", GLOBAL)
    from src.services.repo_storage import RepoStorage

    try:
        target_path = normalize_workspace_delete_path(path)
        storage = FileStorageService(db)
        repo = RepoStorage()

        # Check if this is a folder by listing S3 for children
        folder_prefix = target_path + "/"
        children = await repo.list(folder_prefix)

        if children:
            # Folder delete: drain the prefix. Some S3-compatible stores can
            # report folder markers briefly after child deletion.
            for attempt in range(5):
                for child_path in sorted(set(children)):
                    if child_path.endswith("/"):
                        await repo.delete(child_path)
                    else:
                        await storage.delete_file(child_path)
                await repo.delete(target_path)
                await repo.delete(folder_prefix)

                children = await repo.list(folder_prefix)
                if not children:
                    break
                if attempt < 4:
                    await asyncio.sleep(0.1)
        else:
            # Single file delete
            await _lock_file_mutation(db, location="workspace", scope=None, path=target_path)
            await storage.delete_file(target_path)

        # File deletion also deactivates indexed entities. Commit those side
        # effects before returning so a subsequent request cannot observe the
        # deleted file's workflow, form, or agent as still active.
        await db.commit()

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Not found: {path}")


@router.post(
    "/editor/rename",
    response_model=FileMetadata,
    summary="Rename or move file/folder (editor)",
**operation_route("workspace.files.editor.rename"))
async def rename_file_editor(
    ctx: Context,
    user: CurrentActiveUser,
    old_path: str = Query(..., description="Current path"),
    new_path: str = Query(..., description="New path"),
    db: AsyncSession = Depends(get_db, scope="function"),
) -> FileMetadata:
    """
    Rename or move a file or folder.

    For platform entities (workflows, forms, apps, agents), this updates the path
    in file_index and the entity table, preserving all metadata.

    For regular files, copies content in S3 and updates file_index.

    Cloud mode only - used by browser editor.
    """
    from src.services.file_storage import FileStorageService

    await authorize_operation(db, user, "workspace.files.editor.rename", GLOBAL)
    try:
        storage = FileStorageService(db)

        for path in sorted({old_path, new_path}):
            await _lock_file_mutation(db, location="workspace", scope=None, path=path)

        # Use move_file which preserves entity associations
        await storage.move_file(old_path, new_path)
        await db.commit()
        await storage.notify_workspace_move(old_path, new_path)

        is_folder = new_path.endswith("/")
        return FileMetadata(
            path=new_path,
            name=new_path.split("/")[-1] if not is_folder else new_path.split("/")[-2],
            type=FileType.FOLDER if is_folder else FileType.FILE,
            size=None,
            extension=new_path.split(".")[-1] if "." in new_path and not is_folder else None,
            modified=datetime.now(timezone.utc).isoformat(),
        )

    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except FileNotFoundError:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Not found: {old_path}")
    except FileExistsError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/search",
    response_model=SearchResponse,
    summary="Search file contents",
**operation_route("workspace.files.search"))
async def search_file_contents(
    request: SearchRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
) -> SearchResponse:
    """Search workspace and Solution source like grep, one bounded page at a time.

    Follow ``next_cursor`` (or the ``guidance`` sentence) for more results.
    """
    await authorize_operation(db, user, "workspace.files.search", GLOBAL)
    from src.services.source_search import InvalidSearchRequest, search_source

    try:
        return await search_source(db, request)
    except InvalidSearchRequest as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
