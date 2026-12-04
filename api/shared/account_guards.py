"""Account invariants shared by every account and role mutation path."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID
from src.services.authorization.privilege import is_privileged_principal


LAST_ACTIVE_PLATFORM_ADMIN_MESSAGE = "At least one active person must hold the Platform Admin role"
EXTERNAL_PRIVILEGED_ROLE_MESSAGE = "External users cannot hold privileged roles"
IDENTITY_PROVIDER_PRIVILEGED_ROLE_MESSAGE = (
    "Identity-provider-managed roles cannot gain privileged access"
)


class AccountGuardError(Exception):
    """An account invariant would be violated by a requested mutation."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.status_code = 409
        self.detail = detail


async def refuse_last_active_platform_admin_removal(
    session: AsyncSession, removing_user_ids: Iterable[UUID]
) -> None:
    """Refuse removing the final active human Platform Admin.

    Locking the stable Platform Admin role serializes the operations before a
    fresh query observes active assignments. Identities and service accounts
    have ``identity_kind`` set and therefore never count toward this invariant.
    """
    from src.models import User as UserORM
    from src.models import UserRole as UserRoleORM

    removing = set(removing_user_ids)
    if not removing:
        return
    await _lock_roles(session, {PLATFORM_ADMIN_ROLE_ID})
    rows = await session.execute(
        select(UserRoleORM.user_id)
        .join(UserORM, UserORM.id == UserRoleORM.user_id)
        .where(
            UserRoleORM.role_id == PLATFORM_ADMIN_ROLE_ID,
            UserORM.is_active.is_(True),
            UserORM.is_system.is_(False),
            UserORM.identity_kind.is_(None),
        )
    )
    from shared.sso_policy import validate_recovery_admin
    from src.services.oauth_config_service import OAuthConfigService, OAuthLoginPreferenceError

    try:
        await validate_recovery_admin(
            session, await OAuthConfigService(session).get_login_preference(), removing
        )
    except OAuthLoginPreferenceError as exc:
        raise AccountGuardError(str(exc)) from None
    active_people = set(rows.scalars())
    if active_people & removing and active_people <= removing:
        raise AccountGuardError(LAST_ACTIVE_PLATFORM_ADMIN_MESSAGE)


async def assert_user_can_be_external(session: AsyncSession, user_id: UUID) -> None:
    """Refuse an external transition when the person already holds privilege.

    Taking the user lock first matches role assignment writes. Role locks then
    serialize this check against permission-set edits on every held role.
    """
    from src.models import User as UserORM
    from src.models import UserRole as UserRoleORM

    base_role_id = await session.scalar(
        select(UserORM.base_role_id).where(UserORM.id == user_id).with_for_update()
    )
    if base_role_id is None:
        return
    role_ids = {
        base_role_id,
        *(
            await session.execute(
                select(UserRoleORM.role_id).where(UserRoleORM.user_id == user_id)
            )
        ).scalars(),
    }
    await share_lock_roles(session, role_ids)
    if await _roles_are_privileged(session, role_ids):
        raise AccountGuardError(EXTERNAL_PRIVILEGED_ROLE_MESSAGE)


async def assert_role_assignment_allowed_for_user(
    session: AsyncSession, *, user_id: UUID, role_id: UUID
) -> None:
    """Refuse granting a privileged role to an external user.

    Holding the user row lock prevents a concurrent external transition from
    observing a stale non-external account. The role lock serializes this
    decision against a concurrent permission-set elevation.
    """
    from src.models import User as UserORM

    is_external = await session.scalar(
        select(UserORM.is_external).where(UserORM.id == user_id).with_for_update()
    )
    if not is_external:
        return
    await share_lock_roles(session, {role_id})
    if await _roles_are_privileged(session, {role_id}):
        raise AccountGuardError(EXTERNAL_PRIVILEGED_ROLE_MESSAGE)


async def assert_role_permissions_allowed(
    session: AsyncSession, *, role_id: UUID, permissions: frozenset[str]
) -> None:
    """Refuse adding privileged permissions to a role external users hold.

    External transitions and assignments take this same role lock before
    writing. Query holders only after acquiring it, so a mutation that commits
    while we wait is included in the decision. No user locks are needed here.
    """
    from shared.role_membership import (
        effective_permissions_by_role,
        lock_role_graph,
        role_closure,
    )

    # A permission change can elevate every role that includes ``role``.
    # Keep that relation stable before locking the affected role rows.
    await lock_role_graph(session)
    affected_by_root = await role_closure(session, {role_id}, reverse=True)
    affected = affected_by_root.get(role_id, {role_id})
    await _lock_roles(session, affected)
    external_holders = await _external_role_holders(session, role_id)
    current = await _role_permissions(session, {role_id})
    added = permissions - current
    # Preserve the direct-role rule: an external direct holder prevents any
    # newly added privileged permission, even if the role was already
    # privileged through another grant.
    if is_privileged_principal(added) and external_holders:
        raise AccountGuardError(EXTERNAL_PRIVILEGED_ROLE_MESSAGE)

    effective = await effective_permissions_by_role(session, affected)
    newly_privileged = {
        root_id
        for root_id, held in effective.items()
        if not is_privileged_principal(held)
        and is_privileged_principal(held | permissions)
    }
    if newly_privileged:
        await assert_roles_can_gain_privilege(session, newly_privileged)


