"""Preflight the changes in a full-replace Solution deployment."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.contracts.permissions import permission_display_name
from src.models.contracts.solutions import SolutionMissingPermission, SolutionPermissionChange
from src.models.orm import Agent, Application, Form, Table, Workflow
from src.models.orm.custom_claims import CustomClaim
from src.models.orm.events import EventSource
from src.models.orm.file_metadata import FilePolicy
from src.models.orm.integrations import Integration
from src.models.orm.organizations import Organization
from src.models.orm.solution_file_location import SolutionFileLocation
from src.models.orm.solution_config_schema import SolutionConfigSchema
from src.models.orm.solution_connection_schema import SolutionConnectionSchema
from src.models.orm.solutions import Solution
from src.models.orm.users import Role
from src.services.authorization.callers import load_human_caller
from src.services.authorization.enforce import Caller, allows_permission, user_reach

if TYPE_CHECKING:
    from src.services.solutions.deploy import SolutionBundle
    from src.services.solutions.zip_install import PreviewResult

_requester: ContextVar[str | None] = ContextVar("solution_deploy_requester", default=None)


@dataclass(frozen=True)
class BackupChanges:
    config: bool
    tables: bool
    files: bool


class SolutionPermissionPrecheckFailed(Exception):
    def __init__(self, missing: list[SolutionMissingPermission]) -> None:
        self.missing = [item.model_dump(mode="json") for item in missing]
        super().__init__(
            "Installation blocked. Ask someone who already has these permissions to install "
            "this Solution. Required permissions: "
            + ", ".join(f"{item.name} ({item.scope})" for item in missing)
        )

    def as_http_error(self) -> HTTPException:
        return HTTPException(403, {
            "code": "solution_permissions_missing",
            "message": str(self),
            "missing_permissions": self.missing,
        })


@contextmanager
def solution_deploy_requester(user_id: str) -> Iterator[None]:
    """Bind the durable job's requester, never an identity supplied by a bundle."""
    token = _requester.set(user_id)
    try:
        yield
    finally:
        _requester.reset(token)


async def deploy_job_caller(db: AsyncSession) -> Caller | None:
    requester = _requester.get()
    if requester is None:
        return None
    try:
        return await load_human_caller(db, UUID(requester))
    except ValueError as exc:
        raise SolutionPermissionPrecheckFailed([SolutionMissingPermission(
            id="requester",
            name="Active Installer Account",
            scope="Platform",
            changes=[SolutionPermissionChange(id="deploy", description="Apply the Solution deployment")],
        )]) from exc


