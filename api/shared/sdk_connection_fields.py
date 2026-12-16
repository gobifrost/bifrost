"""Narrow, authorized SDK access to connection-field provenance and overrides."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.contracts.integrations import IntegrationMappingUpdate
from src.models.orm.external_mcp import MCPConnection
from src.models.orm.integrations import Integration
from src.repositories.external_mcp import MCPConnectionRepository
from src.repositories.integrations import IntegrationsRepository
from src.services.authorization.enforce import Caller, operation_reach, org_target, require_operation
from src.services.connection_fields import inspect_fields


def _inspection(overrides: dict[str, str], fields) -> dict:
    """Project sources only; resolved values, including personal values, never leave this service."""
    return {
        "connection_field_overrides": overrides,
        "connection_field_sources": [
            {
                "key": field.key,
                "label": field.label,
                "managed": field.managed,
                "source": field.source,
            }
            for field in fields
        ],
    }


def _require_declared_overrides(
    field_definitions: list[dict], connection_field_overrides: dict[str, str]
) -> None:
    """Refuse arbitrary JSON keys: SDK callers may mutate declared fields only."""
    declared = {field["key"] for field in field_definitions}
    unknown = sorted(set(connection_field_overrides) - declared)
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown connection field override: {', '.join(unknown)}",
        )


async def _mcp_connection(
    db: AsyncSession, caller: Caller, connection_id: UUID, operation: str
) -> MCPConnection:
    """Load a connection and apply the normal persisted-org MCP gate."""
    reach = operation_reach(caller, operation)
    connection = await MCPConnectionRepository(session=db, org_id=None).get_connection(connection_id)
    if connection is None or not reach.covers(connection.organization_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="MCP connection not found")
    require_operation(caller, operation, org_target(connection.organization_id))
    return connection


async def inspect_sdk_mcp_connection_fields(
    db: AsyncSession, caller: Caller, connection_id: UUID
) -> dict:
    """Inspect only the non-secret sources for an authorized MCP connection."""
    connection = await _mcp_connection(
        db, caller, connection_id, "GET /api/mcp-connections/{connection_id}"
    )
    fields = await inspect_fields(
        db,
        connection.server.connection_fields or [],
        connection.organization_id,
        connection.connection_field_overrides or {},
    )
    return _inspection(connection.connection_field_overrides or {}, fields)


async def update_sdk_mcp_connection_fields(
    db: AsyncSession,
    caller: Caller,
    connection_id: UUID,
    connection_field_overrides: dict[str, str],
) -> dict:
    """Replace only authorized MCP field overrides; no other setting is writable."""
    connection = await _mcp_connection(
        db, caller, connection_id, "PATCH /api/mcp-connections/{connection_id}"
    )
    _require_declared_overrides(
        connection.server.connection_fields or [], connection_field_overrides
    )
    await db.execute(
        select(MCPConnection.id)
        .where(MCPConnection.id == connection.id)
        .with_for_update()
    )
    await db.refresh(connection, ["connection_field_overrides"])
    connection.connection_field_overrides = connection_field_overrides
    connection.updated_at = datetime.now(timezone.utc)
    await db.flush()
    fields = await inspect_fields(
        db,
        connection.server.connection_fields or [],
        connection.organization_id,
        connection.connection_field_overrides,
    )
    return _inspection(connection.connection_field_overrides, fields)


async def _mapping(
    db: AsyncSession,
    caller: Caller,
    integration_id: UUID,
    mapping_id: UUID,
    operation: str,
):
    """Load a mapping and apply the normal persisted-org integration gate."""
    repo = IntegrationsRepository(db)
    mapping = await repo.get_mapping_by_id(integration_id, mapping_id)
    if mapping is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Mapping not found")
    require_operation(caller, operation, org_target(mapping.organization_id))
    return repo, mapping


async def _mapping_inspection(db: AsyncSession, mapping) -> dict:
    integration = await db.get(Integration, mapping.integration_id)
    assert integration is not None
    fields = await inspect_fields(
        db,
        integration.connection_fields or [],
        mapping.organization_id,
        mapping.connection_field_overrides or {},
    )
    return _inspection(mapping.connection_field_overrides or {}, fields)


async def inspect_sdk_integration_mapping_fields(
    db: AsyncSession, caller: Caller, integration_id: UUID, mapping_id: UUID
) -> dict:
    """Inspect only the non-secret sources for an authorized mapping."""
    _, mapping = await _mapping(
        db, caller, integration_id, mapping_id, "integrations.mappings.get"
    )
    return await _mapping_inspection(db, mapping)


async def update_sdk_integration_mapping_fields(
    db: AsyncSession,
    caller: Caller,
    integration_id: UUID,
    mapping_id: UUID,
    connection_field_overrides: dict[str, str],
    *,
    updated_by: str,
) -> tuple[dict, UUID]:
    """Replace only authorized mapping overrides; no OAuth or config data is writable."""
    repo, mapping = await _mapping(
        db, caller, integration_id, mapping_id, "integrations.mappings.update"
    )
    integration = await db.get(Integration, mapping.integration_id)
    assert integration is not None
    _require_declared_overrides(
        integration.connection_fields or [], connection_field_overrides
    )
    updated = await repo.update_mapping(
        integration_id,
        mapping.id,
        IntegrationMappingUpdate(connection_field_overrides=connection_field_overrides),
        updated_by=updated_by,
    )
    assert updated is not None
    return await _mapping_inspection(db, updated), updated.id
