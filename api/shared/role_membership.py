"""Database-backed role membership and permission resolution."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from uuid import UUID

from sqlalchemy import CompoundSelect, and_, bindparam, func, null, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.selectable import CTE

from src.core.constants import PROVIDER_ORG_ID
from src.models.orm.users import Role, RoleInclusion, RolePermission, UserRole, UserRoleBoundary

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


def _closure(role_ids: set[UUID], *, reverse: bool = False) -> CTE:
    edge = RoleInclusion
    source, target = (
        (edge.included_role_id, edge.role_id) if reverse else (edge.role_id, edge.included_role_id)
    )
    closure = select(
        Role.id.label("root_id"), Role.id.label("role_id")
    ).where(Role.id.in_(role_ids)).cte(recursive=True)
    return closure.union(
        select(closure.c.root_id, target).join_from(closure, edge, source == closure.c.role_id)
    )


async def role_closure(
    db: AsyncSession, ids: Iterable[UUID], *, reverse: bool = False
) -> dict[UUID, set[UUID]]:
    """Resolve every supplied root, including itself, in one direction."""
    roots = set(ids)
    if not roots:
        return {}
    closure = _closure(roots, reverse=reverse)
    rows = await db.execute(select(closure.c.root_id, closure.c.role_id))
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
    db: AsyncSession, role_ids: Iterable[UUID], organization_id: UUID | None
) -> dict[UUID, set[UUID]]:
    """Find direct holders and members who inherit a role at this target."""
    ids = set(role_ids)
    if not ids:
        return {}
    closure = _closure(ids, reverse=True)
    rows = await db.execute(
        select(closure.c.root_id, UserRole.role_id, UserRole.user_id, UserRoleBoundary.kind, UserRoleBoundary.organization_id)
        .join_from(closure, UserRole, UserRole.role_id == closure.c.role_id)
        .outerjoin(UserRoleBoundary, and_(
            UserRoleBoundary.user_id == UserRole.user_id,
            UserRoleBoundary.role_id == UserRole.role_id,
        ))
    )
    holders: dict[UUID, set[UUID]] = {role_id: set() for role_id in ids}
    for root, assigned, user_id, kind, scope in rows:
        if root == assigned or (kind is not None and boundary_covers(kind, scope, organization_id)):
            holders[root].add(user_id)
    return holders


async def effective_permissions_by_role(
    db: AsyncSession, ids: Iterable[UUID]
) -> dict[UUID, frozenset[str]]:
    roots = set(ids)
    if not roots:
        return {}
    closure = _closure(roots)
    rows = await db.execute(
        select(closure.c.root_id, RolePermission.permission)
        .join_from(closure, RolePermission, RolePermission.role_id == closure.c.role_id)
        .distinct()
    )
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
    rows = (
        await db.execute(
            select(UserRole.user_id, Role.id, Role.name)
            .join(Role, UserRole.role_id == Role.id)
            .where(UserRole.user_id.in_(ids))
            .order_by(Role.name, Role.id)
        )
    ).all()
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
    """One user's direct identities and inherited identities with their boundaries."""

    direct: dict[UUID, str] = field(default_factory=dict)
    inherited: dict[tuple[str, UUID | None], dict[UUID, str]] = field(default_factory=dict)

    @property
    def all_role_ids(self) -> set[UUID]:
        return set(self.direct).union(*self.inherited.values())

    def at_target(self, organization_id: UUID | None) -> dict[UUID, str]:
        roles = self.direct.copy()
        for (kind, scope), inherited in self.inherited.items():
            if boundary_covers(kind, scope, organization_id):
                roles.update(inherited)
        return roles


@cache
def _memberships_statement() -> CompoundSelect:
    """One user's direct roles and boundary-inherited roles, for ``:user_id``.

    Built on first use and shared: constructing the recursive CTE costs more
    CPU than running it, and this runs for every policy-checked request."""
    edge = RoleInclusion
    boundary = UserRoleBoundary
    user_id = bindparam("user_id")
    inherited = (
        select(edge.included_role_id.label("role_id"), boundary.kind, boundary.organization_id)
        .join_from(boundary, edge, edge.role_id == boundary.role_id)
        .where(boundary.user_id == user_id)
        .cte(recursive=True)
    )
    inherited = inherited.union(
        select(edge.included_role_id, inherited.c.kind, inherited.c.organization_id)
        .join_from(inherited, edge, edge.role_id == inherited.c.role_id)
    )
    direct_query = (
        select(Role.id, Role.name, null(), null())
        .join_from(UserRole, Role, Role.id == UserRole.role_id)
        .where(UserRole.user_id == user_id)
    )
    inherited_query = select(
        Role.id, Role.name, inherited.c.kind, inherited.c.organization_id
    ).join_from(inherited, Role, Role.id == inherited.c.role_id)
    return direct_query.union_all(inherited_query)


async def load_role_memberships(db: AsyncSession, user_id: UUID) -> RoleMemberships:
    """Load once, then project membership at each resource target."""
    rows = (await db.execute(_memberships_statement(), {"user_id": user_id})).all()
    memberships = RoleMemberships()
    for role_id, name, kind, organization_id in rows:
        if kind is None:
            memberships.direct[role_id] = name
        else:
            memberships.inherited.setdefault((kind, organization_id), {})[role_id] = name
    return memberships


async def effective_role_memberships(
    db: AsyncSession, user_id: UUID, organization_id: UUID | None
) -> tuple[list[UUID], list[str]]:
    roles = (await load_role_memberships(db, user_id)).at_target(organization_id)
    ordered = sorted(roles.items(), key=lambda role: (role[1], role[0]))
    return [role_id for role_id, _ in ordered], [name for _, name in ordered]
