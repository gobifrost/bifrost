"""E2E: the identity a Solution's workflow runs as is install-local.

Deploy owns everything portable about a managed workflow, but the portable
manifest has no run identity and deploy preserves the column. An operator sets
it on the instance, like a workflow's endpoint keys: a PATCH that sets only
``run_identity_id`` succeeds on a managed workflow, every other edit still
refuses, redeploy keeps the choice, export leaves it out, and moving the
install refuses while a workflow's identity could not run in the new scope.
"""

from __future__ import annotations

import uuid
from uuid import UUID

import pytest
from sqlalchemy import delete, select

from src.core.constants import PROVIDER_ORG_ID
from src.models.enums import IdentityKind
from src.models.orm.audit import AuditLog
from src.models.orm.solutions import Solution
from src.models.orm.users import User
from src.services.solutions.capture import SolutionCaptureService
from src.services.solutions.deploy import solution_entity_id
from tests.e2e.platform.conftest import wait_for_deploy

pytestmark = pytest.mark.e2e

_MSG = "Solution-managed entities can only be managed by deployment methods."
_SOURCE = "from bifrost import workflow\n@workflow\nasync def w():\n    return {}\n"


def _install(e2e_client, headers) -> tuple[str, str, dict]:
    """A Global install with one workflow; returns (install id, workflow id, deploy body)."""
    slug = f"run-as-{uuid.uuid4().hex[:8]}"
    created = e2e_client.post(
        "/api/solutions",
        headers=headers,
        json={"slug": slug, "name": slug.upper(), "organization_id": None},
    )
    assert created.status_code in (200, 201), created.text
    solution_id = created.json()["id"]
    manifest_id = str(uuid.uuid4())
    body = {
        "python_files": {"workflows/w.py": _SOURCE},
        "workflows": [
            {
                "id": manifest_id,
                "name": f"w_{slug}",
                "function_name": "w",
                "path": "workflows/w.py",
                "type": "workflow",
                "access_level": "role_based",
            }
        ],
    }
    _deploy(e2e_client, headers, solution_id, body)
    workflow_id = str(solution_entity_id(UUID(solution_id), UUID(manifest_id)))
    return solution_id, workflow_id, body


def _deploy(e2e_client, headers, solution_id: str, body: dict) -> None:
    response = wait_for_deploy(
        e2e_client,
        e2e_client.post(f"/api/solutions/{solution_id}/deploy", headers=headers, json=body),
        headers,
    )
    assert response.status_code in (200, 201), response.text


async def _provider_identity(db_session) -> str:
    identity = await db_session.scalar(
        select(User.id).where(
            User.organization_id == PROVIDER_ORG_ID,
            User.identity_kind == IdentityKind.ORG_DEFAULT,
        )
    )
    return str(identity)


def _patch(e2e_client, headers, workflow_id: str, body: dict):
    return e2e_client.patch(f"/api/workflows/{workflow_id}", headers=headers, json=body)


def _run_identity(e2e_client, headers, workflow_id: str) -> str | None:
    shown = e2e_client.get(f"/api/workflows/{workflow_id}", headers=headers)
    assert shown.status_code == 200, shown.text
    return shown.json()["run_identity_id"]


@pytest.mark.asyncio
async def test_managed_workflow_takes_only_an_install_local_run_identity(
    e2e_client, platform_admin, org1, db_session
) -> None:
    headers = platform_admin.headers
    solution_id, workflow_id, body = _install(e2e_client, headers)
    provider = await _provider_identity(db_session)

    chosen = _patch(e2e_client, headers, workflow_id, {"run_identity_id": provider})
    assert chosen.status_code == 200, chosen.text
    assert chosen.json()["run_identity_id"] == provider
    audit = await db_session.scalar(
        select(AuditLog).where(
            AuditLog.action == "workflow.update",
            AuditLog.resource_id == UUID(workflow_id),
        )
    )
    assert audit is not None and audit.details is not None
    assert audit.details["run_identity_id"] == provider

    # The access panel sends clear_roles=false with the identity.
    again = _patch(
        e2e_client, headers, workflow_id, {"run_identity_id": provider, "clear_roles": False}
    )
    assert again.status_code == 200, again.text

    for broader in (
        {"run_identity_id": provider, "timeout_seconds": 5},
        {"run_identity_id": provider, "clear_roles": True},
        {"display_name": "renamed"},
        {},
    ):
        refused = _patch(e2e_client, headers, workflow_id, broader)
        assert refused.status_code == 409, (broader, refused.text)
        assert _MSG in refused.json()["detail"]

    # The scope rule still applies to a managed workflow.
    org_identity = await db_session.scalar(
        select(User.id).where(
            User.identity_kind == IdentityKind.ORG_DEFAULT,
            User.organization_id == UUID(org1["id"]),
        )
    )
    unfit = _patch(e2e_client, headers, workflow_id, {"run_identity_id": str(org_identity)})
    assert unfit.status_code == 422, unfit.text

    # Deploy neither carries nor clears it; export leaves it out.
    _deploy(e2e_client, headers, solution_id, body)
    assert _run_identity(e2e_client, headers, workflow_id) == provider
    solution = await db_session.get(Solution, UUID(solution_id))
    exported = await SolutionCaptureService(db_session).bundle_for(solution)
    assert all("run_identity_id" not in workflow for workflow in exported.workflows)

    cleared = _patch(e2e_client, headers, workflow_id, {"run_identity_id": None})
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["run_identity_id"] is None


@pytest.mark.asyncio
async def test_moving_an_install_refuses_a_run_identity_that_would_not_fit(
    e2e_client, platform_admin, org1, db_session
) -> None:
    headers = platform_admin.headers
    # The move validates database state before it writes anything. Seed those
    # rows directly so the separate redeploy test owns the deployment boundary.
    from src.models.orm.workflows import Workflow

    suffix = uuid.uuid4().hex[:8]
    solution = Solution(id=uuid.uuid4(), slug=f"move-{suffix}", name=f"Move {suffix}")
    workflow = Workflow(
        id=uuid.uuid4(),
        solution_id=solution.id,
        name=f"move_{suffix}",
        function_name="w",
        path="workflows/w.py",
        type="workflow",
    )
    persisted_solution_id = solution.id
    db_session.add(solution)
    await db_session.flush()
    db_session.add(workflow)
    solution_id, workflow_id = str(solution.id), str(workflow.id)
    await db_session.commit()
    try:
        provider = await _provider_identity(db_session)
        assert _patch(e2e_client, headers, workflow_id, {"run_identity_id": provider}).status_code == 200

        moved = e2e_client.patch(
            f"/api/solutions/{solution_id}", headers=headers, json={"organization_id": org1["id"]}
        )
        assert moved.status_code == 409, moved.text
        assert f"move_{suffix} runs as" in moved.json()["detail"]
        shown = e2e_client.get(f"/api/workflows/{workflow_id}", headers=headers)
        assert shown.json()["organization_id"] in (None, "")

        # Back on the default identity, the install moves and the workflow follows.
        assert _patch(e2e_client, headers, workflow_id, {"run_identity_id": None}).status_code == 200
        moved = e2e_client.patch(
            f"/api/solutions/{solution_id}", headers=headers, json={"organization_id": org1["id"]}
        )
        assert moved.status_code == 200, moved.text
        shown = e2e_client.get(f"/api/workflows/{workflow_id}", headers=headers)
        assert shown.json()["organization_id"] == org1["id"]
    finally:
        await db_session.execute(delete(Solution).where(Solution.id == persisted_solution_id))
        await db_session.commit()
