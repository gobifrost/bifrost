"""Read-only enforcement for solution-managed entities.

A solution-managed entity (``solution_id IS NOT NULL``) has exactly one writer:
the deploy path (or git auto-pull). Every other mutation surface — REST routers,
MCP tools, CLI mutation commands — must refuse to change it (success-criteria
§3.2, criterion 6). Routers call :func:`assert_not_solution_managed` right after
loading the target row, before applying any change.

The instance still owns the few things that cannot be portable — OAuth token
mappings, secret config *values*, workflow endpoint API keys (criterion 7), and
the identity a workflow runs as when no person starts it. OAuth/config values
live on their own records, so they never call this guard. Workflow keys and the
run identity are columns on Workflow; the backstop allows only those
install-local columns to change on a managed Workflow. The portable manifest
has no run identity, and deploy preserves the column, so an operator's choice
survives redeployment and never travels with the Solution.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.inspection import inspect as sa_inspect

SOLUTION_MANAGED_MESSAGE = (
    "Solution-managed entities can only be managed by deployment methods."
)


def _solution_managed_http_exception(detail: str = SOLUTION_MANAGED_MESSAGE) -> Exception:
    from fastapi import HTTPException, status

    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=detail,
    )


def is_solution_managed(entity: Any) -> bool:
    """True if ``entity`` carries a non-null ``solution_id``."""
    return getattr(entity, "solution_id", None) is not None


def assert_not_solution_managed(entity: Any) -> None:
    """Raise HTTP 409 with the locked message if ``entity`` is solution-managed.

    No-op for ad-hoc ``_repo/`` entities (``solution_id`` None or absent), so
    existing mutation paths are unchanged for non-solution entities.
    """
    if is_solution_managed(entity):
        raise _solution_managed_http_exception()


class SolutionManagedWriteError(Exception):
    """A flush would mutate or delete a solution-managed entity outside deploy.

    Raised by the before_flush backstop (install_solution_write_guard). Deploy
    writes via Core update()/insert() statements, which do NOT go through the
    ORM unit-of-work, so this never fires for deployment — only for ORM-object
    mutations (routers, MCP tools, anything that loads a row and edits it).
    """


# Models whose instances are solution-managed when solution_id is set. Other
# ORM classes never carry solution_id and are skipped cheaply.
_OPERATIONAL_SOLUTION_ROW_NAMES = {
    # Runtime file bytes and their metadata are written through the Files SDK.
    # FilePolicy remains deploy-owned; this does not bypass its access checks.
    "FileMetadata",
    # Job bookkeeping belongs to the platform scheduler/API, not the deploy-owned
    # portable entity surface protected by this guard.
    "SolutionExportJob",
    # Approval state is written by admins after deploy; deploy only syncs the
    # requested side.
    "SolutionWorkflowPermissionRequest",
}

_WORKFLOW_RUNTIME_KEY_FIELDS = {
    "api_key_hash",
    "api_key_description",
    "api_key_enabled",
    "api_key_created_by",
    "api_key_created_at",
    "api_key_last_used_at",
    "api_key_expires_at",
}

# Columns an instance may set on a managed Workflow outside deploy: the
# runtime keys above, plus the identity it runs as when no person starts it.
_WORKFLOW_INSTALL_LOCAL_FIELDS = _WORKFLOW_RUNTIME_KEY_FIELDS | {"run_identity_id"}


def _instance_is_managed(obj: Any) -> bool:
    if obj.__class__.__name__ in _OPERATIONAL_SOLUTION_ROW_NAMES:
        return False
    return getattr(obj, "solution_id", None) is not None


def _changed_column_fields(obj: Any) -> set[str]:
    state = sa_inspect(obj)
    changed: set[str] = set()
    for attr in state.mapper.column_attrs:
        if state.attrs[attr.key].history.has_changes():
            changed.add(attr.key)
    return changed


def _managed_dirty_change_is_allowed(obj: Any) -> bool:
    if obj.__class__.__name__ != "Workflow":
        return False
    changed = _changed_column_fields(obj)
    return bool(changed) and changed <= _WORKFLOW_INSTALL_LOCAL_FIELDS


def install_solution_write_guard() -> None:
    """Install a session-wide before_flush backstop enforcing read-only.

    Defense in depth for criterion 6: even if a mutation surface forgets the
    explicit guard (e.g. an old direct-ORM MCP tool, or a secondary endpoint),
    a flush that has a solution-managed entity in ``session.dirty`` or
    ``session.deleted`` is rejected. Idempotent.
    """
    from sqlalchemy import event
    from sqlalchemy.orm import Session as _SyncSession

    if getattr(install_solution_write_guard, "_installed", False):
        return

    @event.listens_for(_SyncSession, "before_flush")
    def _before_flush(session, _flush_context, _instances):  # noqa: ANN001
        for obj in list(session.dirty):
            if (
                session.is_modified(obj, include_collections=False)
                and _instance_is_managed(obj)
                and not _managed_dirty_change_is_allowed(obj)
            ):
                raise SolutionManagedWriteError(SOLUTION_MANAGED_MESSAGE)
        for obj in list(session.deleted):
            if _instance_is_managed(obj):
                raise SolutionManagedWriteError(SOLUTION_MANAGED_MESSAGE)

    install_solution_write_guard._installed = True  # type: ignore[attr-defined]


async def assert_entity_id_not_solution_managed(
    db: AsyncSession, model: type, entity_id: UUID
) -> None:
    """Guard by id with a RAW lookup (no cascade scope).

    Repository ``get()`` now filters out solution-managed rows (cascade is
    _repo/-only), so a router that wants to return the specific read-only error
    — rather than a misleading 404 — must look the row up directly. A missing
    row is left alone (the caller's own not-found handling applies).
    """
    solution_id = (
        await db.execute(select(model.solution_id).where(model.id == entity_id))  # type: ignore[attr-defined]
    ).scalar_one_or_none()
    if solution_id is not None:
        raise _solution_managed_http_exception()


async def assert_role_not_bound_to_solution_managed(
    db: AsyncSession, role_id: UUID
) -> None:
    """Refuse deleting a role still assigned to ANY solution-managed entity.

    Role bindings are deploy-owned for managed entities (criterion 6) — the
    assignment endpoints are read-only for them. But ``DELETE /api/roles/{id}``
    cascades through the ``*_roles`` junctions via FK ON DELETE CASCADE, which
    would silently strip a managed entity's deploy-owned bindings OUTSIDE the
    deploy path (Codex R4). Block the delete while any such binding exists.

    The block is correct even when the role is ALSO used by ad-hoc ``_repo/``
    entities (a shared "Technician" role): deleting it would still strip the
    managed bindings via cascade. To make the block actionable (audit M-ROLE),
    the error NAMES the owning solution install(s) so the operator knows exactly
    which to redeploy without the role — rather than a generic "redeploy the
    solution".
    """
    from src.models.orm.agents import Agent, AgentRole
    from src.models.orm.app_roles import AppRole
    from src.models.orm.applications import Application
    from src.models.orm.forms import Form, FormRole
    from src.models.orm.solutions import Solution
    from src.models.orm.workflow_roles import WorkflowRole
    from src.models.orm.workflows import Workflow

    junctions = [
        (FormRole, FormRole.form_id, Form),
        (AgentRole, AgentRole.agent_id, Agent),
        (AppRole, AppRole.app_id, Application),
        (WorkflowRole, WorkflowRole.workflow_id, Workflow),
    ]
    # Collect the distinct owning install ids across every entity type bound to
    # this role. We need the full set (not a single hit) so the error can list
    # every solution the operator must redeploy.
    bound_solution_ids: set[UUID] = set()
    for junction, fk_col, entity in junctions:
        rows = (
            await db.execute(
                select(entity.solution_id)  # type: ignore[attr-defined]
                .join(junction, fk_col == entity.id)
                .where(
                    junction.role_id == role_id,
                    entity.solution_id.is_not(None),  # type: ignore[attr-defined]
                )
                .distinct()
            )
        ).scalars().all()
        bound_solution_ids.update(r for r in rows if r is not None)

    if not bound_solution_ids:
        return

    names = (
        await db.execute(
            select(Solution.name, Solution.slug)
            .where(Solution.id.in_(bound_solution_ids))
            .order_by(Solution.name)
        )
    ).all()
    # Solution rows may be absent in pathological states; fall back to ids.
    if names:
        listed = ", ".join(f"{name} ({slug})" for name, slug in names)
    else:
        listed = ", ".join(str(sid) for sid in sorted(bound_solution_ids, key=str))
    plural = "s" if len(bound_solution_ids) > 1 else ""
    raise _solution_managed_http_exception(
        (
            f"This role is assigned to entities managed by the following "
            f"solution install{plural}: {listed}. Redeploy "
            f"{'each' if plural else 'it'} without the role before deleting it."
        )
    )
