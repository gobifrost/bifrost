"""Database-backed role membership and permission resolution."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import cache
from typing import Any
from uuid import UUID

from sqlalchemy import ARRAY, ColumnElement, CompoundSelect, Select, Uuid, any_, bindparam, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import CTE

from src.core.constants import PROVIDER_ORG_ID
from src.models.orm.users import Role, RoleInclusion, RolePermission, UserRole

# Transaction-scoped lock shared by graph changes and role eligibility checks.
_ROLE_GRAPH_LOCK = 6433078185383461537


async def lock_role_graph(db: AsyncSession, *, exclusive: bool = False) -> None:
    lock = func.pg_advisory_xact_lock if exclusive else func.pg_advisory_xact_lock_shared
    await db.execute(select(lock(_ROLE_GRAPH_LOCK)))


def boundary_covers(
    kind: str, boundary_organization_id: UUID | None, target_organization_id: UUID | None
) -> bool:
    if kind == "organization":
        return target_organization_id is not None and target_organization_id == boundary_organization_id
    if kind == "managed_organizations":
        return target_organization_id is not None and target_organization_id != PROVIDER_ORG_ID
    return kind == "platform" and target_organization_id is None


def _in_ids(column: Any, name: str) -> ColumnElement[bool]:
    """``column`` is one of the ids in the array parameter ``name``. An array
    keeps the statement the same for any number of ids; ``IN`` does not."""
    return column == any_(bindparam(name, type_=ARRAY(Uuid)))


def _closure(*, reverse: bool = False) -> CTE:
    """Every role in ``:role_ids`` with the roles it reaches in one direction."""
    edge = RoleInclusion
    source, target = (
        (edge.included_role_id, edge.role_id) if reverse else (edge.role_id, edge.included_role_id)
    )
    closure = select(
        Role.id.label("root_id"), Role.id.label("role_id")
    ).where(_in_ids(Role.id, "role_ids")).cte(recursive=True)
    return closure.union(
        select(closure.c.root_id, target).join_from(closure, edge, source == closure.c.role_id)
    )


# The statements below are built once and take their ids as parameters. Issuing
# a run's token executes them, and building one costs more than running it.
# Only the statement is kept: each call reads the current rows.


@cache
def _role_closure_statement(*, reverse: bool) -> Select[tuple[UUID, UUID]]:
    closure = _closure(reverse=reverse)
    return select(closure.c.root_id, closure.c.role_id)


@cache
def _role_holders_statement() -> Select[tuple[UUID, UUID]]:
    closure = _closure(reverse=True)
    return select(closure.c.root_id, UserRole.user_id).join_from(
        closure, UserRole, UserRole.role_id == closure.c.role_id
    )


@cache
def _role_permissions_statement() -> Select[tuple[UUID, str]]:
    closure = _closure()
    return (
        select(closure.c.root_id, RolePermission.permission)
        .join_from(closure, RolePermission, RolePermission.role_id == closure.c.role_id)
        .distinct()
    )


@cache
def _direct_roles_statement() -> Select[tuple[UUID, UUID, str]]:
    return (
        select(UserRole.user_id, Role.id, Role.name)
        .join(Role, UserRole.role_id == Role.id)
        .where(_in_ids(UserRole.user_id, "user_ids"))
        .order_by(Role.name, Role.id)
    )


async def role_closure(
    db: AsyncSession, ids: Iterable[UUID], *, reverse: bool = False
) -> dict[UUID, set[UUID]]:
    """Resolve every supplied root, including itself, in one direction."""
    roots = set(ids)
    if not roots:
        return {}
    rows = await db.execute(_role_closure_statement(reverse=reverse), {"role_ids": list(roots)})
    found: dict[UUID, set[UUID]] = {role_id: set() for role_id in roots}
    for root, role_id in rows:
        found[root].add(role_id)
    return found


async def direct_role_inclusion_edges(
    db: AsyncSession, role_ids: Iterable[UUID]
) -> list[tuple[UUID, UUID]]:
    ids = set(role_ids)
    if not ids:
        return []
    edge = RoleInclusion
    rows = await db.execute(
        select(edge.role_id, edge.included_role_id).where(
            or_(edge.role_id.in_(ids), edge.included_role_id.in_(ids))
        )
    )
    return [(parent, child) for parent, child in rows]


async def effective_role_holders(
    db: AsyncSession, role_ids: Iterable[UUID]
) -> dict[UUID, set[UUID]]:
    """Find direct and transitive holders; resource reach is checked separately."""
    ids = set(role_ids)
    if not ids:
        return {}
    rows = await db.execute(_role_holders_statement(), {"role_ids": list(ids)})
    holders: dict[UUID, set[UUID]] = {role_id: set() for role_id in ids}
    for root, user_id in rows:
        holders[root].add(user_id)
    return holders


async def effective_permissions_by_role(
    db: AsyncSession, ids: Iterable[UUID]
) -> dict[UUID, frozenset[str]]:
    roots = set(ids)
    if not roots:
        return {}
    rows = await db.execute(_role_permissions_statement(), {"role_ids": list(roots)})
    permissions: dict[UUID, set[str]] = {role_id: set() for role_id in roots}
    for role_id, permission in rows:
        permissions[role_id].add(permission)
    return {role_id: frozenset(values) for role_id, values in permissions.items()}


async def direct_roles_by_user(
    db: AsyncSession, user_ids: Iterable[UUID]
) -> dict[UUID, list[tuple[UUID, str]]]:
    """Direct additional assignments, used by assignment editors and identity claims."""
    ids = set(user_ids)
    if not ids:
        return {}
    rows = (await db.execute(_direct_roles_statement(), {"user_ids": list(ids)})).all()
    direct: dict[UUID, list[tuple[UUID, str]]] = {user_id: [] for user_id in ids}
    for user_id, role_id, name in rows:
        direct[user_id].append((role_id, name))
    return direct


async def direct_role_memberships(
    db: AsyncSession, user_id: UUID
) -> tuple[list[UUID], list[str]]:
    rows = (await direct_roles_by_user(db, [user_id]))[user_id]
    return [role_id for role_id, _ in rows], [name for _, name in rows]


@dataclass
class RoleMemberships:
    """One user's directly assigned and transitively included role identities."""

    direct: dict[UUID, str] = field(default_factory=dict)
    inherited: dict[UUID, str] = field(default_factory=dict)

    @classmethod
    def from_rows(cls, rows: Iterable[Sequence[Any]]) -> RoleMemberships:
        """The memberships in ``memberships_statement`` rows."""
        memberships = cls()
        for role_id, name, direct in rows:
            (memberships.direct if direct else memberships.inherited)[role_id] = name
        return memberships

    @property
    def all_role_ids(self) -> set[UUID]:
        return set(self.direct) | set(self.inherited)

    @property
    def identities(self) -> dict[UUID, str]:
        # Role identity is independent of the resource target. Permission grants
        # and reach are resolved separately at their respective boundaries.
        return self.direct | self.inherited


