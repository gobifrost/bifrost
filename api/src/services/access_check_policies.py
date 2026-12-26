"""Policy principals and enforced policy-decision recording.

Live table and file checks evaluate one policy principal. The recorder keeps
that exact outcome and its missing role/claim diagnostics before a mutation;
it never evaluates the policy again. ``load_policy_principal`` remains for
the historical "Test Again Now" reader.
"""

from __future__ import annotations

import copy
from functools import cache
from typing import Any
from uuid import UUID

from sqlalchemy import Select, bindparam, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from shared import access_checks
from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID
from shared.claims.registry import referenced_claim_names
from shared.role_membership import RoleMemberships, effective_role_memberships, memberships_statement
from shared.role_cache import get_user_roles
from src.core.principal import UserPrincipal
from src.models.contracts.policies import FilePolicies, TablePolicies
from src.models.orm.executions import Execution
from src.models.contracts.workflow_permissions import WorkflowPermissionMode
from src.models.orm.organizations import Organization
from src.models.orm.tables import Table
from src.models.orm.users import User
from src.services.authorization.explain import check_policy, load_powers, load_run_user
from src.services.authorization.runtime import RuntimeAuthority


async def load_policy_principal(
    db: AsyncSession, run_user_id: UUID, execution_id: UUID | None
) -> UserPrincipal | None:
    """``run_user_id`` as a policy principal; None when the user is gone.

    Execution policy authority comes from the execution row, not the token's
    workflow lineage claim. A missing execution has no workflow authority.
    """
    run_user = await load_run_user(db, run_user_id)
    if run_user is None:
        return None
    execution = None if execution_id is None else await db.get(Execution, execution_id)
    powers = (
        None
        if execution is None or execution.workflow_id is None
        else await load_powers(db, execution.workflow_id)
    )
    email, is_external, is_provider = (
        await db.execute(
            select(User.email, User.is_external, Organization.is_provider)
            .outerjoin(Organization, Organization.id == User.organization_id)
            .where(User.id == run_user.user_id)
        )
    ).one()
    role_ids, role_names = await get_user_roles(run_user.user_id, db)
    return UserPrincipal(
        user_id=run_user.user_id,
        email=email,
        organization_id=run_user.home,
        # The policy admin predicate is role membership, never workflow powers.
        is_superuser=PLATFORM_ADMIN_ROLE_ID in role_ids,
        is_provider_org=bool(is_provider),
        is_external=bool(is_external),
        role_ids=list(role_ids),
        role_names=list(role_names),
        policy_authorities=(
            frozenset({"platform_admin"})
            if powers is not None and powers.mode is WorkflowPermissionMode.FULL
            else frozenset()
        ),
    )


async def enforced_policy_principal(
    db: AsyncSession, principal: UserPrincipal
) -> UserPrincipal:
    """Return the original user facts used to enforce table/file policies.

    A typed runtime credential is authenticated as a transport identity, but
    policy predicates always see the durable runtime's run user. Full workflow
    authority is represented only by the policy authority token; it never
    invents role membership or changes the user's admin fact.
    """
    runtime = getattr(principal, "runtime_authority", None)
    if runtime is None:
        return principal
    enforced, _memberships = await _load_run_user_principal(db, runtime)
    return enforced


async def _load_run_user_principal(
    db: AsyncSession, runtime: RuntimeAuthority
) -> tuple[UserPrincipal, RoleMemberships]:
    full = (
        runtime.kind in {"workflow_execution", "service_attempt"}
        and runtime.powers is not None
        and runtime.powers.mode is WorkflowPermissionMode.FULL
    )
    loaded = await _load_policy_user(
        db,
        runtime.run_user.user_id,
        frozenset({"platform_admin"}) if full else frozenset(),
    )
    if loaded is None:
        raise LookupError("the runtime's run user no longer exists")
    return loaded


