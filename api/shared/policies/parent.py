"""Compile a single parent reference into a correlated table read predicate."""

from typing import Any
from uuid import UUID

from sqlalchemy import String, cast, func, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.util import ClauseAdapter

from shared.policies.mapped import MAPPED_ROW_FIELDS
from shared.policies.probe import compile_read_filter
from src.models.contracts.policies import lookup_specs
from src.models.orm.organizations import Organization
from src.models.orm.tables import Document, Table
from src.services.table_policy_loader import load_resolved_table_policies


def _value(row: Any, field: str) -> Any:
    if field in MAPPED_ROW_FIELDS:
        return func.to_jsonb(getattr(row, field))
    return row.data[field.split(".")]


async def prepare_parent_filter(
    db: AsyncSession, user: Any, spec: dict, org_id: UUID | None, solution_id: UUID | None,
) -> None:
    """Resolve names within one namespace. Never follow another parent or a cycle."""
    from shared.claims.preresolve import preresolve_for_policies

    target = await db.scalar(select(Table).where(
        Table.name == spec["table"], Table.organization_id == org_id, Table.solution_id == solution_id,
    ))
    if target is None:
        return
    policies = await load_resolved_table_policies(target, db)
    if any(rule.when and list(lookup_specs(rule.when.root)) for rule in policies.policies):
        return
    await preresolve_for_policies(user, policies, db, org_id, solution_id)
    readable = compile_read_filter(policies, user)
    if readable is None:
        return
    parent = Document.__table__.alias()
    matches = select(1).select_from(parent).correlate(Document).where(
        parent.c.table_id == target.id, ClauseAdapter(parent).traverse(readable),
    )
    for condition in spec["where"]["and"]:
        left, right = condition["eq"]
        value = _value(Document, right["subject"])
        if left["row"] == "id":
            matches = matches.where(func.jsonb_typeof(value) == "string", parent.c.id == value.op("#>>", return_type=String())(literal_column("'{}'::text[]")))
        else:
            matches = matches.where(
                func.jsonb_typeof(value).in_(("string", "number", "boolean")),
                _value(parent.c, left["row"]) == value,
            )
    if field := spec.get("active_organization_field"):
        matches = matches.join(Organization, func.to_jsonb(cast(Organization.id, String)) == _value(parent.c, field)).where(
            Organization.is_active.is_(True)
        )
    if not hasattr(user, "_policy_lookups"):
        user._policy_lookups = {}
    user._policy_lookups[id(spec)] = (spec, matches.exists())