@cache
def memberships_statement() -> CompoundSelect:
    """One user's direct roles and transitive inclusions, for ``:user_id``."""
    edge = RoleInclusion
    user_id = bindparam("user_id")
    inherited = (
        select(edge.included_role_id.label("role_id"))
        .join_from(UserRole, edge, edge.role_id == UserRole.role_id)
        .where(UserRole.user_id == user_id)
        .cte(recursive=True)
    )
    inherited = inherited.union(
        select(edge.included_role_id)
        .join_from(inherited, edge, edge.role_id == inherited.c.role_id)
    )
    direct_query = (
        select(Role.id, Role.name, literal_column("true").label("direct"))
        .join_from(UserRole, Role, Role.id == UserRole.role_id)
        .where(UserRole.user_id == user_id)
    )
    inherited_query = select(Role.id, Role.name, literal_column("false")).join_from(
        inherited, Role, Role.id == inherited.c.role_id
    )
    return direct_query.union_all(inherited_query)


async def load_role_memberships(db: AsyncSession, user_id: UUID) -> RoleMemberships:
    """Load direct and included role identities once for a user."""
    rows = (await db.execute(memberships_statement(), {"user_id": user_id})).all()
    return RoleMemberships.from_rows(rows)


async def effective_role_memberships(
    db: AsyncSession, user_id: UUID
) -> tuple[list[UUID], list[str]]:
    roles = (await load_role_memberships(db, user_id)).identities
    ordered = sorted(roles.items(), key=lambda role: (role[1], role[0]))
    return [role_id for role_id, _ in ordered], [name for _, name in ordered]