async def project_policy_principal(
    db: AsyncSession,
    principal: UserPrincipal,
    organization_id: UUID | None,
    *,
    memberships: RoleMemberships | None = None,
) -> UserPrincipal:
    """Project durable policy-role facts for one resource target.

    Direct and included role identities are independent of the target. The copy
    retains runtime policy authority (including Full workflow authority) without mutating the caller's
    transport principal.
    """
    if memberships is None:
        role_ids, role_names = await effective_role_memberships(
            db, principal.user_id
        )
    else:
        role_ids, role_names = _by_name(memberships.identities)
    projected = copy.copy(principal)
    projected.role_ids = role_ids
    projected.role_names = role_names
    projected.roles = list(role_names)
    # Claims can be target- and Solution-scoped. Never retain a cached value
    # from the transport principal or another policy target.
    projected.claims = {}  # type: ignore[attr-defined]
    return projected


def _by_name(roles: dict[UUID, str]) -> tuple[list[UUID], list[str]]:
    ordered = sorted(roles.items(), key=lambda role: (role[1], role[0]))
    return [role_id for role_id, _ in ordered], [name for _, name in ordered]


async def policy_principal_at_target(
    db: AsyncSession,
    principal: UserPrincipal,
    organization_id: UUID | None,
) -> UserPrincipal:
    """Project the table caller, retaining verified workflow origin across run-as."""
    runtime = principal.runtime_authority
    if runtime is None:
        return await project_policy_principal(db, principal, organization_id)
    enforced, memberships = await _load_run_user_principal(db, runtime)
    projected = await project_policy_principal(
        db, enforced, organization_id, memberships=memberships
    )
    # Inline executions have no registered workflow. Services and agents can
    # carry a workflow ID for permissions without being workflow executions.
    if runtime.kind == "workflow_execution" and runtime.workflow_id is not None:
        projected.policy_authorities = projected.policy_authorities | {"workflow"}
    return projected


async def load_policy_user_principal(
    db: AsyncSession, user_id: UUID, policy_authorities: frozenset[str]
) -> UserPrincipal | None:
    """``user_id``'s current policy facts with ``policy_authorities``; None when gone.

    The same facts :func:`enforced_policy_principal` builds for a runtime's
    run user, for deferred work (a ``files.move`` job) that enforces a policy
    for the user who requested it.
    """
    loaded = await _load_policy_user(db, user_id, policy_authorities)
    return None if loaded is None else loaded[0]


@cache
def _policy_user_statement() -> Select[Any]:
    """User ``:user_id``'s home facts, on one row per role they hold."""
    roles = memberships_statement().subquery()
    return (
        select(
            User.organization_id, User.email, User.is_external, Organization.is_provider,
            roles.c.id, roles.c.name, roles.c.direct,
        )
        .outerjoin(Organization, Organization.id == User.organization_id)
        .outerjoin(roles, true())
        .where(User.id == bindparam("user_id"))
    )


async def _load_policy_user(
    db: AsyncSession, user_id: UUID, policy_authorities: frozenset[str]
) -> tuple[UserPrincipal, RoleMemberships] | None:
    """``user_id``'s policy facts and role memberships, read together from the
    database: a workflow's every table call decides from them."""
    rows = (await db.execute(_policy_user_statement(), {"user_id": user_id})).all()
    if not rows:
        return None
    home, email, is_external, is_provider = rows[0][:4]
    memberships = RoleMemberships.from_rows(row[4:] for row in rows if row[4] is not None)
    role_ids, role_names = _by_name(memberships.direct)
    principal = UserPrincipal(
        user_id=user_id,
        email=email,
        organization_id=home,
        is_superuser=PLATFORM_ADMIN_ROLE_ID in memberships.direct,
        is_provider_org=bool(is_provider),
        is_external=bool(is_external),
        role_ids=role_ids,
        role_names=role_names,
        policy_authorities=policy_authorities,
    )
    return principal, memberships


