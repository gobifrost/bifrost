"""Read-only Solution connection readiness and installed-App requirement lookups.

Portable declarations are compared against destination templates without ever
creating credentials, grants, or connection instances.  This keeps preview and
setup advisory until an administrator deliberately changes a shared template.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID, uuid5

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.connection_fields import ConnectionField
from src.models.contracts.solutions import (
    SolutionConnectionFieldPreview,
    SolutionConnectionRequirementPreview,
)
from src.models.orm.applications import Application
from src.models.orm.external_mcp import MCPConnection, MCPServer
from src.models.orm.integrations import Integration, IntegrationMapping
from src.models.orm.solution_connection_schema import SolutionConnectionSchema
from src.services.mcp_client.personal import select_personal_client


@dataclass(frozen=True)
class _LocalConnection:
    fields: list[dict[str, Any]]
    field_organization_id: UUID | None
    overrides: dict[str, str]
    allow_personal_connections: bool
    has_oauth_client: bool
    oauth_scopes: list[str] | None


def _normalized_fields(fields: object) -> list[dict[str, Any]]:
    if not isinstance(fields, list):
        return []
    return [ConnectionField.model_validate(field).model_dump() for field in fields]


def _normalized_scopes(scopes: object) -> list[str]:
    """Retain declared OAuth scopes without resolving template placeholders."""
    if not isinstance(scopes, list):
        return []
    return [scope for scope in scopes if isinstance(scope, str)]


def _declared_oauth_scopes(template: dict[str, Any]) -> list[str] | None:
    oauth = template.get("oauth")
    if not isinstance(oauth, dict) or "scopes" not in oauth:
        # Existing packages did not declare portable OAuth requirements. Keep
        # their prior readiness behavior rather than treating local scopes as
        # a new conflict.
        return None
    return _normalized_scopes(oauth.get("scopes"))


def _oauth_scope_issues(
    required: list[str] | None, local: list[str] | None
) -> list[str]:
    """Describe destination scope drift without changing its configuration."""
    if required is None:
        return []
    actual = local or []
    actual_set = set(actual)
    required_set = set(required)
    issues: list[str] = []
    missing = [scope for scope in required if scope not in actual_set]
    if missing:
        issues.append(f"Missing OAuth scopes: {', '.join(missing)}")
    additional = [scope for scope in actual if scope not in required_set]
    if additional:
        issues.append(f"Additional OAuth scopes: {', '.join(additional)}")
    return issues


def _template_issues(declared: list[dict[str, Any]], local: list[dict[str, Any]]) -> list[str]:
    """Return operator-facing template differences without exposing values."""
    declared_by_key = {field["key"]: field for field in declared}
    local_by_key = {field["key"]: field for field in local}
    issues: list[str] = []
    for key, field in declared_by_key.items():
        local_field = local_by_key.get(key)
        if local_field is None:
            issues.append(f"Missing field: {field['label']}")
        elif local_field != field:
            issues.append(f"Conflicting field: {field['label']}")
    return issues


async def _integration_local_connection(
    db: AsyncSession, name: str, organization_id: UUID | None
) -> _LocalConnection | None:
    integration = (
        await db.execute(
            select(Integration).where(
                Integration.name == name,
                Integration.parent_integration_id.is_(None),
                Integration.is_deleted.is_(False),
            )
        )
    ).scalar_one_or_none()
    if integration is None:
        return None
    mapping = None
    if organization_id is not None:
        mapping = (
            await db.execute(
                select(IntegrationMapping).where(
                    IntegrationMapping.integration_id == integration.id,
                    IntegrationMapping.organization_id == organization_id,
                )
            )
        ).scalar_one_or_none()
    return _LocalConnection(
        fields=_normalized_fields(integration.connection_fields),
        field_organization_id=organization_id,
        overrides=dict(mapping.connection_field_overrides) if mapping else {},
        allow_personal_connections=bool(integration.allow_personal_connections),
        has_oauth_client=bool(
            integration.oauth_provider and integration.oauth_provider.oauth_flow_type == "authorization_code"
            and integration.oauth_provider.authorization_url and integration.oauth_provider.token_url
        ),
        oauth_scopes=(
            _normalized_scopes(integration.oauth_provider.scopes)
            if integration.oauth_provider is not None
            else None
        ),
    )


async def _mcp_local_connection(
    db: AsyncSession, name: str, organization_id: UUID | None
) -> _LocalConnection | None:
    scope = (
        MCPServer.organization_id.is_(None)
        if organization_id is None
        else or_(
            MCPServer.organization_id == organization_id,
            MCPServer.organization_id.is_(None),
        )
    )
    servers = (
        await db.execute(
            select(MCPServer)
            .options(selectinload(MCPServer.oauth_provider))
            .where(
                MCPServer.name == name,
                MCPServer.is_active.is_(True),
                scope,
            )
            # An organization-owned template takes precedence over the shared
            # template of the same name when the schema permits both.
            .order_by(MCPServer.organization_id.is_(None))
        )
    ).scalars().all()
    server = servers[0] if servers else None
    if server is None:
        return None
    candidates = await db.scalars(
        select(MCPConnection).where(
            MCPConnection.server_id == server.id,
            or_(MCPConnection.organization_id == organization_id, MCPConnection.organization_id.is_(None)),
        )
    )
    clients = {c.organization_id: c for c in candidates}
    template = clients.get(None)
    connection = clients.get(organization_id, template)
    if connection is not None:
        connection = await select_personal_client(db, connection, template)
    return _LocalConnection(
        fields=_normalized_fields(server.connection_fields),
        field_organization_id=connection.organization_id if connection else organization_id,
        overrides=dict(connection.connection_field_overrides) if connection else {},
        allow_personal_connections=(
            bool(server.allow_personal_connections)
            and (connection is None or connection.use_personal_connections)
        ),
        has_oauth_client=bool(
            connection and server.oauth_provider and server.oauth_provider.oauth_flow_type == "authorization_code"
            and server.oauth_provider.authorization_url and server.oauth_provider.token_url
            and (connection.token_endpoint_auth_method == "none" or connection.encrypted_client_secret)
        ),
        oauth_scopes=(
            _normalized_scopes(server.oauth_provider.scopes)
            if server.oauth_provider is not None
            else None
        ),
    )


async def inspect_connection_requirements(
    db: AsyncSession,
    declarations: list[dict[str, Any]],
    organization_id: UUID | None,
) -> list[SolutionConnectionRequirementPreview]:
    """Compare portable declarations with destination templates and field sources.

    The result intentionally has no field values or credentials. It is safe to
    persist in an import-preview payload and is recomputed at apply/setup time.
    """
    from src.services.connection_fields import inspect_fields

    requirements: list[SolutionConnectionRequirementPreview] = []
    for declaration in declarations:
        name = str(declaration["integration_name"])
        kind: Literal["integration", "mcp_server"] = declaration.get(
            "kind", "integration"
        )
        template = declaration.get("template") or {}
        requires_personal = bool(
            declaration.get(
                "personal_required",
                template.get("allow_personal_connections", False),
            )
        )
        template_declares_fields = "connection_fields" in template
        declared_fields = _normalized_fields(template.get("connection_fields"))
        declared_scopes = _declared_oauth_scopes(template)
        requested_scopes = declared_scopes or []
        local = (
            await _integration_local_connection(db, name, organization_id)
            if kind == "integration"
            else await _mcp_local_connection(db, name, organization_id)
        )
        issues = ["No local template"] if local is None else (
            _template_issues(declared_fields, local.fields)
            if template_declares_fields
            else []
        )
        if local is not None and requires_personal:
            if not local.allow_personal_connections:
                issues.append("Personal connections are disabled")
            if not local.has_oauth_client:
                issues.append("Personal OAuth client needs setup")
        if local is not None:
            issues.extend(_oauth_scope_issues(declared_scopes, local.oauth_scopes))
        expected_fields = (
            declared_fields
            if template_declares_fields or local is None
            else local.fields
        )
        resolved = await inspect_fields(
            db,
            expected_fields,
            local.field_organization_id if local else organization_id,
            local.overrides if local is not None else {},
        )
        fields = [
            SolutionConnectionFieldPreview(
                key=field.key,
                label=field.label,
                managed=field.managed,
                source=field.source,
            )
            for field in resolved
        ]
        needs_admin_setup = (
            local is None
            or bool(issues)
            or any(field.managed and field.source == "missing" for field in resolved)
        )
        requirements.append(
            SolutionConnectionRequirementPreview(
                name=name,
                kind=kind,
                app_ids=list(declaration.get("app_ids") or []),
                exists=local is not None,
                template_matches=local is not None and not issues,
                fields=fields,
                requested_scopes=requested_scopes,
                template_issues=issues,
                needs_admin_setup=needs_admin_setup,
            )
        )
    return requirements


async def list_installed_app_connection_requirements(
    db: AsyncSession, app_id: UUID
) -> list[SolutionConnectionRequirementPreview]:
    """Return explicit, persisted requirements for one already installed App.

    This is deliberately a lookup only. Its route caller supplies authorization;
    the function does not infer requirements from source or grant access.
    """
    app = await db.get(Application, app_id)
    if app is None:
        return []
    if app.solution_id is None:
        # Standalone Apps opt in explicitly. A reference is resolved against the
        # destination's already-approved Integration/MCP template; it never creates
        # a connection shell or transports a credential definition.
        declarations = [
            {
                "integration_name": requirement["name"],
                "kind": requirement["kind"],
                "template": {},
                "app_ids": [],
                "personal_required": True,
            }
            for requirement in (app.connection_requirements or [])
            if isinstance(requirement, dict)
            and isinstance(requirement.get("name"), str)
            and requirement.get("kind") in {"integration", "mcp_server"}
        ]
        return await inspect_connection_requirements(db, declarations, app.organization_id)
    declarations = (
        await db.execute(
            select(SolutionConnectionSchema)
            .where(SolutionConnectionSchema.solution_id == app.solution_id)
            .order_by(SolutionConnectionSchema.position)
        )
    ).scalars().all()
    matching: list[dict[str, Any]] = []
    for declaration in declarations:
        for portable_app_id in declaration.app_ids or []:
            try:
                if uuid5(app.solution_id, str(UUID(portable_app_id))) == app.id:
                    matching.append({
                        "integration_name": declaration.integration_name,
                        "kind": declaration.kind,
                        "template": declaration.template,
                        "app_ids": declaration.app_ids,
                        "position": declaration.position,
                    })
                    break
            except (TypeError, ValueError):
                # Strict definition parsing rejects malformed IDs for new
                # packages. A legacy persisted declaration should simply not
                # bind an unrelated installed App.
                continue
    return await inspect_connection_requirements(db, matching, app.organization_id)