async def solution_missing_permissions(
    db: AsyncSession,
    caller: Caller,
    bundle: PreviewResult | SolutionBundle,
    *,
    organization_id: UUID | None,
    existing: Solution | None,
    writes_config: bool = False,
    restores_backup: bool = False,
    backup_changes: BackupChanges | None = None,
) -> list[SolutionMissingPermission]:
    """Return permission checks grouped by the exact organization and named power."""
    denied: dict[tuple[str, UUID | None], list[str]] = defaultdict(list)

    def check(permission: str, scope: UUID | None, change: str) -> None:
        if not user_reach(caller).covers(scope) or not allows_permission(caller, permission, scope):
            if change not in denied[permission, scope]:
                denied[permission, scope].append(change)

    check("solutions.deploy", organization_id, "Apply the Solution deployment")
    resources = (
        (Workflow, bundle.workflows, "workflows.readwrite", "workflow"),
        (Table, bundle.tables, "tables.readwrite", "table"),
        (Application, bundle.apps, "apps.readwrite", "app"),
        (Form, bundle.forms, "forms.readwrite", "form"),
        (Agent, bundle.agents, "agents.readwrite", "agent"),
        (CustomClaim, bundle.claims, "claims.readwrite", "claim"),
        (SolutionConfigSchema, bundle.config_schemas, "configs.readwrite", "configuration declaration"),
        (SolutionConnectionSchema, bundle.connection_schemas, "configs.readwrite", "connection declaration"),
        (EventSource, bundle.events, "events.readwrite", "event source"),
        (SolutionFileLocation, bundle.file_locations, "filepolicies.readwrite", "file location"),
        (FilePolicy, bundle.file_policies, "filepolicies.readwrite", "file policy"),
    )
    for model, entries, permission, label in resources:
        for entry in entries:
            name = (entry.get("name") or entry.get("key") or entry.get("location")
                    or entry.get("integration_name")) if isinstance(entry, dict) else entry
            check(permission, organization_id, f"Apply {name or 'a declared'} {label}")
        if existing is not None:
            # The write phases full-replace their managed rows. A resource kind
            # omitted from the package can still have rows to remove.
            if await db.scalar(select(model.solution_id).where(
                model.solution_id == existing.id
            ).limit(1)) is not None:
                check(permission, organization_id, f"Reconcile existing {label} records")

    for app in bundle.apps:
        check("apps.publish", organization_id, f"Publish {app.get('name') or 'a declared app'}")
    check("repository.readwrite", organization_id, "Deploy Solution source files")

    if restores_backup:
        check("secrets.read", organization_id, "Open the encrypted backup")
    if writes_config or (backup_changes and backup_changes.config):
        check("configs.readwrite", organization_id, "Write Solution configuration values")
    if backup_changes and backup_changes.tables:
        check("tables.readwrite", organization_id, "Restore backed-up table data")
    if backup_changes and backup_changes.files:
        check("filepolicies.readwrite", organization_id, "Restore backed-up Solution files")

    role_names = {
        str(name)
        for entry in (*bundle.apps, *bundle.forms, *bundle.agents, *bundle.workflows)
        for name in entry.get("role_names") or []
    }
    if role_names:
        existing_names = set((await db.scalars(select(Role.name).where(Role.name.in_(role_names)))).all())
        for name in sorted(role_names):
            check("roles.read" if name in existing_names else "roles.readwrite", None,
                  f"Use the {name} role" if name in existing_names else f"Create the {name} role")
    if any(entry.get("roles") for entry in (*bundle.apps, *bundle.forms, *bundle.agents, *bundle.workflows)):
        check("roles.read", None, "Reference existing roles")

    connection_names = {str(item["integration_name"]) for item in bundle.connection_schemas}
    if connection_names:
        existing_names = set((await db.scalars(
            select(Integration.name).where(Integration.name.in_(connection_names), Integration.is_deleted.is_(False))
        )).all())
        for name in sorted(connection_names):
            check("integrations.read" if name in existing_names else "integrations.readwrite",
                  None, f"Use the {name} integration" if name in existing_names else f"Create the {name} integration")

    if any(entry.get("mcp_connection_ids") for entry in bundle.agents):
        check("mcp.read", organization_id, "Use declared MCP connections")
    if any(_contains_policy_ref(entry.get("policies")) for entry in (*bundle.tables, *bundle.file_policies)):
        check("policyrules.read", organization_id, "Read policy rules referenced by the package")

    await _check_target_permissions(db, caller, bundle, organization_id, check, denied)

    scopes = {scope for _, scope in denied if scope is not None}
    labels = dict((await db.execute(
        select(Organization.id, Organization.name).where(Organization.id.in_(scopes))
    )).tuples().all()) if scopes else {}
    return [
        SolutionMissingPermission(
            id=f"{permission}:{scope or 'global'}",
            name=permission_display_name(permission),
            scope=labels.get(scope, str(scope)) if scope is not None else "Platform",
            changes=[
                SolutionPermissionChange(id=str(index), description=change)
                for index, change in enumerate(changes)
            ],
        )
        for (permission, scope), changes in denied.items()
    ]


