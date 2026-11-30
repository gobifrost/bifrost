"""Focused policy tests for Agent and AgentRun authorization."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from shared.builtin_roles import USER_ROLE_ID
from src.core.principal import UserPrincipal
from src.models.enums import AgentAccessLevel
from src.services.agent_write_policy import can_read_agent, can_write_agent
from src.services.authorization.context import (
    AuthorizationContext,
    Boundary,
    BoundaryKind,
    RoleGrant,
)
from src.services.authorization.enforce import Caller, PermissionDenied


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", ["home", "foreign", "revoked"])
async def test_chat_execution_uses_current_home_organization_grant(grant):
    from src.services.authorization.agent_runtime import (
        AgentRuntimeAuthorizationError,
        authorize_chat_execution,
    )

    home = uuid4()
    stale = _caller(
        original_user_id=uuid4(), home=home,
        permissions=frozenset({"chat.execute"}), boundary=home,
    )
    refreshed = _caller(
        original_user_id=stale.ctx.user_id, home=home,
        permissions=frozenset({"chat.execute"}) if grant != "revoked" else frozenset(),
        boundary=home if grant == "home" else uuid4(),
    )
    with patch(
        "src.services.authorization.agent_runtime.refresh_caller",
        new=AsyncMock(return_value=refreshed),
    ):
        if grant == "home":
            assert await authorize_chat_execution(None, stale) is refreshed
        else:
            with pytest.raises(AgentRuntimeAuthorizationError):
                await authorize_chat_execution(None, stale)


def _caller(
    *,
    original_user_id,
    home,
    permissions=frozenset(),
    boundary=None,
    original_external=False,
    actor_external=False,
):
    grants = () if boundary is None else (
        RoleGrant(uuid4(), permissions, (Boundary(BoundaryKind.ORGANIZATION, boundary),)),
    )
    return Caller(
        UserPrincipal(
            user_id=uuid4(),
            email="runner@contoso.example",
            organization_id=home,
            is_external=actor_external,
        ),
        AuthorizationContext(
            user_id=original_user_id,
            home_organization_id=home,
            base_role_id=USER_ROLE_ID,
            is_external=original_external,
            base_permissions=frozenset(),
            role_grants=grants,
        ),
    )


@pytest.mark.asyncio
async def test_private_agent_uses_original_runtime_user_for_ownership():
    home = uuid4()
    original_user = uuid4()
    caller = _caller(original_user_id=original_user, home=home)
    agent = SimpleNamespace(
        access_level=AgentAccessLevel.PRIVATE,
        owner_user_id=original_user,
        organization_id=home,
    )

    assert await can_read_agent(None, caller, agent)
    assert can_write_agent(caller, agent)


@pytest.mark.asyncio
async def test_other_private_agent_needs_read_all_at_its_organization():
    home, target = uuid4(), uuid4()
    caller = _caller(
        original_user_id=uuid4(),
        home=home,
        permissions=frozenset({"agents.read.all"}),
        boundary=target,
    )
    agent = SimpleNamespace(
        access_level=AgentAccessLevel.PRIVATE,
        owner_user_id=uuid4(),
        organization_id=target,
    )

    assert await can_read_agent(None, caller, agent)
    assert not can_write_agent(caller, agent)


@pytest.mark.asyncio
async def test_shared_global_agent_is_read_at_home_but_explicit_global_is_separate():
    home = uuid4()
    caller = _caller(
        original_user_id=uuid4(), home=home,
        permissions=frozenset({"agents.readbasic"}), boundary=home,
    )
    agent = SimpleNamespace(
        access_level=AgentAccessLevel.AUTHENTICATED,
        owner_user_id=None,
        organization_id=None,
    )

    assert await can_read_agent(None, caller, agent)
    assert not await can_read_agent(None, caller, agent, selected_organization_id=None)
    assert not can_write_agent(caller, agent)


def test_nonprivate_write_requires_permission_at_the_target_organization():
    home, granted, target = uuid4(), uuid4(), uuid4()
    caller = _caller(
        original_user_id=uuid4(),
        home=home,
        permissions=frozenset({"agents.readwrite"}),
        boundary=granted,
    )
    agent = SimpleNamespace(
        access_level=AgentAccessLevel.AUTHENTICATED,
        owner_user_id=None,
        organization_id=target,
    )

    assert not can_write_agent(caller, agent)


@pytest.mark.asyncio
async def test_own_private_agent_never_bypasses_original_user_reach():
    home, foreign, original_user = uuid4(), uuid4(), uuid4()
    caller = _caller(original_user_id=original_user, home=home)
    agent = SimpleNamespace(
        access_level=AgentAccessLevel.PRIVATE,
        owner_user_id=original_user,
        organization_id=foreign,
    )

    assert not await can_read_agent(None, caller, agent)
    assert not can_write_agent(caller, agent)


@pytest.mark.asyncio
async def test_authenticated_agent_uses_original_external_status_not_actor_status():
    org = uuid4()
    external_original = _caller(
        original_user_id=uuid4(),
        home=org,
        permissions=frozenset({"agents.readbasic"}),
        boundary=org,
        original_external=True,
        actor_external=False,
    )
    internal_original = _caller(
        original_user_id=uuid4(),
        home=org,
        permissions=frozenset({"agents.readbasic"}),
        boundary=org,
        original_external=False,
        actor_external=True,
    )
    agent = SimpleNamespace(
        access_level=AgentAccessLevel.AUTHENTICATED,
        owner_user_id=None,
        organization_id=org,
    )

    assert not await can_read_agent(None, external_original, agent)
    assert await can_read_agent(None, internal_original, agent)


@pytest.mark.asyncio
async def test_reauthorization_reloads_native_tool_binding_after_external_revocation(
    db_session, monkeypatch
):
    """A cached Agent cannot retain a system-tool binding after it is removed."""
    from datetime import datetime, timezone

    from sqlalchemy import delete, update
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from src.models.orm.agents import Agent
    from src.models.orm.organizations import Organization
    from src.services.authorization.agent_runtime import authorize_agent_execution

    organization_id = uuid4()
    agent_id = uuid4()
    db_session.add(
        Organization(
            id=organization_id,
            name="Fresh Agent Authority",
            domain=f"{uuid4().hex}.example.com",
            created_by="authority-test@example.com",
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    db_session.add(
        Agent(
            id=agent_id,
            name="Fresh Binding Agent",
            description="freshness fixture",
            system_prompt="Be current.",
            channels=["chat"],
            access_level=AgentAccessLevel.AUTHENTICATED,
            organization_id=organization_id,
            is_active=True,
            knowledge_sources=[],
            system_tools=["execute_workflow"],
            created_by="authority-test@example.com",
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
    )
    await db_session.commit()
    other_sessions = async_sessionmaker(db_session.bind, expire_on_commit=False)

    original_user = uuid4()
    caller = _caller(
        original_user_id=original_user,
        home=organization_id,
        permissions=frozenset({"agents.readbasic", "agents.execute"}),
        boundary=organization_id,
    )

    async def refresh(_db, existing):
        return existing

    monkeypatch.setattr(
        "src.services.authorization.agent_runtime.refresh_caller", refresh
    )
    try:
        _, loaded = await authorize_agent_execution(db_session, caller, agent_id)
        assert loaded.system_tools == ["execute_workflow"]

        async with other_sessions() as other_db:
            await other_db.execute(
                update(Agent)
                .where(Agent.id == agent_id)
                .values(system_tools=[])
                .execution_options(synchronize_session=False)
            )
            await other_db.commit()

        _, reauthorized = await authorize_agent_execution(db_session, caller, agent_id)
        assert reauthorized is loaded
        assert reauthorized.system_tools == []
    finally:
        await db_session.rollback()
        async with other_sessions() as cleanup_db:
            await cleanup_db.execute(delete(Agent).where(Agent.id == agent_id))
            await cleanup_db.execute(
                delete(Organization).where(Organization.id == organization_id)
            )
            await cleanup_db.commit()


@pytest.mark.asyncio
async def test_typed_agent_run_reauthorization_uses_original_current_foreign_grants(
    db_session,
):
    """Revoking the original user's foreign Agent grants blocks the live run."""
    from sqlalchemy import delete, inspect

    from src.models.orm.agent_runs import AgentRun
    from src.models.orm.agents import Agent
    from src.models.orm.organizations import Organization
    from src.models.orm.users import (
        Role,
        RolePermission,
        User,
        UserRole,
        UserRoleBoundary,
    )
    from src.services.authorization.agent_runtime import (
        AgentRuntimeAuthorizationError,
        authorize_agent_execution,
    )
    from src.services.authorization.enforce import load_caller
    from src.services.authorization.runtime_auth import load_runtime_principal

    home = Organization(name="Original Home", created_by="authority-test")
    foreign = Organization(name="Granted Foreign", created_by="authority-test")
    actor_home = Organization(name="Actor Home", created_by="authority-test")
    db_session.add_all([home, foreign, actor_home])
    await db_session.flush()
    original = User(
        email=f"original-{uuid4().hex}@example.test",
        name="Original User",
        organization_id=home.id,
        base_role_id=USER_ROLE_ID,
    )
    actor = User(
        email=f"actor-{uuid4().hex}@example.test",
        name="Effects Actor",
        organization_id=actor_home.id,
        base_role_id=USER_ROLE_ID,
    )
    role = Role(name=f"Foreign Agent Runner {uuid4().hex}", created_by="authority-test")
    db_session.add_all([original, actor, role])
    await db_session.flush()
    db_session.add_all(
        [
            RolePermission(role_id=role.id, permission="agents.readbasic"),
            RolePermission(role_id=role.id, permission="agents.execute"),
            UserRole(user_id=original.id, role_id=role.id, assigned_by="authority-test"),
            UserRoleBoundary(
                user_id=original.id,
                role_id=role.id,
                kind="organization",
                organization_id=foreign.id,
            ),
        ]
    )
    agent = Agent(
        name="Foreign Agent",
        description="live authority test",
        system_prompt="Only current grants execute me.",
        channels=["chat"],
        access_level=AgentAccessLevel.AUTHENTICATED,
        organization_id=foreign.id,
        is_active=True,
        knowledge_sources=[],
        system_tools=[],
        created_by="authority-test",
    )
    db_session.add(agent)
    await db_session.flush()
    run = AgentRun(
        agent_id=agent.id,
        trigger_type="event",
        status="running",
        org_id=foreign.id,
        run_user_id=original.id,
        acting_user_id=actor.id,
    )
    db_session.add(run)
    await db_session.flush()

    principal = await load_runtime_principal(
        db_session,
        {"credential_kind": "agent_run", "sub": str(run.id)},
    )
    assert principal is not None
    caller = await load_caller(db_session, principal)
    assert caller.principal.user_id == actor.id
    assert caller.ctx is not None and caller.ctx.user_id == original.id

    db_session.expire(agent, ["tools", "delegated_agents", "mcp_connections", "roles"])
    _, authorized = await authorize_agent_execution(db_session, caller, agent.id)
    assert authorized.id == agent.id
    assert not {"tools", "delegated_agents", "mcp_connections", "roles"}.intersection(
        inspect(authorized).unloaded
    )

    await db_session.execute(delete(RolePermission).where(RolePermission.role_id == role.id))
    await db_session.flush()
    with pytest.raises(AgentRuntimeAuthorizationError):
        await authorize_agent_execution(db_session, caller, agent.id)


