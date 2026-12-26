"""Enforced policy decisions retain the principal and outcome used live."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, event
from sqlalchemy.ext.asyncio import AsyncSession

from shared import access_checks
from shared.identities import ensure_default_identity
from shared.policies.probe import evaluate_action
from src.core.principal import UserPrincipal
from src.models.contracts.policies import TablePolicies
from src.models.contracts.workflow_permissions import WorkflowPermissionMode
from src.models.orm.organizations import Organization
from src.models.orm.tables import Table
from src.models.orm.users import Role, User, UserRole
from src.services.access_check_policies import (
    enforced_policy_principal,
    load_policy_user_principal,
    policy_principal_at_target,
    project_policy_principal,
    record_table_policy,
)
from src.services.authorization.context import AuthorizationContext
from src.services.authorization.explain import Powers, RunUser
from src.services.authorization.runtime import RuntimeAuthority


HR_RULE = {
    "name": "hr",
    "actions": ["create"],
    "when": {"call": "has_role", "args": ["HR"]},
}
ADMIN_RULE = {
    "name": "admins",
    "actions": ["create"],
    "when": {"eq": [{"user": "is_platform_admin"}, True]},
}
AUTHORITY_RULE = {
    "name": "full-workflow-authority",
    "actions": ["create"],
    "when": {"authority": "platform_admin"},
}


def _policies(*rules: dict) -> TablePolicies:
    return TablePolicies.model_validate({"policies": list(rules)})


def _runtime_principal(user: User, *, kind: Any = "workflow_execution", registered: bool = True) -> UserPrincipal:
    context = AuthorizationContext(
        user_id=user.id,
        home_organization_id=user.organization_id,
        base_role_id=uuid4(),
        is_external=False,
        base_permissions=frozenset(),
    )
    principal = UserPrincipal(user_id=user.id, email=user.email, organization_id=user.organization_id)
    principal.runtime_authority = RuntimeAuthority(
        kind=kind,
        credential_id=uuid4(),
        run_user=RunUser(user.id, context, None, is_active=True),
        powers=Powers(WorkflowPermissionMode.FULL, ()) if registered else None,
        acting_user_id=user.id,
        organization_id=user.organization_id,
        workflow_id=uuid4() if registered else None,
        started_by_user_id=user.id,
        root_execution_id=uuid4(),
    )
    return principal


@pytest_asyncio.fixture
async def db_session(async_engine):
    async with async_engine.connect() as connection:
        transaction = await connection.begin()
        async with AsyncSession(
            bind=connection,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        ) as session:
            try:
                yield session
            finally:
                await session.rollback()
                await transaction.rollback()


@pytest_asyncio.fixture
async def world(db_session: AsyncSession):
    org = Organization(name=f"Policy Org {uuid4().hex[:8]}", created_by="policy-test")
    db_session.add(org)
    await db_session.flush()
    await ensure_default_identity(db_session, org)
    original = User(email=f"{uuid4()}@policy.example", name="Original", organization_id=org.id)
    actor = User(email=f"{uuid4()}@policy.example", name="Actor", organization_id=org.id)
    hr = Role(name=f"HR-{uuid4().hex[:8]}", created_by="policy-test")
    table = Table(name=f"policy_{uuid4().hex[:8]}", organization_id=org.id)
    db_session.add_all([original, actor, hr, table])
    await db_session.flush()
    db_session.add(UserRole(user_id=actor.id, role_id=hr.id, assigned_by="policy-test"))
    await db_session.flush()
    return {"org": org, "original": original, "actor": actor, "table": table, "hr": hr}


async def test_actual_policy_denial_is_recorded_as_enforced(db_session, world) -> None:
    policies = _policies(HR_RULE)
    principal = UserPrincipal(
        user_id=world["original"].id,
        email=world["original"].email,
        organization_id=world["org"].id,
        name="Original",
    )
    token = access_checks.collect_run(uuid4(), principal.user_id, None)
    try:
        await record_table_policy(
            db_session,
            world["table"],
            policies,
            principal,
            action="create",
            allowed=False,
        )
        collector = access_checks.current()
        assert collector is not None
        [note] = collector.notes
    finally:
        access_checks.stop_collecting(token)

    assert note.facts["enforced"] is True
    assert note.facts["today"] is note.facts["model"] is False
    assert note.facts["missing"] == ["role:HR"]
    assert note.decision is not None
    assert note.decision[1].outcome == "failure"


async def test_full_policy_authority_admits_admin_rules_without_a_role_or_actor_role(
    db_session, world
) -> None:
    context = AuthorizationContext(
        user_id=world["original"].id,
        home_organization_id=world["org"].id,
        base_role_id=uuid4(),
        is_external=False,
        base_permissions=frozenset(),
    )
    principal = UserPrincipal(
        user_id=world["actor"].id,
        email=world["actor"].email,
        organization_id=world["org"].id,
        name="Actor",
    )
    principal.runtime_authority = RuntimeAuthority(
        kind="workflow_execution",
        credential_id=uuid4(),
        run_user=RunUser(world["original"].id, context, None, is_active=True),
        powers=Powers(WorkflowPermissionMode.FULL, ()),
        acting_user_id=world["actor"].id,
        organization_id=world["org"].id,
        workflow_id=uuid4(),
        started_by_user_id=world["original"].id,
        root_execution_id=uuid4(),
    )

    policy_principal = await enforced_policy_principal(db_session, principal)

    assert policy_principal.user_id == world["original"].id
    assert policy_principal.role_ids == []
    assert policy_principal.is_superuser is False
    assert evaluate_action("create", _policies(AUTHORITY_RULE), {}, policy_principal)
    assert evaluate_action("create", _policies(ADMIN_RULE), {}, policy_principal)
    assert not evaluate_action("create", _policies(HR_RULE), {}, policy_principal)


@pytest.mark.parametrize(
    "kind, registered, allowed",
    [
        ("workflow_execution", True, True),
        ("workflow_execution", False, False),
        ("agent_run", True, False),
        ("service_attempt", True, False),
    ],
)
async def test_only_registered_workflow_runs_match_workflow_rules(
    db_session, world, kind, registered, allowed,
) -> None:
    user = world["original"]
    principal = _runtime_principal(user, kind=kind, registered=registered)
    projected = await policy_principal_at_target(db_session, principal, user.organization_id)
    policies = _policies({"name": "runs", "actions": ["create"], "when": {"authority": "workflow"}})
    assert evaluate_action("create", policies, {}, projected) is allowed


async def test_target_projection_keeps_full_authority_and_scopes_roles(
    db_session, world, monkeypatch
) -> None:
    from src.services import access_check_policies

    target = world["org"].id
    inherited_role = uuid4()
    principal = UserPrincipal(
        user_id=world["original"].id,
        email=world["original"].email,
        organization_id=target,
        role_ids=[uuid4()],
        role_names=["stale"],
        policy_authorities=frozenset({"platform_admin"}),
    )
    principal.claims = {"stale_scope": ["old"]}  # type: ignore[attr-defined]

    async def memberships(_db, user_id):
        assert user_id == principal.user_id
        return [inherited_role], ["Inherited"]

    monkeypatch.setattr(access_check_policies, "effective_role_memberships", memberships)
    projected = await project_policy_principal(db_session, principal, target)

    assert projected is not principal
    assert projected.role_ids == [inherited_role]
    assert projected.role_names == projected.roles == ["Inherited"]
    assert projected.policy_authorities == frozenset({"platform_admin"})
    assert projected.claims == {}
    assert principal.role_names == ["stale"]
    assert principal.claims == {"stale_scope": ["old"]}


async def test_direct_policy_success_does_not_create_an_access_check(db_session, world) -> None:
    principal = UserPrincipal(
        user_id=world["original"].id,
        email=world["original"].email,
        organization_id=world["org"].id,
        name="Original",
    )
    token = access_checks.collect_person(principal.user_id)
    assert token is not None
    try:
        await record_table_policy(
            db_session,
            world["table"],
            _policies(HR_RULE),
            principal,
            action="create",
            allowed=True,
        )
        collector = access_checks.current()
        assert collector is not None
        assert collector.notes == []
    finally:
        access_checks.stop_collecting(token)


async def test_bulk_decisions_load_the_run_user_once_per_request(
    db_session, world, monkeypatch
) -> None:
    from src.services import access_check_policies

    loads: list[object] = []
    real_load = access_check_policies.load_run_user

    async def counting_load(db, user_id):
        loads.append(user_id)
        return await real_load(db, user_id)

    monkeypatch.setattr(access_check_policies, "load_run_user", counting_load)
    principal = UserPrincipal(
        user_id=world["original"].id,
        email=world["original"].email,
        organization_id=world["org"].id,
        name="Original",
    )
    token = access_checks.collect_run(uuid4(), principal.user_id, None)
    try:
        for allowed in (False, True, False):
            await record_table_policy(
                db_session,
                world["table"],
                _policies(HR_RULE),
                principal,
                action="create",
                allowed=allowed,
            )
        collector = access_checks.current()
        assert collector is not None
        notes = list(collector.notes)
    finally:
        access_checks.stop_collecting(token)

    assert loads == [principal.user_id]
    assert [n.facts["today"] for n in notes] == [False, True, False]


async def test_verified_runtime_recording_reuses_its_verified_policy_subject(
    db_session, world, monkeypatch
) -> None:
    """Recording keeps the enforcement trace without reloading runtime facts."""
    from src.services import access_check_policies

    context = AuthorizationContext(
        user_id=world["original"].id,
        home_organization_id=world["org"].id,
        base_role_id=uuid4(),
        is_external=False,
        base_permissions=frozenset(),
    )
    runtime = UserPrincipal(
        user_id=world["original"].id,
        email=world["original"].email,
        organization_id=world["org"].id,
        name="Original",
    )
    runtime.runtime_authority = RuntimeAuthority(
        kind="workflow_execution",
        credential_id=uuid4(),
        run_user=RunUser(world["original"].id, context, None, is_active=True),
        powers=Powers(WorkflowPermissionMode.FULL, ()),
        acting_user_id=world["original"].id,
        organization_id=world["org"].id,
        workflow_id=uuid4(),
        started_by_user_id=world["original"].id,
        root_execution_id=uuid4(),
    )
    current_policy_principal = await enforced_policy_principal(db_session, runtime)

    async def unexpected_run_user_load(*_args, **_kwargs):
        raise AssertionError("recording reloaded the verified run user")

    async def unexpected_powers_load(*_args, **_kwargs):
        raise AssertionError("recording reloaded the verified workflow powers")

    monkeypatch.setattr(access_check_policies, "load_run_user", unexpected_run_user_load)
    monkeypatch.setattr(access_check_policies, "load_powers", unexpected_powers_load)
    token = access_checks.start_collecting(
        {"credential_kind": "workflow_execution", "sub": str(runtime.runtime_authority.credential_id)},
        principal=runtime,
    )
    try:
        await record_table_policy(
            db_session,
            world["table"],
            _policies(AUTHORITY_RULE),
            current_policy_principal,
            action="create",
            allowed=True,
        )
        collector = access_checks.current()
        assert collector is not None
        [note] = collector.notes
    finally:
        access_checks.stop_collecting(token)

    assert note.decision is not None
    assert note.decision[1].outcome == "success"
    assert note.facts["today"] is note.facts["model"] is True


async def test_a_run_users_policy_facts_are_one_current_read(db_session, world) -> None:
    """Each table call decides from this read, so it is one statement and it
    sees a role change at once, without the role cache."""
    execution = _runtime_principal(world["actor"])
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_rest) -> None:
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        before = await policy_principal_at_target(db_session, execution, world["org"].id)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert len(statements) == 1
    assert (before.user_id, before.email, before.organization_id) == (
        world["actor"].id, world["actor"].email, world["org"].id,
    )
    assert world["hr"].name in before.role_names
    assert before.is_superuser is False

    await db_session.execute(delete(UserRole).where(UserRole.user_id == world["actor"].id))
    after = await policy_principal_at_target(db_session, execution, world["org"].id)
    assert world["hr"].name not in after.role_names


async def test_a_run_user_without_roles_or_who_is_gone(db_session, world) -> None:
    assert await load_policy_user_principal(db_session, uuid4(), frozenset()) is None

    await db_session.execute(delete(UserRole).where(UserRole.user_id == world["original"].id))
    principal = await load_policy_user_principal(db_session, world["original"].id, frozenset())

    assert principal is not None
    assert (principal.role_ids, principal.role_names, principal.is_superuser) == ([], [], False)
