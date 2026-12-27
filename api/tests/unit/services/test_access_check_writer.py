"""Judging a request's notes and writing ``access.check`` audit events."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.access_checks import Collector, Note
from shared.identities import ensure_default_identity
from src.core.cache.redis_client import close_shared_redis
from src.core.constants import PROVIDER_ORG_ID
from src.models.enums import IdentityKind
from src.models.orm.audit import AuditLog
from src.models.orm.organizations import Organization
from src.models.orm.users import Role, RolePermission, User, UserRole, UserRoleBoundary
from src.models.orm.workflows import Workflow
from src.services.access_check_writer import flush, flush_detached

_WORKFLOW_ID = UUID("00000000-0000-0000-0000-00000000f001")

ROUTE = {"operation": "POST /api/tables/{name}/documents", "route": ("POST", "/api/tables/{name}/documents")}


@pytest_asyncio.fixture(autouse=True)
async def _fresh_redis_client(monkeypatch):
    # The shared client binds to the event loop that created it; each test
    # runs in its own loop, so it starts without one (an earlier test's client
    # belongs to a closed loop) and closes the one it made.
    from src.core.cache import redis_client

    monkeypatch.setattr(redis_client, "_shared_client", None)
    yield
    await close_shared_redis()


@pytest_asyncio.fixture
async def db_session(async_engine):
    async with async_engine.connect() as connection:
        transaction = await connection.begin()
        async with AsyncSession(
            bind=connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
        ) as session:
            try:
                session.add(Workflow(
                    id=_WORKFLOW_ID, name="audit-test", function_name="audit_test",
                    path="workflows/audit_test.py", permission_mode="full",
                ))
                await session.flush()
                yield session
            finally:
                await session.rollback()
                await transaction.rollback()


async def _org(session: AsyncSession) -> Organization:
    org = Organization(name=f"Check Org {uuid4().hex[:8]}", created_by="access-check-test")
    session.add(org)
    await session.flush()
    await ensure_default_identity(session, org)
    return org


async def _person(session: AsyncSession, org: Organization) -> User:
    person = User(email=f"{uuid4()}@check.example", name="Person", organization_id=org.id)
    session.add(person)
    await session.flush()
    return person


async def _provider_identity(session: AsyncSession) -> UUID:
    return (
        await session.execute(
            select(User.id).where(
                User.identity_kind == IdentityKind.ORG_DEFAULT, User.organization_id == PROVIDER_ORG_ID
            )
        )
    ).scalar_one()


def _collector(run_user_id: UUID | None, *notes: Note) -> Collector:
    return Collector(execution_id=uuid4(), run_user_id=run_user_id, workflow_id=_WORKFLOW_ID, notes=list(notes))


async def _rows(session: AsyncSession, collector: Collector) -> list[AuditLog]:
    return list(
        (
            await session.execute(
                select(AuditLog).where(AuditLog.execution_id == collector.execution_id).order_by(AuditLog.action)
            )
        ).scalars()
    )


async def test_a_target_outside_reach_is_written_as_a_failure(db_session: AsyncSession) -> None:
    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(person.id, Note("scope_switch", other.id))

    await flush(db_session, collector, **ROUTE)

    [row] = await _rows(db_session, collector)
    assert (row.action, row.outcome, row.resource_type) == ("access.check", "failure", "scope_switch")
    assert row.organization_id == other.id
    assert row.user_id == person.id
    assert row.operation_id == ROUTE["operation"]
    assert row.details is not None
    assert row.details["enforced"] is False
    assert row.details["trace"]["steps"][2]["status"] == "stopped"
    assert row.details["inputs"]["target"] == str(other.id)
    assert row.details["access_trace_storage_version"] == 1
    assert "today" not in row.details
    assert collector.closed is True


async def test_impersonation_provenance_is_written_with_access_checks(db_session: AsyncSession) -> None:
    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    operator_id, session_id = uuid4(), uuid4()
    collector = _collector(person.id, Note("scope_switch", other.id))
    collector.impersonated_by_user_id = operator_id
    collector.impersonation_session_id = session_id

    await flush(db_session, collector, **ROUTE)

    [row] = await _rows(db_session, collector)
    assert row.impersonated_by_user_id == operator_id
    assert row.impersonation_session_id == session_id


async def test_impersonated_access_check_does_not_dedupe_with_the_target_users_check(db_session: AsyncSession) -> None:
    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    normal = Collector(
        execution_id=None,
        run_user_id=person.id,
        workflow_id=None,
        notes=[Note("scope_switch", other.id)],
        direct=True,
    )
    impersonated = Collector(
        execution_id=None,
        run_user_id=person.id,
        workflow_id=None,
        notes=[Note("scope_switch", other.id)],
        direct=True,
        impersonated_by_user_id=uuid4(),
        impersonation_session_id=uuid4(),
    )

    await flush(db_session, normal, **ROUTE)
    await flush(db_session, impersonated, **ROUTE)

    rows = list(
        (
            await db_session.execute(
                select(AuditLog).where(
                    AuditLog.action == "access.check",
                    AuditLog.user_id == person.id,
                    AuditLog.resource_type == "scope_switch",
                )
            )
        ).scalars()
    )
    assert len(rows) == 2
    assert {row.impersonated_by_user_id for row in rows} == {None, impersonated.impersonated_by_user_id}


async def test_home_and_global_successes_write_nothing(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(person.id, Note("scope_switch", home.id), Note("scope_switch", None))

    await flush(db_session, collector, **ROUTE)

    assert await _rows(db_session, collector) == []


async def test_a_cross_org_success_is_written(db_session: AsyncSession) -> None:
    customer = await _org(db_session)
    collector = _collector(await _provider_identity(db_session), Note("child_run", customer.id))

    await flush(db_session, collector, **ROUTE)

    [row] = await _rows(db_session, collector)
    assert (row.outcome, row.resource_type) == ("success", "child_run")


async def test_powers_and_policies_are_written_when_allowed(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person, colleague = await _person(db_session, home), await _person(db_session, home)
    collector = _collector(
        person.id,
        Note("run_as", home.id, {"run_as_user_id": str(colleague.id)}),
        Note("secret", home.id, {"kind": "config", "name": "api_key"}),
        Note("policy", home.id, {"today": True, "model": True, "missing": [], "table": "t"}),
    )

    await flush(db_session, collector, **ROUTE)

    assert sorted(row.resource_type or "" for row in await _rows(db_session, collector)) == [
        "policy",
        "run_as",
        "secret",
    ]


async def test_a_decision_is_written_once_per_run(db_session: AsyncSession) -> None:
    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(person.id, Note("scope_switch", other.id), Note("scope_switch", other.id))
    again = Collector(collector.execution_id, person.id, None, [Note("scope_switch", other.id)])

    await flush(db_session, collector, **ROUTE)
    await flush(db_session, again, **ROUTE)

    assert len(await _rows(db_session, collector)) == 1


async def test_missing_lineage_is_a_coverage_gap(db_session: AsyncSession) -> None:
    collector = _collector(None, Note("scope_switch", uuid4()), Note("secret", None, {"kind": "config", "name": "k"}))

    await flush(db_session, collector, **ROUTE)

    rows = await _rows(db_session, collector)
    assert {(row.action, row.resource_type) for row in rows} == {
        ("access.check_gap", "scope_switch"),
        ("access.check_gap", "secret"),
    }
    assert all(row.details == {"reason": "missing_lineage", "operation": ROUTE["operation"]} for row in rows)


async def test_a_run_as_user_that_no_longer_exists_is_a_coverage_gap(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(person.id, Note("run_as", home.id, {"run_as_user_id": str(uuid4())}))

    await flush(db_session, collector, **ROUTE)

    [row] = await _rows(db_session, collector)
    assert (row.action, row.resource_type) == ("access.check_gap", "run_as")
    assert row.details is not None and row.details["reason"] == "run_as_user_missing"


async def test_a_run_user_that_no_longer_exists_is_a_coverage_gap(db_session: AsyncSession) -> None:
    collector = _collector(uuid4(), Note("scope_switch", uuid4()))

    await flush(db_session, collector, **ROUTE)

    [row] = await _rows(db_session, collector)
    assert row.action == "access.check_gap"
    assert row.details is not None and row.details["reason"] == "run_user_missing"


async def test_a_failing_check_is_a_gap_and_never_raises(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(person.id, Note("policy", home.id, {"today": True}))  # model/missing absent

    await flush(db_session, collector, **ROUTE)

    [row] = await _rows(db_session, collector)
    assert row.action == "access.check_gap"
    assert row.details is not None and row.details["reason"] == "observer_error:KeyError"


async def test_without_redis_nothing_is_written_and_nothing_raises(db_session: AsyncSession, caplog) -> None:
    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(person.id, Note("scope_switch", other.id))

    async def unavailable():
        raise ConnectionError("redis down")

    with patch("src.services.access_check_writer.get_shared_redis", unavailable), caplog.at_level(logging.WARNING):
        await flush(db_session, collector, **ROUTE)

    assert await _rows(db_session, collector) == []
    assert "access checks not written" in caplog.text


async def test_a_check_that_could_not_be_computed_is_a_gap(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(person.id, Note("entry", home.id, {"gap": "observer_error:TimeoutError"}))

    await flush(db_session, collector, **ROUTE)

    [row] = await _rows(db_session, collector)
    assert (row.action, row.resource_type, row.user_id) == ("access.check_gap", "entry", person.id)
    assert row.details == {"reason": "observer_error:TimeoutError", "operation": ROUTE["operation"]}


async def test_a_denial_that_also_happens_today_is_not_written(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(
        person.id, Note("policy", home.id, {"today": False, "model": False, "missing": ["role:HR"], "table": "t"})
    )

    await flush(db_session, collector, **ROUTE)

    assert await _rows(db_session, collector) == []


async def test_each_table_and_secret_is_written_once_per_run(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(
        person.id,
        Note("policy", home.id, {"today": True, "model": True, "missing": [], "table": "a"}),
        Note("policy", home.id, {"today": True, "model": True, "missing": [], "table": "b"}),
        Note("secret", home.id, {"kind": "config", "name": "one"}),
        Note("secret", home.id, {"kind": "config", "name": "two"}),
        Note("secret", home.id, {"kind": "config", "name": "one"}),
    )

    await flush(db_session, collector, **ROUTE)

    assert sorted((r.resource_type, r.details["inputs"].get("table") or r.details["inputs"]["name"]) for r in await _rows(db_session, collector)) == [
        ("policy", "a"),
        ("policy", "b"),
        ("secret", "one"),
        ("secret", "two"),
    ]


def _person_collector(person_id: UUID, *notes: Note) -> Collector:
    return Collector(execution_id=None, run_user_id=person_id, workflow_id=None, notes=list(notes), direct=True)


def _power(permission: str, target: UUID | None, subject: str = "agent:1") -> Note:
    return Note("permission", target, {"permission": permission, "subject": subject})


async def _person_rows(session: AsyncSession, person_id: UUID) -> list[AuditLog]:
    return list((await session.execute(select(AuditLog).where(AuditLog.user_id == person_id))).scalars())


async def test_a_persons_elevated_branch_without_the_permission_is_a_would_deny(db_session: AsyncSession) -> None:
    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    collector = _person_collector(person.id, _power("agents.read", other.id))

    await flush(db_session, collector, **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert (row.action, row.outcome, row.resource_type) == ("access.check", "failure", "permission")
    assert row.organization_id == other.id and row.execution_id is None
    assert row.details is not None
    assert (row.details["enforced"], row.details["direct"]) == (False, True)
    assert row.details["inputs"]["permission"] == "agents.read"
    assert row.details["trace"]["steps"][-1]["facts"] == {
        "permission": "agents.read",
        "permission_display_name": "Read Agents",
    }


async def test_permission_successes_are_not_sampled(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    for _ in range(2):
        collector = _person_collector(person.id, _power("workflows.execute", home.id, "workflow:1"))
        collector.surface = "cli"
        await flush(db_session, collector, **ROUTE)

    assert await _person_rows(db_session, person.id) == []


async def test_a_persons_decision_is_written_once_a_day(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)

    for _ in range(2):
        await flush(db_session, _person_collector(person.id, _power("agents.read", home.id)), **ROUTE)
    await flush(db_session, _person_collector(person.id, _power("agents.read", home.id, "agent:2")), **ROUTE)

    assert sorted(row.details["inputs"]["subject"] for row in await _person_rows(db_session, person.id)) == [
        "agent:1",
        "agent:2",
    ]


async def test_a_full_runs_permission_is_held(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    collector = _collector(person.id, _power("agents.read", home.id))

    await flush(db_session, collector, **ROUTE)

    assert await _rows(db_session, collector) == []


async def _impersonator(session: AsyncSession, home: Organization, at: Organization) -> User:
    """A person in ``home`` holding Impersonate Users at ``at``."""
    person = await _person(session, home)
    role = Role(name=f"Impersonators {uuid4().hex[:8]}", created_by="access-check-test")
    session.add(role)
    await session.flush()
    session.add_all(
        [
            RolePermission(role_id=role.id, permission="users.impersonate"),
            UserRole(user_id=person.id, role_id=role.id, assigned_by="access-check-test"),
        ]
    )
    await session.flush()
    session.add(UserRoleBoundary(user_id=person.id, role_id=role.id, kind="organization", organization_id=at.id))
    await session.flush()
    return person


def _run_as(user: User) -> Note:
    return Note("run_as", user.organization_id, {"run_as_user_id": str(user.id), "enforced": True})


async def test_a_persons_run_as_is_written_enforced_in_both_outcomes(db_session: AsyncSession) -> None:
    provider, contoso, fabrikam = await _org(db_session), await _org(db_session), await _org(db_session)
    person = await _impersonator(db_session, provider, contoso)
    in_contoso, in_fabrikam = await _person(db_session, contoso), await _person(db_session, fabrikam)

    await flush(db_session, _person_collector(person.id, _run_as(in_contoso), _run_as(in_fabrikam)), **ROUTE)

    rows = {row.organization_id: row for row in await _person_rows(db_session, person.id)}
    outcomes = {org: row.outcome for org, row in rows.items()}
    assert outcomes == {contoso.id: "success", fabrikam.id: "failure"}
    for row in rows.values():
        assert row.details is not None
        assert (row.resource_type, row.details["enforced"], row.details["direct"]) == ("run_as", True, True)
        assert row.details["access_trace_storage_version"] == 1
    failure = rows[fabrikam.id].details
    assert failure is not None
    stopped = [step["key"] for step in failure["trace"]["steps"] if step["status"] == "stopped"]
    assert stopped == ["target"]


async def test_a_runs_run_as_is_written_report_only(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person, colleague = await _person(db_session, home), await _person(db_session, home)
    collector = _collector(person.id, Note("run_as", home.id, {"run_as_user_id": str(colleague.id)}))

    await flush(db_session, collector, **ROUTE)

    [row] = await _rows(db_session, collector)
    assert (row.resource_type, row.outcome) == ("run_as", "success")
    assert row.details is not None
    assert row.details["enforced"] is False
    assert row.details["access_trace_storage_version"] == 1


async def test_every_enforced_run_as_is_written_and_a_report_only_one_once(db_session: AsyncSession) -> None:
    provider, contoso = await _org(db_session), await _org(db_session)
    person = await _impersonator(db_session, provider, contoso)
    in_contoso = await _person(db_session, contoso)
    execution_id = uuid4()

    for _ in range(2):
        await flush(db_session, _person_collector(person.id, _run_as(in_contoso)), **ROUTE)
        report_only = Note("run_as", contoso.id, {"run_as_user_id": str(in_contoso.id)})
        collector = Collector(execution_id=execution_id, run_user_id=person.id, workflow_id=None, notes=[report_only])
        await flush(db_session, collector, **ROUTE)

    rows = await _person_rows(db_session, person.id)
    enforced = sorted(row.details["enforced"] for row in rows if row.details is not None)
    assert enforced == [False, True, True]


async def test_nothing_noted_opens_no_session() -> None:
    collector = _person_collector(uuid4())

    def no_session():
        raise AssertionError("a session was opened")

    with patch("src.services.access_check_writer.get_db_context", no_session):
        await flush_detached(collector, operation="GET /api/agents", route=("GET", "/api/agents"))

    assert collector.closed is True


async def test_an_execution_noted_unloaded_is_judged_in_its_own_org(db_session: AsyncSession) -> None:
    from src.models.enums import ExecutionStatus
    from src.models.orm import Execution

    home, other = await _org(db_session), await _org(db_session)
    person, someone = await _person(db_session, home), await _person(db_session, other)
    theirs = Execution(
        workflow_name="w", status=ExecutionStatus.SUCCESS, organization_id=other.id, executed_by=someone.id, executed_by_name="S"
    )
    own = Execution(
        workflow_name="w", status=ExecutionStatus.SUCCESS, organization_id=other.id, executed_by=person.id, executed_by_name="P"
    )
    db_session.add_all([theirs, own])
    await db_session.flush()

    def owned(execution: Execution) -> Note:
        return Note(
            "permission",
            None,
            {
                "permission": "executions.read.all",
                "subject": f"execution:{execution.id}",
                "owned": "execution",
                "object_id": str(execution.id),
                "actor": str(person.id),
            },
        )

    await flush(db_session, _person_collector(person.id, owned(theirs), owned(own)), **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert row.organization_id == other.id
    assert row.details is not None
    assert row.details["inputs"]["subject"] == f"execution:{theirs.id}"
    assert "owned" not in row.details["inputs"]


async def test_a_note_judged_today_is_not_judged_again(db_session: AsyncSession) -> None:
    from src.services import access_check_writer

    home = await _org(db_session)
    person = await _person(db_session, home)
    loads: list[UUID] = []
    real = access_check_writer.load_run_user

    async def counting(db, user_id):
        loads.append(user_id)
        return await real(db, user_id)

    with patch.object(access_check_writer, "load_run_user", counting):
        for _ in range(3):
            await flush(db_session, _person_collector(person.id, _power("apps.readbasic", home.id)), **ROUTE)

    assert loads == [person.id]


async def test_a_persons_scope_switch_writes_would_denies_only(db_session: AsyncSession) -> None:
    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    collector = _person_collector(person.id, Note("scope_switch", other.id), Note("scope_switch", home.id))

    await flush(db_session, collector, **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert (row.resource_type, row.outcome, row.organization_id) == ("scope_switch", "failure", other.id)
    assert row.details is not None
    assert row.details["trace"]["steps"][1]["reason"] == "no_workflow"


def _owned(permission: str, kind: str, object_id: UUID, actor: UUID, **extra) -> Note:
    return Note(
        "permission",
        None,
        {
            "permission": permission,
            "subject": f"{kind}:{object_id}",
            "owned": kind,
            "object_id": str(object_id),
            "actor": str(actor),
            **extra,
        },
    )


async def test_an_agent_run_noted_unloaded_is_judged_in_its_own_org(db_session: AsyncSession) -> None:
    from src.models.orm import AgentRun

    home, other = await _org(db_session), await _org(db_session)
    person, someone = await _person(db_session, home), await _person(db_session, other)
    theirs = AgentRun(trigger_type="api", org_id=other.id, caller_user_id=str(someone.id))
    own = AgentRun(trigger_type="api", org_id=other.id, caller_user_id=str(person.id))
    db_session.add_all([theirs, own])
    await db_session.flush()

    collector = _person_collector(
        person.id,
        _owned("agentruns.read.all", "agent_run", theirs.id, person.id),
        _owned("agentruns.read.all", "agent_run", own.id, person.id),
    )
    await flush(db_session, collector, **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert row.organization_id == other.id
    assert row.details is not None and row.details["inputs"]["subject"] == f"agent_run:{theirs.id}"


async def test_writing_into_someone_elses_workspace_is_judged_where_their_artifacts_are(
    db_session: AsyncSession,
) -> None:
    from src.models.orm import Artifact

    home, other = await _org(db_session), await _org(db_session)
    person, someone = await _person(db_session, home), await _person(db_session, other)
    shared, mine = uuid4(), uuid4()
    for workspace, owner, org in ((shared, someone, other), (mine, person, home)):
        db_session.add(
            Artifact(
                organization_id=org.id,
                created_by_user_id=owner.id,
                workspace_id=workspace,
                s3_key=f"_artifact_workspaces/{workspace}/{uuid4()}/a.txt",
                filename="a.txt",
                content_type="text/plain",
                size_bytes=1,
            )
        )
    await db_session.flush()

    collector = _person_collector(
        person.id,
        _owned("artifacts.readwrite.all", "artifact_workspace", shared, person.id),
        _owned("artifacts.readwrite.all", "artifact_workspace", mine, person.id),
    )
    await flush(db_session, collector, **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert row.organization_id == other.id
    assert row.details is not None and row.details["inputs"]["subject"] == f"artifact_workspace:{shared}"


async def test_tools_the_actor_could_not_attach_are_judged_at_the_agent(db_session: AsyncSession) -> None:
    from src.models.orm import Agent, Workflow

    home = await _org(db_session)
    person = await _person(db_session, home)
    agent = Agent(
        name=f"a-{uuid4().hex[:6]}", system_prompt="Hi", organization_id=home.id, owner_user_id=person.id, created_by="t"
    )
    locked = Workflow(
        name=f"w_{uuid4().hex[:6]}", function_name="w", path="workflows/w.py", access_level="role_based", type="tool"
    )
    db_session.add_all([agent, locked])
    await db_session.flush()

    collector = _person_collector(
        person.id, _owned("agents.readwrite", "agent_tools", agent.id, person.id, tools=[str(locked.id)])
    )
    await flush(db_session, collector, **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert (row.outcome, row.organization_id) == ("failure", home.id)
    assert row.details is not None and row.details["inputs"]["permission"] == "agents.readwrite"


async def test_an_object_that_does_not_exist_yet_is_judged_by_a_later_request(db_session: AsyncSession) -> None:
    from src.models.enums import ExecutionStatus
    from src.models.orm import Execution

    home, other = await _org(db_session), await _org(db_session)
    person, someone = await _person(db_session, home), await _person(db_session, other)
    execution_id = uuid4()
    note = _owned("executions.read.all", "execution", execution_id, person.id)

    await flush(db_session, _person_collector(person.id, note), **ROUTE)
    assert await _person_rows(db_session, person.id) == []

    db_session.add(
        Execution(
            id=execution_id,
            workflow_name="w",
            status=ExecutionStatus.SUCCESS,
            organization_id=other.id,
            executed_by=someone.id,
            executed_by_name="S",
        )
    )
    await db_session.flush()
    await flush(db_session, _person_collector(person.id, note), **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert row.organization_id == other.id


async def test_a_judgement_that_failed_is_judged_again(db_session: AsyncSession) -> None:
    from src.services import access_check_writer

    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    calls: list[str] = []
    real = access_check_writer.judge

    def flaky(run_user, powers, note, entry, run_as):
        calls.append(note.kind)
        if len(calls) == 1:
            raise TimeoutError("transient")
        return real(run_user, powers, note, entry, run_as)

    with patch.object(access_check_writer, "judge", flaky):
        for _ in range(3):
            await flush(db_session, _person_collector(person.id, _power("agents.read", other.id)), **ROUTE)

    assert len(calls) == 2
    rows = await _person_rows(db_session, person.id)
    assert sorted((row.action, row.outcome) for row in rows) == [
        ("access.check", "failure"),
        ("access.check_gap", "failure"),
    ]


async def test_a_write_that_failed_is_written_by_a_later_attempt(db_session: AsyncSession) -> None:
    from src.repositories.audit_logs import AuditLogRepository

    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    real = AuditLogRepository.create
    attempts: list[str] = []

    async def failing_once(self, **row):
        attempts.append(row["action"])
        if len(attempts) == 1:
            raise ConnectionError("database unavailable")
        return await real(self, **row)

    with patch.object(AuditLogRepository, "create", failing_once):
        for _ in range(3):
            await flush(db_session, _person_collector(person.id, _power("agents.read", other.id)), **ROUTE)

    assert attempts == ["access.check", "access.check"]
    [row] = await _person_rows(db_session, person.id)
    assert (row.action, row.outcome) == ("access.check", "failure")


async def test_a_row_another_writer_is_inserting_is_written_by_a_later_attempt(db_session: AsyncSession) -> None:
    from src.models.orm import Agent, Workflow
    from src.repositories.audit_logs import AuditLogRepository

    home = await _org(db_session)
    person = await _person(db_session, home)
    agent = Agent(
        name=f"a-{uuid4().hex[:6]}", system_prompt="Hi", organization_id=home.id, owner_user_id=person.id, created_by="t"
    )
    locked = [
        Workflow(name=f"w_{n}", function_name=f"w_{n}", path=f"workflows/{n}.py", access_level="role_based", type="tool")
        for n in (uuid4().hex[:6], uuid4().hex[:6])
    ]
    db_session.add_all([agent, *locked])
    await db_session.flush()
    # Two updates attach different tools, so their judgements differ, but
    # resolution strips the tools and both would write the same row.
    first, second = (_owned("agents.readwrite", "agent_tools", agent.id, person.id, tools=[str(w.id)]) for w in locked)

    inserting, fail = asyncio.Event(), asyncio.Event()
    real = AuditLogRepository.create
    attempts: list[str] = []

    async def failing_once_while_held(self, **row):
        attempts.append(row["action"])
        if len(attempts) == 1:
            inserting.set()
            await fail.wait()
            raise ConnectionError("database unavailable")
        return await real(self, **row)

    with patch.object(AuditLogRepository, "create", failing_once_while_held):
        holder = asyncio.create_task(flush(db_session, _person_collector(person.id, first), **ROUTE))
        await inserting.wait()
        await flush(db_session, _person_collector(person.id, second), **ROUTE)
        assert attempts == ["access.check"]
        fail.set()
        held = await holder
        assert held is None
        await flush(db_session, _person_collector(person.id, second), **ROUTE)

    assert attempts == ["access.check", "access.check"]
    [row] = await _person_rows(db_session, person.id)
    assert (row.action, row.outcome, row.organization_id) == ("access.check", "failure", home.id)


async def _writer(db_session: AsyncSession) -> tuple[Any, Any]:
    from src.core.cache.redis_client import get_shared_redis
    from src.services.access_check_writer import _Writer

    redis: Any = await get_shared_redis()
    return redis, _Writer(db_session, redis, _person_collector(uuid4()), ROUTE["operation"])


async def test_a_stale_claim_never_releases_its_successors(db_session: AsyncSession) -> None:
    redis, writer = await _writer(db_session)
    note = _power("agents.read", uuid4())
    stale = await writer.reserve(note)
    assert stale is not None
    # The claim expired and another judgement took the decision.
    await redis.hset(stale.key, stale.field, "successor")

    await writer.settle(stale, done=False)

    assert await redis.hget(stale.key, stale.field) == "successor"


async def test_a_stale_claim_cannot_keep_the_decision_for_the_day(db_session: AsyncSession) -> None:
    redis, writer = await _writer(db_session)
    note = _power("agents.read", uuid4())
    stale = await writer.reserve(note)
    assert stale is not None
    await redis.hset(stale.key, stale.field, "successor")

    await writer.settle(stale, done=True)

    assert await redis.hget(stale.key, stale.field) == "successor"
    assert await writer.reserve(note) is None


async def test_a_held_claim_is_kept_for_the_day_or_released(db_session: AsyncSession) -> None:
    redis, writer = await _writer(db_session)
    kept, released = await writer.reserve(_power("agents.read", uuid4())), await writer.reserve(
        _power("agents.read", uuid4())
    )
    assert kept is not None and released is not None

    await writer.settle(kept, done=True)
    await writer.settle(released, done=False)

    assert await redis.ttl(kept.key) > 300
    assert await redis.hget(kept.key, kept.field) == "done"
    assert await redis.hexists(released.key, released.field) == 0


async def test_markers_for_one_run_share_a_hash_without_extending_its_day(db_session: AsyncSession) -> None:
    redis, writer = await _writer(db_session)
    first = await writer.reserve(_power("agents.read", uuid4()))
    assert first is not None
    await writer.settle(first, done=True)
    keys = [key async for key in redis.scan_iter(match=f"bifrost:access_check:{writer.run_key}:*")]
    assert keys == [writer.marker_key]
    assert 300 < await redis.ttl(writer.marker_key) <= 86_400

    await redis.expire(writer.marker_key, 100)
    second = await writer.reserve(_power("agents.read", uuid4()))
    assert second is not None
    await writer.settle(second, done=True)

    # A decision recorded late in the window does not extend the hash's day.
    assert await redis.ttl(writer.marker_key) <= 100
    assert await redis.hlen(writer.marker_key) == 2


async def test_an_expired_in_flight_marker_can_be_taken_over(db_session: AsyncSession) -> None:
    redis, writer = await _writer(db_session)
    note = _power("agents.read", uuid4())
    stale = await writer.reserve(note)
    assert stale is not None
    await redis.hset(stale.key, stale.field, "expired:1")

    successor = await writer.reserve(note)

    assert successor is not None and successor.field == stale.field
    await writer.settle(successor, done=True)
    assert await redis.hget(stale.key, stale.field) == "done"


async def test_many_distinct_decisions_share_one_hash_and_are_deduplicated(
    db_session: AsyncSession,
) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    # 1,025 decisions create 2,050 markers (judging + write), exceeding the
    # 2,048-marker cap considered for an earlier draft.
    notes = [
        Note("policy", None, {"today": True, "model": True, "missing": [], "table": f"t{index}"})
        for index in range(1_025)
    ]

    def collector() -> Collector:
        return _person_collector(person.id, *notes)

    await flush(db_session, collector(), **ROUTE)
    assert len(await _person_rows(db_session, person.id)) == 1_025
    from src.core.cache.redis_client import get_shared_redis

    redis: Any = await get_shared_redis()
    marker_key = f"bifrost:access_check:person:{person.id}:markers"
    assert await redis.hlen(marker_key) == 2_050

    await flush(db_session, collector(), **ROUTE)
    assert len(await _person_rows(db_session, person.id)) == 1_025
    assert await redis.hlen(marker_key) == 2_050


async def test_agent_checks_keep_the_person_and_run_without_permission_passes(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    run = uuid4()
    for _ in range(2):
        collector = _person_collector(person.id, _power("agents.read", home.id), _power("workflows.execute", home.id))
        collector.agent_run_id = run
        collector.surface = "agent"
        await flush(db_session, collector, **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert (row.user_id, row.surface, row.outcome) == (person.id, "agent", "failure")
    assert row.details["direct"] is True
    assert row.details["agent_run_id"] == str(run)
    assert row.execution_id is None
    # Direct requests use the same rule after the agent decision.
    await flush(db_session, _person_collector(person.id, _power("workflows.execute", home.id)), **ROUTE)
    rows = await _person_rows(db_session, person.id)
    assert [row.outcome for row in rows] == ["failure"]


async def test_chat_bridges_without_an_agent_run_id_do_not_write_permission_passes(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _person(db_session, home)
    collector = _person_collector(person.id, _power("workflows.execute", home.id))
    collector.is_run = True
    await flush(db_session, collector, **ROUTE)
    assert await _person_rows(db_session, person.id) == []
    await flush(db_session, _person_collector(person.id, _power("workflows.execute", home.id)), **ROUTE)
    assert await _person_rows(db_session, person.id) == []


async def test_enforced_denial_keeps_the_roles_that_decided_the_request(db_session: AsyncSession) -> None:
    from shared import access_checks
    from fastapi import HTTPException
    from src.core.principal import UserPrincipal
    from src.services.authorization.enforce import load_caller, require_permission

    home = await _org(db_session)
    person = await _person(db_session, home)
    token = access_checks.collect_person(person.id)
    try:
        caller = await load_caller(db_session, UserPrincipal(
            user_id=person.id, email=person.email, organization_id=home.id,
        ))
        with pytest.raises(HTTPException) as denied:
            require_permission(caller, "users.impersonate", home.id)
        assert denied.value.status_code == 403
        collector = access_checks.current()
    finally:
        access_checks.stop_collecting(token)
    assert collector is not None
    role = Role(name=f"Later permission {uuid4().hex[:8]}", created_by="test")
    db_session.add(role)
    await db_session.flush()
    db_session.add_all([
        RolePermission(role_id=role.id, permission="users.impersonate"),
        UserRole(user_id=person.id, role_id=role.id, assigned_by="test"),
        UserRoleBoundary(user_id=person.id, role_id=role.id, kind="organization", organization_id=home.id),
    ])
    await db_session.flush()

    await flush(db_session, collector, **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert row.outcome == "failure"
    assert row.details["enforced"] is True
    assert row.details["trace"]["steps"][-1]["status"] == "stopped"


async def test_an_enforced_decision_reuses_its_captured_authority_facts(db_session: AsyncSession) -> None:
    from shared import access_checks
    from fastapi import HTTPException
    from src.core.principal import UserPrincipal
    from src.services import access_check_writer
    from src.services.authorization.enforce import load_caller, require_permission

    home = await _org(db_session)
    person = await _person(db_session, home)
    token = access_checks.collect_person(person.id)
    try:
        caller = await load_caller(db_session, UserPrincipal(
            user_id=person.id, email=person.email, organization_id=home.id,
        ))
        with pytest.raises(HTTPException):
            require_permission(caller, "users.impersonate", home.id)
        collector = access_checks.current()
    finally:
        access_checks.stop_collecting(token)
    assert collector is not None

    async def authority_reload(*_args, **_kwargs):
        raise AssertionError("a captured decision must not reload authority")

    with (
        patch.object(access_check_writer, "load_run_user", authority_reload),
        patch.object(access_check_writer, "load_powers", authority_reload),
    ):
        await flush(db_session, collector, **ROUTE)

    [row] = await _person_rows(db_session, person.id)
    assert (row.outcome, row.details["enforced"]) == ("failure", True)


async def _captured_success(db: AsyncSession, person: User, home: Organization) -> Collector:
    """A request whose one check passed on the authority it was decided with."""
    from shared import access_checks
    from src.core.principal import UserPrincipal
    from src.services.authorization.enforce import load_caller, require_permission

    token = access_checks.collect_person(person.id)
    try:
        caller = await load_caller(db, UserPrincipal(
            user_id=person.id, email=person.email, organization_id=home.id,
        ))
        require_permission(caller, "users.impersonate", home.id)
        collector = access_checks.current()
    finally:
        access_checks.stop_collecting(token)
    assert collector is not None
    assert [note.decision is not None for note in collector.notes] == [True]
    return collector


async def test_a_request_with_only_unwritten_successes_opens_no_session(db_session: AsyncSession) -> None:
    home = await _org(db_session)
    person = await _impersonator(db_session, home, home)
    collector = await _captured_success(db_session, person, home)
    opened: list[str] = []

    class _Refused(Exception):
        pass

    def counted_session():
        opened.append("session")
        raise _Refused

    with patch("src.services.access_check_writer.get_db_context", counted_session):
        await flush_detached(collector, **ROUTE)
        assert (opened, collector.closed) == ([], True)

        # One note that has to be judged brings the session back.
        unjudged = _person_collector(person.id, _power("apps.readbasic", home.id))
        unjudged.notes.extend(collector.notes)
        await flush_detached(unjudged, **ROUTE)
        assert opened == ["session"]


async def test_a_captured_permission_success_without_a_row_skips_the_audit_fk_lookup(db_session: AsyncSession) -> None:
    from src.services import access_check_writer

    home = await _org(db_session)
    person = await _impersonator(db_session, home, home)
    collector = await _captured_success(db_session, person, home)

    fk_lookups: list[UUID | None] = []
    real_lookup = access_check_writer._audit_run_user_id

    async def counted_fk_lookup(db, run_user_id):
        fk_lookups.append(run_user_id)
        return await real_lookup(db, run_user_id)

    with patch.object(access_check_writer, "_audit_run_user_id", counted_fk_lookup):
        await flush(db_session, collector, **ROUTE)

    assert fk_lookups == []
    assert await _person_rows(db_session, person.id) == []
    from src.core.cache.redis_client import get_shared_redis

    redis = await get_shared_redis()
    assert not await redis.exists(f"bifrost:access_check:person:{person.id}:markers")


async def test_a_captured_success_does_not_suppress_a_later_denial(db_session: AsyncSession) -> None:
    from shared import access_checks
    from fastapi import HTTPException
    from sqlalchemy import delete
    from src.core.principal import UserPrincipal
    from src.services.authorization.enforce import load_caller, require_permission

    home = await _org(db_session)
    person = await _impersonator(db_session, home, home)
    principal = UserPrincipal(user_id=person.id, email=person.email, organization_id=home.id)
    token = access_checks.collect_person(person.id)
    try:
        caller = await load_caller(db_session, principal)
        require_permission(caller, "users.impersonate", home.id)
        success = access_checks.current()
    finally:
        access_checks.stop_collecting(token)
    assert success is not None
    await flush(db_session, success, **ROUTE)
    assert await _person_rows(db_session, person.id) == []

    await db_session.execute(delete(UserRole).where(UserRole.user_id == person.id))
    await db_session.flush()
    token = access_checks.collect_person(person.id)
    try:
        caller = await load_caller(db_session, principal)
        with pytest.raises(HTTPException):
            require_permission(caller, "users.impersonate", home.id)
        denial = access_checks.current()
    finally:
        access_checks.stop_collecting(token)
    assert denial is not None

    await flush(db_session, denial, **ROUTE)
    [row] = await _person_rows(db_session, person.id)
    assert (row.action, row.outcome, row.resource_type) == ("access.check", "failure", "permission")
    assert row.details is not None and row.details["enforced"] is True

    await flush(db_session, denial, **ROUTE)
    assert len(await _person_rows(db_session, person.id)) == 1


async def test_a_settle_failure_after_commit_is_contained_and_the_claim_stays_in_flight(
    db_session: AsyncSession, caplog
) -> None:
    from src.services import access_check_writer

    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    collector = _person_collector(person.id, _power("agents.read", other.id))
    real_settle = access_check_writer._Writer.settle
    calls = 0

    async def failing_once(self, claim, *, done):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ConnectionError("redis unavailable")
        return await real_settle(self, claim, done=done)

    with patch.object(access_check_writer._Writer, "settle", failing_once), caplog.at_level(logging.WARNING):
        await flush(db_session, collector, **ROUTE)

    assert "access checks not written" in caplog.text
    [row] = await _person_rows(db_session, person.id)
    assert (row.action, row.outcome) == ("access.check", "failure")

    # The unset write marker is still held by the failed settle, so a retry
    # during its in-flight lease does not write the row again.
    await flush(db_session, _person_collector(person.id, _power("agents.read", other.id)), **ROUTE)
    assert len(await _person_rows(db_session, person.id)) == 1


async def test_an_undecided_note_in_a_mixed_collector_reloads_current_authority(db_session: AsyncSession) -> None:
    from shared import access_checks
    from fastapi import HTTPException
    from src.core.principal import UserPrincipal
    from src.services import access_check_writer
    from src.services.authorization.enforce import load_caller, require_permission

    home, other = await _org(db_session), await _org(db_session)
    person = await _person(db_session, home)
    token = access_checks.collect_run(uuid4(), person.id, _WORKFLOW_ID)
    try:
        caller = await load_caller(db_session, UserPrincipal(
            user_id=person.id, email=person.email, organization_id=home.id,
        ))
        with pytest.raises(HTTPException):
            require_permission(caller, "users.impersonate", other.id)
        access_checks.note("scope_switch", other.id)
        collector = access_checks.current()
    finally:
        access_checks.stop_collecting(token)
    assert collector is not None

    load_users: list[UUID] = []
    load_powers_for: list[UUID | None] = []
    real_load_user, real_load_powers = access_check_writer.load_run_user, access_check_writer.load_powers

    async def counted_user(db, user_id):
        load_users.append(user_id)
        return await real_load_user(db, user_id)

    async def counted_powers(db, workflow_id):
        load_powers_for.append(workflow_id)
        return await real_load_powers(db, workflow_id)

    with (
        patch.object(access_check_writer, "load_run_user", counted_user),
        patch.object(access_check_writer, "load_powers", counted_powers),
    ):
        await flush(db_session, collector, **ROUTE)

    assert load_users == [person.id]
    assert load_powers_for == [_WORKFLOW_ID]
    assert {row.resource_type for row in await _rows(db_session, collector)} == {"permission", "scope_switch"}


async def test_a_captured_run_as_decision_keeps_its_fresh_audit_subject(db_session: AsyncSession) -> None:
    from src.services import access_check_writer
    from src.services.authorization.explain import check_run_as

    home = await _org(db_session)
    person = await _impersonator(db_session, home, home)
    target = await _person(db_session, home)
    run_user = await access_check_writer.load_run_user(db_session, person.id)
    run_as_target = await access_check_writer.load_run_as_target(db_session, target.id)
    assert run_user is not None and run_as_target is not None
    note = Note(
        "run_as",
        home.id,
        {"run_as_user_id": str(target.id), "enforced": True},
        (run_user, check_run_as(run_user, None, run_as_target)),
    )
    loads: list[UUID] = []
    real_load_user = access_check_writer.load_run_user

    async def counted_user(db, user_id):
        loads.append(user_id)
        return await real_load_user(db, user_id)

    with patch.object(access_check_writer, "load_run_user", counted_user):
        await flush(db_session, _person_collector(person.id, note), **ROUTE)

    assert loads == [person.id]


async def test_deleted_original_user_does_not_erase_an_enforced_decision(db_session: AsyncSession) -> None:
    from shared import access_checks
    from fastapi import HTTPException
    from src.core.principal import UserPrincipal
    from src.services.authorization.enforce import load_caller, require_permission

    home = await _org(db_session)
    person = await _person(db_session, home)
    original_id = person.id
    token = access_checks.collect_run(uuid4(), original_id, _WORKFLOW_ID)
    try:
        caller = await load_caller(db_session, UserPrincipal(
            user_id=person.id, email=person.email, organization_id=home.id,
        ))
        with pytest.raises(HTTPException):
            require_permission(caller, "users.impersonate", home.id)
        collector = access_checks.current()
    finally:
        access_checks.stop_collecting(token)
    assert collector is not None
    await db_session.delete(person)
    await db_session.flush()

    await flush(db_session, collector, **ROUTE)

    [row] = await _rows(db_session, collector)
    assert (row.action, row.outcome, row.user_id) == ("access.check", "failure", None)
    assert row.details["trace"]["steps"][0]["facts"]["user_id"] == str(original_id)


async def test_judging_propagates_assertions_without_recording_an_operational_gap(monkeypatch) -> None:
    from src.services import access_check_writer as writer_module

    failure = AssertionError("invalid judge state")
    monkeypatch.setattr(writer_module, "judge", Mock(side_effect=failure))
    writer = Mock(stored_run_user_id=None, gap=AsyncMock())

    with pytest.raises(AssertionError, match="invalid judge state") as raised:
        await writer_module._judge_and_write(
            Mock(), writer, Mock(), None, Note("entry", None), None, direct=True,
        )

    assert raised.value is failure
    writer.gap.assert_not_awaited()


async def test_judging_records_operational_errors_as_retryable_gaps(monkeypatch) -> None:
    from src.services import access_check_writer as writer_module

    monkeypatch.setattr(writer_module, "judge", Mock(side_effect=TimeoutError("database unavailable")))
    writer = Mock(stored_run_user_id=None, gap=AsyncMock())

    completed = await writer_module._judge_and_write(
        Mock(), writer, Mock(), None, Note("entry", None), None, direct=True,
    )

    assert completed is False
    writer.gap.assert_awaited_once_with("entry", "observer_error:TimeoutError", None)


async def test_flush_contains_a_judging_assertion_without_changing_the_request(monkeypatch, caplog) -> None:
    from src.services import access_check_writer as writer_module

    monkeypatch.setattr(writer_module, "_write", AsyncMock(side_effect=AssertionError("invalid judge state")))
    collector = _collector(uuid4(), Note("entry", None))

    await flush(Mock(), collector, **ROUTE)

    assert collector.closed
    assert "access checks not written" in caplog.text
    assert "AssertionError" in caplog.text
