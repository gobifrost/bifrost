"""Black-box API contracts for held addressed-agent runs.

Held work is created by a real workflow runtime credential and remains inert
until its admitting connector releases it. These tests retain two real
dispatches only: one release and one ordinary enqueue. All admission and
revocation cases stop before worker dispatch.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from src.models.enums import ExecutionStatus
from src.models.orm.agent_runs import AgentRun
from src.models.orm.agent_intake import AgentIntakeReceipt
from src.models.orm.audit import AuditLog
from src.models.orm.executions import Execution
from shared.builtin_roles import USER_BASE_PERMISSIONS
from src.models.orm.organizations import Organization
from src.models.orm.users import Role, User
from src.models.orm.workflow_permissions import WorkflowPermissionGrant
from src.models.orm.workflows import Workflow
from src.services.authorization.tokens import RuntimeSubject, issue_run_refresh_token
from tests.unit.authorization.committed_runs import World


pytestmark = pytest.mark.e2e

_WORKFLOW_PERMISSIONS = (
    "ai.execute",
    "agents.readbasic",
    # Required only to authorize the workflow's cross-employee ``run_as``.
    "users.impersonate",
    # Revalidated at release independently of the Run As grant above.
    "agents.execute",
    "workflows.execute",
)


@dataclass(frozen=True)
class HeldAdmissionWorld:
    organization_id: UUID
    workflow_id: UUID
    execution_id: UUID
    same_workflow_execution_id: UUID
    other_workflow_id: UUID
    other_execution_id: UUID
    user_id: UUID
    other_user_id: UUID
    run_as_user_id: UUID
    run_as_role_id: UUID
    connector_base_role_id: UUID
    agent_id: str
    agent_name: str


async def _seed_world(engine: AsyncEngine) -> HeldAdmissionWorld:
    """Create two live workflow credentials in one organization.

    The first owns both the addressed conversation and the configured reply
    workflow.  The second has the same organization reach but is deliberately
    not the configured replier.
    """
    async with AsyncSession(engine, expire_on_commit=False) as session:
        world = World(session)
        organization = await world.organization()
        user = await world.person(organization)
        # The builtin User role grants agents.execute at home independently
        # of a workflow grant. Isolate the grant under test.
        connector_base_role = await world.role(*sorted(USER_BASE_PERMISSIONS - {"agents.execute"}))
        user.base_role_id = connector_base_role.id
        workflow = await world.workflow(
            organization,
            grants=_WORKFLOW_PERMISSIONS,
            permission_mode="restricted",
        )
        execution = await world.execution(
            run_user=user,
            workflow=workflow,
            organization=organization,
            status=ExecutionStatus.RUNNING,
        )
        other_user = await world.person(organization)
        same_workflow_execution = await world.execution(
            run_user=other_user,
            workflow=workflow,
            organization=organization,
            status=ExecutionStatus.RUNNING,
        )
        other_workflow = await world.workflow(
            organization,
            grants=_WORKFLOW_PERMISSIONS,
            permission_mode="restricted",
        )
        other_execution = await world.execution(
            run_user=other_user,
            workflow=other_workflow,
            organization=organization,
            status=ExecutionStatus.RUNNING,
        )
        run_as_user = await world.person(organization)
        run_as_user.email = f"held-employee-{uuid4().hex}@example.com"
        run_as_user.is_verified = True
        run_as_role = await world.role("agents.readbasic", "agents.execute")
        await world.assign(
            run_as_user, run_as_role.id, ("organization", organization.id)
        )
        await session.commit()
        return HeldAdmissionWorld(
            organization_id=organization.id,
            workflow_id=workflow.id,
            execution_id=execution.id,
            same_workflow_execution_id=same_workflow_execution.id,
            other_workflow_id=other_workflow.id,
            other_execution_id=other_execution.id,
            user_id=user.id,
            other_user_id=other_user.id,
            run_as_user_id=run_as_user.id,
            run_as_role_id=run_as_role.id,
            connector_base_role_id=connector_base_role.id,
            agent_id="",
            agent_name="",
        )


async def _remove_world(engine: AsyncEngine, world: HeldAdmissionWorld) -> None:
    """Remove durable runtime fixtures after the API has deleted the agent."""
    async with AsyncSession(engine) as session:
        workflow_ids = (world.workflow_id, world.other_workflow_id)
        user_ids = (world.user_id, world.other_user_id, world.run_as_user_id)
        execution_ids = (
            world.execution_id,
            world.same_workflow_execution_id,
            world.other_execution_id,
        )
        await session.execute(delete(Execution).where(Execution.id.in_(execution_ids)))
        await session.execute(
            delete(WorkflowPermissionGrant).where(
                WorkflowPermissionGrant.workflow_id.in_(workflow_ids)
            )
        )
        await session.execute(delete(Workflow).where(Workflow.id.in_(workflow_ids)))
        await session.execute(delete(User).where(User.id.in_(user_ids)))
        await session.execute(delete(Role).where(Role.id.in_((world.run_as_role_id, world.connector_base_role_id))))
        await session.execute(
            delete(AuditLog).where(AuditLog.organization_id == world.organization_id)
        )
        await session.execute(
            delete(Organization).where(Organization.id == world.organization_id)
        )
        await session.commit()


@pytest.fixture
def held_admission_world(
    async_engine, e2e_client, platform_admin
) -> Iterator[HeldAdmissionWorld]:
    world = asyncio.run(_seed_world(async_engine))
    agent_name = f"Held Enqueue Agent {uuid4().hex[:8]}"
    created = e2e_client.post(
        "/api/agents",
        headers=platform_admin.headers,
        json={
            "name": agent_name,
            "description": "Agent for held enqueue API coverage.",
            "system_prompt": "Return a brief acknowledgement.",
            "channels": ["chat"],
            "access_level": "authenticated",
            "organization_id": str(world.organization_id),
            "max_run_timeout": 5,
        },
    )
    assert created.status_code == 201, created.text
    world = replace(world, agent_id=created.json()["id"], agent_name=agent_name)
    try:
        yield world
    finally:
        deleted = e2e_client.delete(
            f"/api/agents/{world.agent_id}", headers=platform_admin.headers
        )
        assert deleted.status_code == 204, deleted.text
        asyncio.run(_remove_world(async_engine, world))


def _runtime_headers(e2e_client, execution_id: UUID) -> dict[str, str]:
    """Redeem a live workflow refresh token through the actual auth route."""
    refresh = issue_run_refresh_token(RuntimeSubject("workflow_execution", execution_id))
    response = e2e_client.post("/auth/refresh", json={"refresh_token": refresh})
    assert response.status_code == 200, response.text
    return {
        "Authorization": f"Bearer {response.json()['access_token']}",
        "Content-Type": "application/json",
    }


def _hold(
    e2e_client,
    world: HeldAdmissionWorld,
    headers: dict[str, str],
    *,
    run_as: UUID | None = None,
) -> tuple[dict, dict[str, object]]:
    message_id = _append_message(e2e_client, world, headers)
    body = _hold_body(world, message_id, run_as=run_as)
    held = _post_hold(e2e_client, headers, body)
    assert held.status_code == 202, held.text
    receipt = held.json()
    assert receipt["status"] == "held"
    return receipt, body


def _append_message(
    e2e_client, world: HeldAdmissionWorld, headers: dict[str, str]
) -> str:
    appended = e2e_client.post(
        "/api/threads/append",
        headers=headers,
        json={
            "address": {
                "subject": "ticket.held-enqueue",
                "tenant_id": f"held-{uuid4().hex}",
                "external_conversation_id": "ticket-42",
            },
            "external_message_id": uuid4().hex,
            "content": "Please hold this verified request until the connector releases it.",
            "organization_id": str(world.organization_id),
        },
    )
    assert appended.status_code == 201, appended.text
    return appended.json()["message_id"]


def _hold_body(
    world: HeldAdmissionWorld, message_id: str, *, run_as: UUID | None = None
) -> dict[str, object]:
    body: dict[str, object] = {
        "agent_name": world.agent_name,
        "message_id": message_id,
        "input": {"ticket_id": 42},
        "reply_workflow_id": str(world.workflow_id),
    }
    if run_as is not None:
        body["run_as"] = str(run_as)
    return body


def _post_hold(e2e_client, headers: dict[str, str], body: dict[str, object]):
    return e2e_client.post(
        "/api/agent-runs/hold",
        headers=headers,
        json=body,
    )


def _run(e2e_client, run_id: str, headers: dict[str, str]) -> dict:
    response = e2e_client.get(f"/api/agent-runs/{run_id}", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _execution_actor(
    engine: AsyncEngine, run_id: str
) -> tuple[UUID | None, UUID | None]:
    async with AsyncSession(engine) as session:
        run = await session.get(AgentRun, UUID(run_id))
        assert run is not None
        return run.permission_workflow_id, run.acting_user_id


async def _message_hold_effects(engine: AsyncEngine, message_id: str) -> tuple[int, int]:
    """Return durable intake-receipt and run counts for one incoming message."""
    async with AsyncSession(engine) as session:
        message_uuid = UUID(message_id)
        receipts = await session.scalar(
            select(func.count()).where(AgentIntakeReceipt.message_id == message_uuid)
        )
        runs = await session.scalar(
            select(func.count())
            .select_from(AgentRun)
            .join(AgentIntakeReceipt, AgentIntakeReceipt.run_id == AgentRun.id)
            .where(AgentIntakeReceipt.message_id == message_uuid)
        )
        return int(receipts or 0), int(runs or 0)


def test_held_addressed_agent_run_remains_nonrunnable_before_release(
    e2e_client, held_admission_world
) -> None:
    headers = _runtime_headers(e2e_client, held_admission_world.execution_id)

    receipt, _ = _hold(e2e_client, held_admission_world, headers)

    assert _run(e2e_client, receipt["run_id"], headers)["status"] == "held"


def test_admitting_workflow_releases_a_held_run_as_another_employee_idempotently(
    e2e_client, async_engine, held_admission_world, platform_admin
) -> None:
    headers = _runtime_headers(e2e_client, held_admission_world.execution_id)
    message_id = _append_message(e2e_client, held_admission_world, headers)
    hold_body = _hold_body(
        held_admission_world,
        run_as=held_admission_world.run_as_user_id,
        message_id=message_id,
    )
    # The workflow connector and the selected employee have distinct current
    # authorization. The employee retains its role while the connector loses
    # ``agents.execute``, so admission must stop before persisting a receipt
    # or held run.
    asyncio.run(_revoke_agent_execution(async_engine, held_admission_world.workflow_id))
    connector_revoked_headers = _runtime_headers(
        e2e_client, held_admission_world.execution_id
    )
    connector_refused = _post_hold(
        e2e_client, connector_revoked_headers, hold_body
    )
    assert connector_refused.status_code == 403, connector_refused.text
    assert asyncio.run(_message_hold_effects(async_engine, message_id)) == (0, 0)

    asyncio.run(_grant_agent_execution(async_engine, held_admission_world.workflow_id))
    headers = _runtime_headers(e2e_client, held_admission_world.execution_id)
    held = _post_hold(e2e_client, headers, hold_body)
    assert held.status_code == 202, held.text
    receipt = held.json()
    assert receipt["status"] == "held"
    run = _run(e2e_client, receipt["run_id"], headers)
    assert run["run_as_user_id"] == str(held_admission_world.run_as_user_id)
    assert run["caller_user_id"] == str(held_admission_world.user_id)
    permission_workflow_id, acting_user_id = asyncio.run(
        _execution_actor(async_engine, receipt["run_id"])
    )
    assert permission_workflow_id is None
    assert acting_user_id == held_admission_world.run_as_user_id

    same_workflow_other_actor = _runtime_headers(
        e2e_client, held_admission_world.same_workflow_execution_id
    )
    refused = e2e_client.post(
        f"/api/agent-runs/{receipt['run_id']}/start",
        headers=same_workflow_other_actor,
    )
    assert refused.status_code == 404, refused.text
    assert _run(e2e_client, receipt["run_id"], headers)["status"] == "held"

    # Revoking the employee selected by ``run_as`` is distinct from revoking
    # the workflow's ``agents.execute`` grant: no agent dispatch is allowed
    # while that selected actor is inactive.
    disabled = e2e_client.patch(
        f"/api/users/{held_admission_world.run_as_user_id}",
        headers=platform_admin.headers,
        json={"is_active": False},
    )
    assert disabled.status_code == 200, disabled.text
    refreshed_headers = _runtime_headers(e2e_client, held_admission_world.execution_id)
    actor_refused = e2e_client.post(
        f"/api/agent-runs/{receipt['run_id']}/start", headers=refreshed_headers
    )
    assert actor_refused.status_code == 403, actor_refused.text
    assert _run(e2e_client, receipt["run_id"], refreshed_headers)["status"] == "held"

    restored = e2e_client.patch(
        f"/api/users/{held_admission_world.run_as_user_id}",
        headers=platform_admin.headers,
        json={"is_active": True},
    )
    assert restored.status_code == 200, restored.text
    release_headers = _runtime_headers(e2e_client, held_admission_world.execution_id)

    def start_once():
        return e2e_client.post(
            f"/api/agent-runs/{receipt['run_id']}/start", headers=release_headers
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = tuple(pool.map(lambda _ignored: start_once(), range(2)))

    for response in (first, second):
        assert response.status_code == 202, response.text
        assert response.json()["run_id"] == receipt["run_id"]
        assert response.json()["status"] != "held"
    assert any(response.json()["status"] == "queued" for response in (first, second))

    repeated_hold = _post_hold(e2e_client, release_headers, hold_body)
    assert repeated_hold.status_code == 202, repeated_hold.text
    assert repeated_hold.json()["run_id"] == receipt["run_id"]
    assert repeated_hold.json()["status"] != "held"


def test_ordinary_named_agent_enqueue_remains_queued(
    e2e_client, held_admission_world
) -> None:
    headers = _runtime_headers(e2e_client, held_admission_world.execution_id)

    accepted = e2e_client.post(
        "/api/agent-runs/enqueue",
        headers=headers,
        json={"agent_name": held_admission_world.agent_name, "input": {"ticket_id": 43}},
    )

    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["status"] == "queued"


def test_nonmatching_connector_cannot_release_held_run(
    e2e_client, held_admission_world
) -> None:
    owner_headers = _runtime_headers(e2e_client, held_admission_world.execution_id)
    receipt, _ = _hold(e2e_client, held_admission_world, owner_headers)
    other_headers = _runtime_headers(e2e_client, held_admission_world.other_execution_id)

    rejected = e2e_client.post(
        f"/api/agent-runs/{receipt['run_id']}/start", headers=other_headers
    )

    assert rejected.status_code == 404, rejected.text
    assert _run(e2e_client, receipt["run_id"], owner_headers)["status"] == "held"


async def _revoke_agent_execution(engine: AsyncEngine, workflow_id: UUID) -> None:
    async with AsyncSession(engine) as session:
        await session.execute(
            delete(WorkflowPermissionGrant).where(
                WorkflowPermissionGrant.workflow_id == workflow_id,
                WorkflowPermissionGrant.permission == "agents.execute",
            )
        )
        await session.commit()


async def _grant_agent_execution(engine: AsyncEngine, workflow_id: UUID) -> None:
    async with AsyncSession(engine) as session:
        session.add(
            WorkflowPermissionGrant(
                workflow_id=workflow_id,
                permission="agents.execute",
            )
        )
        await session.commit()


def test_revoked_workflow_actor_cannot_release_held_run(
    e2e_client, async_engine, held_admission_world
) -> None:
    headers = _runtime_headers(e2e_client, held_admission_world.execution_id)
    receipt, hold_body = _hold(e2e_client, held_admission_world, headers)

    asyncio.run(_revoke_agent_execution(async_engine, held_admission_world.workflow_id))
    revoked_headers = _runtime_headers(e2e_client, held_admission_world.execution_id)
    repeated_hold = _post_hold(e2e_client, revoked_headers, hold_body)
    assert repeated_hold.status_code == 403, repeated_hold.text
    assert _run(e2e_client, receipt["run_id"], revoked_headers)["status"] == "held"
    rejected = e2e_client.post(
        f"/api/agent-runs/{receipt['run_id']}/start", headers=revoked_headers
    )

    assert rejected.status_code == 403, rejected.text
    assert _run(e2e_client, receipt["run_id"], revoked_headers)["status"] == "held"
