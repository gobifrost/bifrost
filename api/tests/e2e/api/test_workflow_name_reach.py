"""A workflow ID resolves to its name only within the caller's organization reach.

Exported telemetry identifies a workflow by ID only (see
``docs/architecture/otel-observability.md``). Workspace authors name workflows
after customers, so resolving a trace's workflow ID back to a name must stay
behind the same organization boundary as the rest of the platform.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from tests.e2e.conftest import write_and_register

CUSTOMER_LIKE_NAME = "Contoso Pediatric Dental - Payroll Export"

WORKFLOW_CONTENT = '''
from bifrost import workflow


@workflow
async def {func}() -> dict:
    return {{}}
'''


@pytest.fixture(scope="module")
def customer_named_workflow(e2e_client, platform_admin, org1):
    func = f"e2e_named_{uuid4().hex[:8]}"
    path = f"{func}.py"
    registered = write_and_register(
        e2e_client,
        platform_admin.headers,
        path,
        WORKFLOW_CONTENT.format(func=func),
        func,
        organization_id=org1["id"],
    )
    named = e2e_client.patch(
        f"/api/workflows/{registered['id']}",
        headers=platform_admin.headers,
        json={"name": CUSTOMER_LIKE_NAME, "display_name": CUSTOMER_LIKE_NAME},
    )
    assert named.status_code == 200, named.text
    yield registered["id"]
    e2e_client.delete(f"/api/files/editor?path={path}", headers=platform_admin.headers)


@pytest.mark.e2e
def test_a_workflow_id_resolves_to_its_name_only_within_reach(
    e2e_client, platform_admin, org2_user, customer_named_workflow
):
    inside = e2e_client.get(
        f"/api/workflows/{customer_named_workflow}", headers=platform_admin.headers
    )
    assert inside.status_code == 200, inside.text
    assert inside.json()["name"] == CUSTOMER_LIKE_NAME

    outside = e2e_client.get(
        f"/api/workflows/{customer_named_workflow}", headers=org2_user.headers
    )
    assert outside.status_code == 404, outside.text
    assert "Contoso" not in outside.text
    for path in (
        f"/api/workflows/{customer_named_workflow}/parameters",
        "/api/workflows",
    ):
        response = e2e_client.get(path, headers=org2_user.headers)
        assert "Contoso" not in response.text, (path, response.status_code)