def _has_role_args(node: Any, found: set[str]) -> None:
    node = getattr(node, "root", node)
    if isinstance(node, dict):
        if node.get("call") == "has_role":
            found.update(arg for arg in node.get("args", []) if isinstance(arg, str))
        for value in node.values():
            _has_role_args(value, found)
    elif isinstance(node, list):
        for value in node:
            _has_role_args(value, found)


def _missing(policies: TablePolicies | FilePolicies, principal: UserPrincipal) -> list[str]:
    roles: set[str] = set()
    claims: set[str] = set()
    for policy in policies.policies:
        when = getattr(policy, "when", None)
        if when is not None:
            _has_role_args(when, roles)
            claims |= referenced_claim_names(when)
    held = set(principal.role_names) | {str(role_id) for role_id in principal.role_ids}
    resolved = getattr(principal, "claims", None) or {}
    return [f"role:{name}" for name in sorted(roles - held)] + [
        f"claim:{name}" for name in sorted(claims) if resolved.get(name) in (None, [])
    ]


async def _record_policy(
    db: AsyncSession,
    *,
    organization_id: UUID | None,
    policies: TablePolicies | FilePolicies,
    principal: UserPrincipal,
    allowed: bool,
    facts: dict[str, Any],
) -> None:
    """Record the already-enforced policy outcome without re-evaluating it."""
    collector = access_checks.current()
    if collector is None or collector.direct:
        return
    if collector.run_user_id is None:
        access_checks.note("policy", organization_id, enforced=True, **facts)
        return
    # Loaded once per request: a bulk call (a 500-item files.move enqueue)
    # records up to three file decisions per item.
    if access_checks.POLICY_RECORD_SUBJECT_CACHE_KEY not in collector.cache:
        loaded_user = await load_run_user(db, collector.run_user_id)
        loaded_powers = (
            None
            if loaded_user is None or collector.workflow_id is None
            else await load_powers(db, collector.workflow_id)
        )
        collector.cache[access_checks.POLICY_RECORD_SUBJECT_CACHE_KEY] = (
            loaded_user,
            loaded_powers,
        )
    run_user, powers = collector.cache[access_checks.POLICY_RECORD_SUBJECT_CACHE_KEY]
    if run_user is None:
        access_checks.note("policy", organization_id, enforced=True, **facts)
        return
    access_checks.note_decision(
        "policy",
        organization_id,
        run_user=run_user,
        trace=check_policy(
            run_user,
            powers,
            today=allowed,
            model=allowed,
            missing=_missing(policies, principal),
        ),
        **facts,
    )


async def record_table_policy(
    db: AsyncSession,
    table: Table,
    policies: TablePolicies,
    principal: UserPrincipal,
    *,
    action: str,
    allowed: bool,
    hidden: int | None = None,
    returned: int | None = None,
) -> None:
    """Record a table decision that the caller has already enforced."""
    facts: dict[str, Any] = {
        "table": str(table.id),
        "action": action,
        "today": allowed,
        "model": allowed,
        "missing": _missing(policies, principal),
    }
    if hidden is not None:
        facts["hidden"] = hidden
    if returned is not None:
        facts["returned"] = returned
    await _record_policy(
        db,
        organization_id=table.organization_id,
        policies=policies,
        principal=principal,
        allowed=allowed,
        facts=facts,
    )


async def record_file_policy(
    db: AsyncSession,
    *,
    organization_id: UUID | None,
    location: str,
    path: str,
    solution_id: UUID | None,
    action: str,
    policies: FilePolicies,
    principal: UserPrincipal,
    allowed: bool,
) -> None:
    """Record a file decision that the caller has already enforced."""
    facts = {
        "location": location,
        "path": path,
        "action": action,
        "solution_id": str(solution_id) if solution_id else None,
        "today": allowed,
        "model": allowed,
        "missing": _missing(policies, principal),
    }
    await _record_policy(
        db,
        organization_id=organization_id,
        policies=policies,
        principal=principal,
        allowed=allowed,
        facts=facts,
    )