@pytest.mark.asyncio
async def test_agent_continuation_reuses_claims_and_reads_live_agent_in_one_statement(async_engine):
    from sqlalchemy import event, inspect

    from src.services.authorization.agent_runtime import (
        AgentRunCaller,
        AgentRuntimeAuthorizationError,
        authorize_agent_run_continuation,
    )
    from src.services.authorization.authz import read_epoch
    from tests.unit.authorization.committed_runs import committed_world

    async with committed_world(async_engine) as world:
        org = await world.organization()
        user = await world.person(org)
        await world.platform_admin(user)
        agent = await world.agent(org)
        run = await world.agent_run(run_user=user, actor=user, organization=org, agent=agent)
        await world.session.commit()

        run_caller = AgentRunCaller(run.id)
        snapshot = await run_caller.snapshot()
        assert await run_caller.snapshot() is snapshot

        statements = 0

        def count(*_args):
            nonlocal statements
            statements += 1

        event.listen(async_engine.sync_engine, "before_cursor_execute", count)
        try:
            assert await authorize_agent_run_continuation(world.session, snapshot)
        finally:
            event.remove(async_engine.sync_engine, "before_cursor_execute", count)
        assert statements == 1
        assert {"tools", "delegated_agents", "mcp_connections"} <= inspect(agent).unloaded

        agent.is_active = False
        await world.session.commit()
        assert await read_epoch(world.session) == snapshot.epoch
        with pytest.raises(AgentRuntimeAuthorizationError, match="no longer available"):
            await authorize_agent_run_continuation(world.session, snapshot)

        # A cancelling run is still live for SDK cleanup. The agent's control
        # channel must refuse new effects and sends regardless of that token.
        run.status = "cancelling"
        await world.session.commit()
        with pytest.raises(AgentRuntimeAuthorizationError, match="no longer running"):
            await authorize_agent_run_continuation(world.session, snapshot)


