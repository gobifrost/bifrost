"""Transport-neutral file access helpers shared by the SDK file paths.

Single implementation of the policy/scope plumbing used by the cloud-mode
SDK file paths (``files.read``/``read_bytes``, ``files.list`` without
``include_metadata``, ``files.exists``, ``files.stat``, ``files.write``,
``files.delete``, and signed-URL presigning). Both the HTTP router
(``api/src/routers/files.py``) and the shared SDK service
(``api/shared/sdk_files.py``) import from here — no duplicated policy logic.

Only transport-neutral failures are raised (:class:`FileServiceError` with
an HTTP-style status). The HTTP adapter maps them to ``HTTPException``;
worker-local calls read the same status/detail.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar, cast
from uuid import UUID

from sqlalchemy import select, text

from src.services.access_check_policies import record_file_policy
from src.services.audit import emit_file_policy_deny

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.core.principal import UserPrincipal

_USE_CONTEXT_SOLUTION_ID: Any = object()
_T = TypeVar("_T")


class FileServiceError(Exception):
    """Transport-neutral file failure with an HTTP-style status.

    Raised by this module and by ``shared.sdk_files`` so the HTTP handler
    (``HTTPException``) maps the same failure to an HTTP response; worker-local
    calls read the same status/detail.
    """

    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(detail if isinstance(detail, str) else str(detail))
        self.status_code = status_code
        self.detail = detail


@dataclass
class FileCaller:
    """Trusted caller for SDK file reads.

    Carries the full token-derived ``UserPrincipal`` (role/claim state for
    file policies), the DB session, the execution org, the Solution
    target/caller IDs, and the app ID. Built by the HTTP adapter from its
    authenticated context; engine children reach the same handler over the
    worker-local engine socket, so authority is always derived from the
    authenticated principal and never from child-supplied fields.
    """

    user: UserPrincipal
    db: AsyncSession
    org_id: UUID | None
    solution_id: str | None = None
    caller_solution_id: str | None = None
    app_id: str | None = None
    # Server-validated local-dev provenance.  Never populated from an SDK DTO.
    dev_solution_id: str | None = None

    @classmethod
    def from_context(cls, ctx: Any) -> FileCaller:
        """Build a trusted caller from an authenticated execution context."""
        return cls(
            user=ctx.user,
            db=ctx.db,
            org_id=ctx.org_id,
            solution_id=ctx.solution_id,
            caller_solution_id=getattr(ctx, "caller_solution_id", None),
            app_id=getattr(ctx, "app_id", None),
            dev_solution_id=getattr(ctx, "dev_solution_id", None),
        )


async def file_org_id(
    caller_or_ctx: Any, location: str, requested_scope: str | None
) -> UUID | None:
    """Resolve a non-workspace target through the verified caller reach."""
    if location == "workspace":
        return None
    from shared.sdk_config import ScopeResolutionError, resolve_sdk_scope
    from src.services.authorization.enforce import load_caller

    try:
        return await resolve_sdk_scope(
            requested_scope,
            caller=await load_caller(caller_or_ctx.db, caller_or_ctx.user),
        )
    except ScopeResolutionError as exc:
        raise FileServiceError(exc.status_code, exc.detail) from None


def storage_scope(org_id: UUID | None) -> str:
    """Path segment for scoped locations: org UUID, else literal ``global``."""
    return str(org_id) if org_id is not None else "global"


async def resolve_effective_scope(
    caller_or_ctx: Any, location: str, requested_scope: str | None
) -> str | None:
    """Storage-scope string with solution-context priority.

    ``solution_id`` wins over every other signal (including a superuser's
    explicit ``requested_scope``). Raises :class:`FileServiceError` 400 for
    the workspace-in-solution case.
    """
    raw_solution_id = getattr(caller_or_ctx, "solution_id", None)
    solution_id = ctx_solution_id(caller_or_ctx, location)
    if raw_solution_id is not None and solution_id is None:
        raise FileServiceError(404, "Solution file context not found")
    if solution_id is not None:
        if location == "workspace":
            raise FileServiceError(
                400, "workspace is not available in solution file context"
            )
        from src.services.authorization.enforce import load_caller, user_reach
        from src.services.solution_scope import get_active_solution

        solution = await get_active_solution(caller_or_ctx.db, solution_id)
        caller = await load_caller(caller_or_ctx.db, caller_or_ctx.user)
        if solution is None or not user_reach(caller).covers(solution.organization_id):
            # Match the normal solution resolver: foreign, inactive, and
            # unknown installs are all indistinguishable to the caller.
            raise FileServiceError(404, "Solution file context not found")
        return str(solution.id)
    return storage_scope(await file_org_id(caller_or_ctx, location, requested_scope))


def ctx_solution_id(caller_or_ctx: Any, location: str) -> UUID | None:
    """Install UUID from context. Canonical parse lives in solution_scope."""
    from src.services.solution_scope import parse_ctx_solution_id

    parsed = parse_ctx_solution_id(caller_or_ctx)
    if getattr(caller_or_ctx, "solution_id", None) and parsed is None:
        raise FileServiceError(400, "Invalid solution file context")
    return parsed


async def install_org_id(caller_or_ctx: Any, solution_id: UUID | None) -> UUID | None:
    """Resolve the persisted install organization; missing installs fail closed."""
    if solution_id is None:
        return getattr(caller_or_ctx, "org_id", None)
    from src.models.orm.solutions import Solution as SolutionORM

    db = caller_or_ctx.db
    row = (
        await db.execute(
            select(SolutionORM).where(SolutionORM.id == solution_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise FileServiceError(404, "Solution file context not found")
    return row.organization_id


_NO_POLICY_ORGANIZATION: Any = object()


async def _policy_organization_id(
    caller_or_ctx: Any,
    *,
    scope: str | None,
    solution_id: UUID | None,
    organization_id: UUID | None | object,
) -> UUID | None | object:
    """The organization whose policies govern a non-workspace file.

    Returns ``_NO_POLICY_ORGANIZATION`` when no scope names one; such files
    are denied.
    """
    if organization_id is not _USE_CONTEXT_SOLUTION_ID:
        return organization_id
    if scope is None:
        return _NO_POLICY_ORGANIZATION
    if solution_id is not None:
        return await install_org_id(caller_or_ctx, solution_id)
    if scope == "global":
        return None
    try:
        return UUID(scope)
    except ValueError:
        return _NO_POLICY_ORGANIZATION


@dataclass
class SigningLimits:
    """Request-local ceiling. An additional allow rule cannot lift a prefix cap."""

    expires_in: int

    def restrict(self, policies: Any, action: str) -> None:
        from src.models.contracts.policies import FilePolicyRule

        for rule in policies.policies:
            if isinstance(rule, FilePolicyRule) and action in rule.actions and rule.max_signed_url_ttl is not None:
                self.expires_in = min(self.expires_in, rule.max_signed_url_ttl)


async def authorize_file_policy(
    caller_or_ctx: Any,
    *,
    action: str,
    location: str,
    scope: str | None,
    path: str,
    content_type: str | None = None,
    solution_id: UUID | None = None,
    organization_id: UUID | None | object = _USE_CONTEXT_SOLUTION_ID,
    policy_cache: Any = None,
    signing_limits: SigningLimits | None = None,
) -> bool:
    """Evaluate file policy access (non-final per-tier probe, no audit)."""
    from shared.file_paths import validate_file_path
    from src.services.file_policy_service import FilePolicyService
    from src.models.contracts.policies import FileAction

    try:
        validate_file_path(path)
    except ValueError as exc:
        raise FileServiceError(400, str(exc)) from exc

    user = caller_or_ctx.user
    db = caller_or_ctx.db
    if location == "workspace":
        from src.services.authorization.enforce import load_caller, require_permission

        permission = (
            "repository.read"
            if action in ("read", "exists", "signed_get", "list")
            else "repository.readwrite"
        )
        require_permission(await load_caller(db, user), permission, None)
        return True

    policy_organization_id = await _policy_organization_id(
        caller_or_ctx,
        scope=scope,
        solution_id=solution_id,
        organization_id=organization_id,
    )
    if policy_organization_id is _NO_POLICY_ORGANIZATION:
        return False
    policy_organization_id = cast(UUID | None, policy_organization_id)
    resolved_solution_id = solution_id

    policy_action = {
        "exists": "read",
        "signed_get": "read",
        "signed_put": "write",
    }.get(action, action)

    service = FilePolicyService(db)
    decision = await service.evaluate(
        cast(FileAction, policy_action),
        organization_id=policy_organization_id,
        location=location,
        path=path,
        user=user,
        solution_id=resolved_solution_id,
        cache=policy_cache,
    )
    await record_file_policy(
        db,
        organization_id=policy_organization_id,
        location=location,
        path=path,
        solution_id=resolved_solution_id,
        action=policy_action,
        policies=decision.policies,
        principal=decision.principal,
        allowed=decision.allowed,
    )
    if decision.allowed and signing_limits is not None:
        signing_limits.restrict(decision.policies, policy_action)
    return decision.allowed


async def deny_file_policy(
    caller_or_ctx: Any,
    *,
    action: str,
    location: str,
    path: str,
    scope: str | None = None,
    solution_id: UUID | None = None,
) -> None:
    """Record a ``policy.deny`` audit row and raise 403 (final denials only).

    The single choke point for every *final* denial — call exactly once per
    request at rejection time, not per per-tier probe. Mirrors the tables.py
    pattern: emit then commit, so the audit row survives the error.
    """
    db = caller_or_ctx.db
    await emit_file_policy_deny(
        db,
        policy_action=action,
        location=location,
        path=path,
        scope=scope,
        solution_id=solution_id,
    )
    await db.commit()
    raise FileServiceError(
        403,
        {
            "message": "File policy denied",
            "action": action,
            "location": location,
            "path": path,
            "scope": scope,
            "solution_id": str(solution_id) if solution_id else None,
        },
    )


async def require_file_policy(
    caller_or_ctx: Any,
    *,
    action: str,
    location: str,
    scope: str | None,
    path: str,
    content_type: str | None = None,
    solution_id: UUID | None = None,
    organization_id: UUID | None | object = _USE_CONTEXT_SOLUTION_ID,
    policy_cache: Any = None,
    signing_limits: SigningLimits | None = None,
) -> None:
    allowed = await authorize_file_policy(
        caller_or_ctx,
        action=action,
        location=location,
        scope=scope,
        path=path,
        solution_id=solution_id,
        organization_id=organization_id,
        policy_cache=policy_cache,
        signing_limits=signing_limits,
    )
    if not allowed:
        await deny_file_policy(
            caller_or_ctx,
            action=action,
            location=location,
            path=path,
            scope=scope,
            solution_id=solution_id,
        )


async def require_declared_solution_file_location(
    caller_or_ctx: Any,
    *,
    solution_id: UUID | None,
    location: str,
) -> None:
    if solution_id is None:
        return
    from src.services.solution_scope import solution_declares_file_location

    if not await solution_declares_file_location(
        caller_or_ctx.db, solution_id, location
    ):
        raise FileServiceError(404, f"File location '{location}' not found")


def relative_list_path(path: str, *, location: str, scope: str | None) -> str:
    if location == "workspace":
        return path
    from shared.file_paths import resolve_s3_key

    try:
        prefix = resolve_s3_key(location, scope, "")
    except ValueError:
        return path
    return path[len(prefix):] if path.startswith(prefix) else path


def tiers_for_backend_mode(tiers: list[_T], mode: str) -> list[_T]:
    if mode == "local":
        return tiers[:1]
    return tiers


async def lock_file_mutation(
    db: AsyncSession,
    *,
    location: str,
    scope: str | None,
    path: str,
) -> None:
    """Serialize competing file mutations for one logical file path."""
    lock_key = f"{location}:{scope or ''}:{path}"
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
        {"lock_key": lock_key},
    )


async def filter_listed_paths(
    caller_or_ctx: Any,
    *,
    paths: list[str],
    location: str,
    scope: str | None,
    action: str = "list",
    solution_id: UUID | None | object = _USE_CONTEXT_SOLUTION_ID,
    organization_id: UUID | None | object = _USE_CONTEXT_SOLUTION_ID,
) -> list[str]:
    """The listed paths the caller may ``action``, in their original order.

    One request-scoped policy cache serves every path, and the creator
    metadata of all paths loads in one query, so listing a directory costs
    the same number of queries whatever its size.
    """
    from src.services.file_policy_service import (
        FilePolicyEvalCache,
        FilePolicyService,
    )
    from shared.file_paths import validate_file_path

    resolved_solution_id = (
        ctx_solution_id(caller_or_ctx, location)
        if solution_id is _USE_CONTEXT_SOLUTION_ID
        else cast(UUID | None, solution_id)
    )
    policy_paths = []
    for listed_path in paths:
        policy_path = relative_list_path(listed_path, location=location, scope=scope)
        try:
            validate_file_path(policy_path)
        except ValueError:
            continue
        policy_paths.append((listed_path, policy_path))
    policy_cache = None
    if location != "workspace":
        organization_id = await _policy_organization_id(
            caller_or_ctx,
            scope=scope,
            solution_id=resolved_solution_id,
            organization_id=organization_id,
        )
        if organization_id is _NO_POLICY_ORGANIZATION:
            return []
        policy_cache = FilePolicyEvalCache()
        await FilePolicyService(caller_or_ctx.db).prefetch_metadata(
            policy_cache,
            organization_id=cast(UUID | None, organization_id),
            solution_id=resolved_solution_id,
            location=location,
            paths=[policy_path for _, policy_path in policy_paths],
        )
    allowed_paths = []
    for listed_path, policy_path in policy_paths:
        if await authorize_file_policy(
            caller_or_ctx,
            action=action,
            location=location,
            scope=scope,
            path=policy_path,
            solution_id=resolved_solution_id,
            organization_id=organization_id,
            policy_cache=policy_cache,
        ):
            allowed_paths.append(listed_path)
    return allowed_paths


def content_version(content: bytes) -> str:
    return f"sha256:{hashlib.sha256(content).hexdigest()}"


async def get_file_stat(
    db: AsyncSession,
    path: str,
    location: str,
    scope: str | None,
    mode: str,
) -> Any:
    """Load file metadata for conflict detection and stat output."""
    from src.models import FileStatResponse
    from src.services.file_backend import get_backend

    try:
        stat = await get_backend(mode, db).stat(path, location, scope=scope)
    except FileNotFoundError:
        return FileStatResponse(path=path, exists=False)

    updated_by = None
    if location == "workspace" and mode == "cloud":
        from src.models.orm.file_index import FileIndex

        updated_by = await db.scalar(
            select(FileIndex.updated_by).where(FileIndex.path == path)
        )

    return FileStatResponse(
        path=path,
        exists=True,
        version=stat.version,
        size=stat.size,
        last_modified=stat.modified_at.isoformat() if stat.modified_at else None,
        updated_by=updated_by,
    )