async def assert_roles_can_gain_privilege(
    session: AsyncSession, role_ids: Iterable[UUID]
) -> None:
    """Refuse newly privileged roles with protected managed consumers.

    Callers pass only roots whose effective permission sets transition from
    ordinary to privileged.  Direct permission edits retain their stricter
    per-added-permission check above; inclusion writes use this helper for
    the roots they have established as newly privileged.
    """
    from shared.base_role_defaults import default_base_role_reference_count
    from shared.role_membership import lock_role_graph

    roots = set(role_ids)
    if not roots:
        return
    await lock_role_graph(session)
    for role_id in sorted(roots, key=str):
        if await _external_role_holders(session, role_id):
            raise AccountGuardError(EXTERNAL_PRIVILEGED_ROLE_MESSAGE)
        if await default_base_role_reference_count(session, role_id=role_id):
            raise AccountGuardError("A configured default base role cannot grant privileged access")
    if await _identity_provider_managed_role_ids(session, roots):
        raise AccountGuardError(IDENTITY_PROVIDER_PRIVILEGED_ROLE_MESSAGE)


async def _lock_roles(session: AsyncSession, role_ids: Iterable[UUID]) -> None:
    from src.models import Role as RoleORM
    from shared.role_membership import lock_role_graph

    ids = sorted(set(role_ids), key=str)
    if ids:
        await lock_role_graph(session)
        await session.execute(
            select(RoleORM.id)
            .where(RoleORM.id.in_(ids))
            .order_by(RoleORM.id)
            .with_for_update()
        )


async def share_lock_roles(session: AsyncSession, role_ids: Iterable[UUID]) -> None:
    """Share-lock roles to read their permissions. A permission edit locks
    its role for update (:func:`assert_role_permissions_allowed`), so it
    waits for the reader; readers don't wait for each other, and a reader
    never needs to upgrade, which two readers of one role would deadlock on.
    """
    from shared.role_membership import lock_role_graph, role_closure
    from src.models import Role as RoleORM

    roots = set(role_ids)
    if not roots:
        return
    await lock_role_graph(session)
    closure = await role_closure(session, roots)
    ids = set().union(*closure.values())
    if ids:
        await session.execute(
            select(RoleORM.id)
            .where(RoleORM.id.in_(ids))
            .order_by(RoleORM.id)
            .with_for_update(read=True)
        )


async def _external_role_holders(session: AsyncSession, role_id: UUID) -> set[UUID]:
    from src.models import User as UserORM
    from src.models import UserRole as UserRoleORM

    rows = await session.execute(
        select(UserORM.id)
        .outerjoin(
            UserRoleORM,
            (UserRoleORM.user_id == UserORM.id) & (UserRoleORM.role_id == role_id),
        )
        .where(
            UserORM.is_external.is_(True),
            or_(UserORM.base_role_id == role_id, UserRoleORM.role_id == role_id),
        )
    )
    return set(rows.scalars())


async def _identity_provider_managed_role_ids(
    session: AsyncSession, role_ids: set[UUID]
) -> set[UUID]:
    """Role roots managed by a current mapping or a pending SCIM assignment."""
    from src.models.orm.identity_providers import (
        IdentityProviderGroupMapping,
        IdentityProviderGroupRole,
    )
    from src.models import UserRole as UserRoleORM

    mapped = select(IdentityProviderGroupRole.role_id).join(
        IdentityProviderGroupMapping,
        IdentityProviderGroupMapping.group_id == IdentityProviderGroupRole.group_id,
    ).where(IdentityProviderGroupRole.role_id.in_(role_ids))
    owned = select(UserRoleORM.role_id).where(
        UserRoleORM.role_id.in_(role_ids),
        UserRoleORM.identity_provider_id.is_not(None),
    )
    rows = await session.execute(mapped.union(owned))
    return set(rows.scalars())


async def _role_permissions(session: AsyncSession, role_ids: Iterable[UUID]) -> frozenset[str]:
    from src.models import RolePermission as RolePermissionORM

    ids = set(role_ids)
    if not ids:
        return frozenset()
    rows = await session.execute(
        select(RolePermissionORM.permission).where(RolePermissionORM.role_id.in_(ids))
    )
    return frozenset(rows.scalars())


async def _roles_are_privileged(session: AsyncSession, role_ids: Iterable[UUID]) -> bool:
    from shared.role_membership import effective_permissions_by_role

    permissions = await effective_permissions_by_role(session, role_ids)
    return any(is_privileged_principal(held) for held in permissions.values())