@pytest.mark.asyncio
async def test_agent_continuation_rechecks_sharing_and_original_caller_revocation(async_engine):
    from sqlalchemy import delete, event

    from src.core.database import get_engine
    from src.models.orm.agents import AgentRole
    from src.models.orm.users import RolePermission
    from src.services.authorization.agent_runtime import (
        AgentRunCaller,
        AgentRuntimeAuthorizationError,
        authorize_agent_run_continuation,
    )
    from src.services.authorization.authz import read_epoch
    from src.services.authorization.tokens import RuntimeSubject, load_runtime_claim_snapshot, principal_from_claims
    from tests.unit.authorization.committed_runs import committed_world

    async with committed_world(async_engine) as world:
        home, target, actor_home = [await world.organization() for _ in range(3)]
        user = await world.person(home)
        actor = await world.person(actor_home)
        await world.platform_admin(actor)
        caller_chat = await world.role("chat.execute")
        caller_agent = await world.role("agents.readbasic", "agents.execute")
        await world.assign(user, caller_chat.id, ("organization", home.id))
        await world.assign(user, caller_agent.id, ("organization", target.id))
        agent = await world.agent(target)
        world.session.add(AgentRole(agent_id=agent.id, role_id=caller_agent.id, assigned_by="authority-test"))
        run = await world.agent_run(run_user=user, actor=actor, organization=target, agent=agent)
        await world.session.commit()

        statements = 0

        def count(*_args):
            nonlocal statements
            statements += 1

        run_caller = AgentRunCaller(run.id)
        caller_engine = get_engine().sync_engine
        event.listen(caller_engine, "before_cursor_execute", count)
        try:
            snapshot = await run_caller.snapshot()
            snapshot_statements = statements
            statements = 0
            claims, _ = await load_runtime_claim_snapshot(RuntimeSubject("agent_run", run.id))
            claim_statements = statements
        finally:
            event.remove(caller_engine, "before_cursor_execute", count)

        assert 0 < snapshot_statements < claim_statements
        assert snapshot.epoch == int(claims.av)
        via_claims = principal_from_claims(claims)
        assert snapshot.caller.principal.role_ids == via_claims.role_ids
        assert snapshot.caller.principal.runtime_authority == via_claims.runtime_authority
        assert snapshot.caller.principal.user_id == actor.id
        assert snapshot.caller.ctx is not None and snapshot.caller.ctx.user_id == user.id
        assert await authorize_agent_run_continuation(world.session, snapshot)

        await world.session.execute(delete(AgentRole).where(AgentRole.agent_id == agent.id))
        await world.session.commit()
        assert await read_epoch(world.session) == snapshot.epoch
        with pytest.raises(AgentRuntimeAuthorizationError, match="no longer available"):
            await authorize_agent_run_continuation(world.session, snapshot)

        world.session.add(AgentRole(agent_id=agent.id, role_id=caller_agent.id, assigned_by="authority-test"))
        await world.session.execute(
            delete(RolePermission).where(
                RolePermission.role_id == caller_agent.id,
                RolePermission.permission == "agents.execute",
            )
        )
        await world.session.commit()
        assert not await authorize_agent_run_continuation(world.session, snapshot)
        refreshed = await run_caller.snapshot(stale=snapshot)
        assert refreshed.epoch != snapshot.epoch
        with pytest.raises(AgentRuntimeAuthorizationError) as denied:
            await authorize_agent_run_continuation(world.session, refreshed)
        assert isinstance(denied.value.__cause__, PermissionDenied)
        assert denied.value.__cause__.permission == "agents.execute"


