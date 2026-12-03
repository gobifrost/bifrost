"""Manage the direct links in the role graph."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.role_membership import direct_role_inclusion_edges, effective_permissions_by_role, lock_role_graph, role_closure
from src.models.contracts.role_assignments import RoleInclusionsResponse, RoleSummary
from src.models.orm.users import Role, RoleInclusion
from src.services.authorization.enforce import Caller
from src.services.authorization.privilege import is_privileged_principal


class RoleInclusionError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


async def describe_role_inclusions(db: AsyncSession, role_id: UUID) -> RoleInclusionsResponse:
    if await db.get(Role, role_id) is None:
        raise RoleInclusionError(404, "Role not found")
    edges = await direct_role_inclusion_edges(db, [role_id])
    includes = {child for parent, child in edges if parent == role_id}
    included_by = {parent for parent, child in edges if child == role_id}
    effective = (await role_closure(db, [role_id]))[role_id] - {role_id}
    roles = (
        await db.scalars(
            select(Role).where(Role.id.in_(includes | included_by | effective)).order_by(Role.name, Role.id)
        )
    ).all()
    summaries = [RoleSummary.model_validate(role, from_attributes=True) for role in roles]
    return RoleInclusionsResponse(
        role_id=role_id,
        includes=[role for role in summaries if role.id in includes],
        included_by=[role for role in summaries if role.id in included_by],
        effective_roles=[role for role in summaries if role.id in effective],
    )


async def change_role_inclusion(
    db: AsyncSession,
    caller: Caller,
    *,
    role_id: UUID,
    included_role_id: UUID,
    include: bool,
) -> None:
    """Add or remove one direct edge and audit the committed change."""
    from shared.account_guards import AccountGuardError, assert_roles_can_gain_privilege
    from src.services.audit import emit_audit

    if not caller.is_platform_admin:
        raise RoleInclusionError(403, "Platform Admin is required to change role inclusions")
    await lock_role_graph(db, exclusive=True)
    role = await db.get(Role, role_id)
    included_role = await db.get(Role, included_role_id)
    if role is None or included_role is None:
        raise RoleInclusionError(404, "Role not found")
    if role.is_builtin or included_role.is_builtin:
        raise RoleInclusionError(409, "Only custom roles can be included")
    edge = await db.get(RoleInclusion, (role_id, included_role_id))
    if include:
        if edge is not None:
            return
        if role_id in (await role_closure(db, [included_role_id]))[included_role_id]:
            raise RoleInclusionError(409, "This inclusion would create a role cycle")
        affected = (await role_closure(db, [role_id], reverse=True))[role_id]
        permissions = await effective_permissions_by_role(db, affected | {included_role_id})
        if is_privileged_principal(permissions[included_role_id]):
            try:
                await assert_roles_can_gain_privilege(
                    db, {role for role in affected if not is_privileged_principal(permissions[role])}
                )
            except AccountGuardError as exc:
                raise RoleInclusionError(exc.status_code, exc.detail) from exc
        db.add(RoleInclusion(role_id=role_id, included_role_id=included_role_id))
    else:
        if edge is None:
            return
        await db.delete(edge)
    await emit_audit(
        db,
        "role.inclusion_added" if include else "role.inclusion_removed",
        resource_type="role",
        resource_id=role_id,
        details={"included_role_id": str(included_role_id)},
    )
