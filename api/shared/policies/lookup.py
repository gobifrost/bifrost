"""Resolve a batch of file paths against a table in the same namespace."""

from typing import Any
from uuid import UUID

from sqlalchemy import String, cast, func, literal, select, true
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from shared.claims.preresolve import preresolve_for_policies
from shared.policies.probe import compile_read_filter
from src.models.orm.organizations import Organization
from src.models.orm.tables import Document, Table
from src.services.access_check_policies import project_policy_principal
from src.services.table_policy_loader import load_resolved_table_policies


async def readable_paths(
    spec: dict, paths: list[str], location: str, user: Any, db: AsyncSession,
    organization_id: UUID | None, solution_id: UUID | None,
) -> set[str]:
    """Require one matching row before filtering by visibility, even for hidden duplicates."""
    target = await db.scalar(select(Table).where(
        Table.name == spec["table"], Table.organization_id == organization_id,
        Table.solution_id == solution_id,
    ))
    if target is None or not paths:
        return set()
    principal = await project_policy_principal(db, user, organization_id)
    policies = await load_resolved_table_policies(target, db)
    await preresolve_for_policies(principal, policies, db, organization_id, solution_id)
    allowed = compile_read_filter(policies, principal)
    if allowed is None:
        return set()
    if field := spec.get("active_organization_field"):
        active = select(1).where(
            Organization.is_active.is_(True),
            func.to_jsonb(cast(Organization.id, String)) == Document.data[field],
        ).correlate(Document).exists()
        allowed = allowed & active

    # The lateral limit lets PostgreSQL use the JSONB GIN index for each path
    # without sending a query per file or loading all the caller's grants.
    requested = select(func.unnest(literal(list(dict.fromkeys(paths)), type_=ARRAY(String))).label("path")).subquery()
    candidates = select(allowed.label("visible")).where(Document.table_id == target.id)
    for term in spec["where"]["and"]:
        left, right = term["eq"]
        field = left["row"]
        if right["subject"] == "path":
            value = cast(requested.c.path, String)
            candidates = candidates.where(Document.data.contains(func.jsonb_build_object(cast(field, String), value)))
        else:
            value = literal(location, type_=String)
        candidates = candidates.where(Document.data[field] == func.to_jsonb(value, type_=JSONB))
    matches = candidates.correlate(requested).limit(2).lateral()
    query = select(requested.c.path).select_from(requested.join(matches, true())).group_by(
        requested.c.path
    ).having(func.count() == 1, func.bool_and(matches.c.visible))
    return set(await db.scalars(query))