@pytest.mark.asyncio
@pytest.mark.parametrize("admission", [False, True], ids=["tool", "admission"])
async def test_physical_agent_reuses_only_current_facts_for_its_own_running_subject(
    async_engine, admission,
):
    from sqlalchemy import delete, inspect

    from src.models.orm.agents import AgentRole
    from src.models.orm.users import RolePermission
    from src.services.authorization import agent_runtime
    from src.services.authorization.authz import read_epoch
    from tests.unit.authorization.committed_runs import committed_world

    async with committed_world(async_engine) as world:
        home, target = [await world.organization() for _ in range(2)]
        original = await world.person(home)
        actor = await world.person(target)
        await world.platform_admin(actor)
        role = await world.role("agents.readbasic", "agents.execute")
        await world.assign(original, role.id, ("organization", target.id))
        agent = await world.agent(target)
        world.session.add(AgentRole(agent_id=agent.id, role_id=role.id, assigned_by="authority-test"))
        run = await world.agent_run(run_user=original, actor=actor, organization=target, agent=agent)
        other = await world.agent_run(run_user=actor, actor=actor, organization=target, agent=agent)
        await world.session.commit()

        snapshot = await agent_runtime.AgentRunCaller(run.id).snapshot()
        other_caller = (await agent_runtime.AgentRunCaller(other.id).snapshot()).caller
        admission_args = {"admitted_caller": snapshot} if admission else {}
        tool_scope = nullcontext() if admission else agent_runtime.agent_tool_caller_snapshot(snapshot)

        with (
            tool_scope,
            patch.object(agent_runtime, "refresh_caller", wraps=agent_runtime.refresh_caller) as refresh,
        ):
            reused, authorized_agent = await agent_runtime.authorize_agent_execution(
                world.session, snapshot.caller, agent.id, load_catalog=False, **admission_args,
            )
            assert reused is snapshot.caller
            assert {"tools", "roles"} <= inspect(authorized_agent).unloaded
            assert not {"delegated_agents", "mcp_connections"} & inspect(authorized_agent).unloaded
            refresh.assert_not_awaited()

            if admission:
                with pytest.raises(agent_runtime.AgentRuntimeAuthorizationError, match="does not match"):
                    await agent_runtime.authorize_agent_execution(
                        world.session, other_caller, agent.id, **admission_args,
                    )
                another_agent = await world.agent(target)
                with pytest.raises(agent_runtime.AgentRuntimeAuthorizationError, match="no longer running"):
                    await agent_runtime.authorize_agent_execution(
                        world.session, snapshot.caller, another_agent.id, **admission_args,
                    )
                refresh.assert_not_awaited()

            other_refreshed, _ = await agent_runtime.authorize_agent_execution(
                world.session, other_caller, agent.id,
            )
            assert other_refreshed.principal.user_id == actor.id
            refresh.assert_awaited_once_with(world.session, other_caller)

            await world.session.execute(delete(RolePermission).where(
                RolePermission.role_id == role.id,
                RolePermission.permission == "agents.execute",
            ))
            await world.session.commit()
            assert await read_epoch(world.session) != snapshot.epoch
            with pytest.raises(agent_runtime.AgentRuntimeAuthorizationError) as denied:
                await agent_runtime.authorize_agent_execution(
                    world.session, snapshot.caller, agent.id, **admission_args,
                )
            assert isinstance(denied.value.__cause__, PermissionDenied)
            assert refresh.await_count == 2

            run.status = "cancelling"
            await world.session.commit()
            with pytest.raises(agent_runtime.AgentRuntimeAuthorizationError, match="no longer running"):
                await agent_runtime.authorize_agent_execution(
                    world.session, snapshot.caller, agent.id, **admission_args,
                )
            assert refresh.await_count == 2
