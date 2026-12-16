"""Resolve each field within the explicitly selected organization."""
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.connection_fields import ConnectionField
from src.models.orm.integrations import Integration, IntegrationMapping


@dataclass(frozen=True)
class ResolvedField:
    key: str
    label: str
    managed: bool
    source: Literal["override", "mapping", "personal", "missing"]
    value: str | None


class ConnectionFieldsRequired(ValueError):
    def __init__(self, fields: list[ResolvedField]):
        self.fields = fields
        super().__init__("Missing connection fields: " + ", ".join(field.label for field in fields))


async def inspect_fields(
    db: AsyncSession, fields: list[dict], organization_id: UUID | None,
    overrides: dict[str, str], personal: dict[str, str] | None = None,
) -> list[ResolvedField]:
    definitions = [ConnectionField.model_validate(item) for item in fields]
    sources = {f.source_integration for f in definitions if f.source_integration and f.key not in overrides}
    mapped: dict[str, str] = {}
    if organization_id is not None and sources:
        rows = await db.execute(
            select(Integration.name, IntegrationMapping.entity_id)
            .join(IntegrationMapping, IntegrationMapping.integration_id == Integration.id)
            .where(Integration.name.in_(sources), Integration.parent_integration_id.is_(None),
                   Integration.is_deleted.is_(False), IntegrationMapping.organization_id == organization_id)
        )
        mapped = {name: value for name, value in rows}
    result = []
    for field in definitions:
        source: Literal["override", "mapping", "personal", "missing"] = "missing"
        value = overrides.get(field.key)
        if value:
            source = "override"
        elif field.source_integration and (value := mapped.get(field.source_integration)):
            source = "mapping"
        elif not field.managed and personal and (value := personal.get(field.key)):
            source = "personal"
        result.append(ResolvedField(field.key, field.label, field.managed, source, value or None))
    return result


async def resolve_fields(
    db: AsyncSession, fields: list[dict], organization_id: UUID | None,
    overrides: dict[str, str], personal: dict[str, str] | None = None,
) -> dict[str, str]:
    resolved = await inspect_fields(db, fields, organization_id, overrides, personal)
    if missing := [f for f in resolved if f.value is None]:
        raise ConnectionFieldsRequired(missing)
    return {f.key: f.value for f in resolved if f.value is not None}