def _contains_policy_ref(value: object) -> bool:
    if isinstance(value, dict):
        return "$ref" in value or any(_contains_policy_ref(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_policy_ref(item) for item in value)
    return False


async def _check_target_permissions(
    db: AsyncSession,
    caller: Caller,
    bundle: PreviewResult | SolutionBundle,
    organization_id: UUID | None,
    check: Callable[[str, UUID | None, str], None],
    denied: dict[tuple[str, UUID | None], list[str]],
) -> None:
    from shared.run_lineage import identity_lineage
    from src.repositories.workflows import WorkflowRepository
    from src.services.authorization.agent_runtime import (
        AgentRuntimeAuthorizationError,
        authorize_agent_execution,
    )
    from src.services.identities import require_delegation
    from src.services.solutions.deploy import (
        _AGENT_AGENT_LIST_FIELDS,
        _AGENT_WORKFLOW_LIST_FIELDS,
        _FORM_WORKFLOW_REF_FIELDS,
    )

    workflows = {
        str(sub["workflow_id"])
        for source in bundle.events for sub in source.get("subscriptions") or []
        if sub.get("workflow_id")
    }
    workflows.update(
        str(form[field]) for form in bundle.forms for field in _FORM_WORKFLOW_REF_FIELDS
        if form.get(field)
    )
    workflows.update(
        str(field["data_provider_id"])
        for form in bundle.forms for field in (form.get("form_schema") or {}).get("fields") or []
        if isinstance(field, dict) and field.get("data_provider_id")
    )
    workflows.update(
        str(ref) for agent in bundle.agents for field in _AGENT_WORKFLOW_LIST_FIELDS
        for ref in agent.get(field) or []
    )
    workflows.update(
        str(link["workflow_id"]) for connection in bundle.connection_schemas
        for link in (connection.get("template") or {}).get("workflow_links", [])
    )
    agents = {
        str(sub["agent_id"])
        for source in bundle.events for sub in source.get("subscriptions") or []
        if sub.get("agent_id")
    }
    agents.update(
        str(ref) for agent in bundle.agents for field in _AGENT_AGENT_LIST_FIELDS
        for ref in agent.get(field) or []
    )

    for ids, entries, model, resource in (
        (workflows, bundle.workflows, Workflow, "workflows"),
        (agents, bundle.agents, Agent, "agents"),
    ):
        declared = {str(item["id"]) for item in entries if item.get("id")}
        if ids & declared:
            check(f"{resource}.execute", organization_id, f"Run {resource} referenced by the package")
        for ref in sorted(ids):
            try:
                target = await db.get(model, UUID(ref))
            except ValueError:
                continue  # The manifest validators report malformed resource references.
            if target is None:
                if ref not in declared:
                    denied[f"{resource}.read", organization_id].append(
                        f"Resolve a {resource.removesuffix('s')} referenced by the package"
                    )
                continue
            scope = target.organization_id
            if not user_reach(caller).covers(scope):
                denied[f"{resource}.read", organization_id].append(
                    f"Read a {resource.removesuffix('s')} referenced by the package"
                )
                continue
            if isinstance(target, Workflow) and target.run_identity_id is not None:
                if target.run_identity_id != (await identity_lineage(db, scope)).run_user_id:
                    try:
                        await require_delegation(db, caller, target.run_identity_id)
                    except HTTPException:
                        denied["workloadidentities.readwrite", scope].append(
                            "Use the run identity of a referenced workflow"
                        )
            if ref in declared:
                continue
            check(f"{resource}.execute", scope, f"Run {resource} referenced by the package")
            if isinstance(target, Workflow):
                available = await WorkflowRepository(
                    db, scope, caller=caller
                ).get(id=target.id) if user_reach(caller).covers(scope) else None
                if available is None:
                    denied["workflows.read", organization_id].append("Read a referenced workflow")
            else:
                try:
                    await authorize_agent_execution(db, caller, target.id, selected_organization_id=scope)
                except AgentRuntimeAuthorizationError:
                    denied["agents.execute", organization_id].append("Run a referenced agent")


async def require_solution_permissions(
    db: AsyncSession,
    caller: Caller,
    bundle: PreviewResult | SolutionBundle,
    *,
    organization_id: UUID | None,
    existing: Solution | None,
    writes_config: bool = False,
    restores_backup: bool = False,
    backup_changes: BackupChanges | None = None,
) -> None:
    missing = await solution_missing_permissions(
        db, caller, bundle, organization_id=organization_id, existing=existing,
        writes_config=writes_config, restores_backup=restores_backup,
        backup_changes=backup_changes,
    )
    if missing:
        raise SolutionPermissionPrecheckFailed(missing)
