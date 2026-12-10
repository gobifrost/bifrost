"""Exercise SDK registration through a worker and read the persisted execution."""

import json
from uuid import uuid4

import pytest

from tests.e2e.conftest import execute_workflow_sync, write_and_register

FAKE_CREDENTIAL = "fake-magic-login-credential-for-redaction"
FAKE_URL = f"https://bifrost.invalid/auth/magic-link#token={FAKE_CREDENTIAL}"
DISPLAY_NAME = "Review Desk"
MESSAGE = f"Issued for {DISPLAY_NAME} using [REDACTED] and [REDACTED]"


@pytest.fixture(scope="module")
def redaction_workflow(e2e_client, platform_admin, org1):
    name = f"magic_login_redaction_{uuid4().hex[:8]}"
    path = f"{name}.py"
    source = f"""
import logging
from importlib import import_module
from unittest.mock import AsyncMock, patch

from httpx import Response
from bifrost import users, workflow


@workflow
async def {name}(fail: bool = False):
    client = AsyncMock()
    client.engine_request.return_value = Response(201, json={{
        "link_id": "fake-link-id",
        "expires_at": "2030-01-01T00:00:00Z",
        "url": {FAKE_URL!r},
    }})
    sdk = import_module("bifrost.users")
    with patch.object(sdk, "get_client", return_value=client):
        link = await users.create_magic_link(
            "fake-user-id", display_name={DISPLAY_NAME!r}, branding_app_slug="review-desk",
        )
    assert link.url == {FAKE_URL!r}
    assert client.engine_request.call_args.kwargs["json"]["display_name"] == {DISPLAY_NAME!r}
    assert client.engine_request.call_args.kwargs["json"]["branding_app_slug"] == "review-desk"
    credential = link.url.split("#token=", 1)[1]
    message = f"Issued for {DISPLAY_NAME} using {{link.url}} and {{credential}}"
    logging.getLogger(__name__).info(message)
    if fail:
        raise RuntimeError(message)
    return {{
        "url": link.url,
        "credential": credential,
        "display_name": {DISPLAY_NAME!r},
        "by_link": {{link.url: "deliverable"}},
    }}
"""
    registered = write_and_register(
        e2e_client, platform_admin.headers, path, source, name, organization_id=org1["id"],
    )
    yield registered
    e2e_client.delete(f"/api/files/editor?path={path}", headers=platform_admin.headers)


@pytest.mark.parametrize("fail", [False, True], ids=["result", "error"])
def test_magic_login_credential_is_masked_in_stored_execution(
    e2e_client, platform_admin, redaction_workflow, fail,
):
    headers = platform_admin.headers
    execution = execute_workflow_sync(
        e2e_client, headers, redaction_workflow["id"], input_data={"fail": fail},
    )
    execution_id = execution["execution_id"]
    detail_response = e2e_client.get(f"/api/executions/{execution_id}", headers=headers)
    logs_response = e2e_client.get(f"/api/executions/{execution_id}/logs", headers=headers)
    assert detail_response.status_code == logs_response.status_code == 200
    detail = detail_response.json()
    logs = logs_response.json()
    assert MESSAGE in {entry["message"] for entry in logs}
    assert FAKE_CREDENTIAL not in json.dumps({"detail": detail, "logs": logs})

    if fail:
        assert detail["status"] == "Failed"
        assert MESSAGE in detail["error_message"]
    else:
        assert detail["status"] == "Success"
        assert detail["variables"]["credential"] == "[REDACTED]"
        assert detail["result"] == {
            "url": "[REDACTED]",
            "credential": "[REDACTED]",
            "display_name": DISPLAY_NAME,
            "by_link": {"[REDACTED_KEY_1]": "deliverable"},
        }
