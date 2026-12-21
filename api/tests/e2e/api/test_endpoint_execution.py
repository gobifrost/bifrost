"""
E2E tests for workflow endpoint execution.

Tests the /api/endpoints/{workflow_id} functionality including:
- Dynamic OpenAPI generation for endpoint-enabled workflows
- API key authentication via X-Bifrost-Key header
- HTTP method restrictions
- Parameter passing via query string and request body
- Sync execution and result handling
"""

import pytest

from tests.e2e.conftest import write_and_register


ENDPOINT_WORKFLOW_CONTENT = '''"""E2E Endpoint Workflow"""
from bifrost import workflow

@workflow(
    name="e2e_endpoint_workflow",
    description="E2E test workflow exposed as HTTP endpoint",
)
async def e2e_endpoint_workflow(message: str, count: int = 1) -> dict:
    """Returns a greeting message repeated count times."""
    messages = [message] * count
    return {
        "status": "success",
        "message": message,
        "count": count,
        "messages": messages,
    }
'''

POST_ONLY_WORKFLOW_CONTENT = '''"""E2E POST-only Endpoint Workflow"""
from bifrost import workflow

@workflow(
    name="e2e_endpoint_post_only",
    description="E2E test workflow that only accepts POST requests",
)
async def e2e_endpoint_post_only(data: str) -> dict:
    """Workflow that only accepts POST requests."""
    return {
        "status": "success",
        "data": data,
        "method": "POST",
    }
'''


def _enable_endpoint(e2e_client, headers, workflow_id, allowed_methods):
    response = e2e_client.patch(
        f"/api/workflows/{workflow_id}",
        headers=headers,
        json={
            "endpoint_enabled": True,
            "allowed_methods": allowed_methods,
            "execution_mode": "sync",
        },
    )
    assert response.status_code == 200, f"Failed to enable endpoint: {response.text}"
    return response.json()


@pytest.fixture(scope="module")
def endpoint_workflow_file(e2e_client, platform_admin):
    result = write_and_register(
        e2e_client,
        platform_admin.headers,
        "e2e_endpoint_workflow.py",
        ENDPOINT_WORKFLOW_CONTENT,
        "e2e_endpoint_workflow",
    )

    _enable_endpoint(e2e_client, platform_admin.headers, result["id"], ["GET", "POST"])

    yield result

    e2e_client.delete(
        "/api/files/editor?path=e2e_endpoint_workflow.py",
        headers=platform_admin.headers,
    )


@pytest.fixture(scope="module")
def post_only_workflow_file(e2e_client, platform_admin):
    result = write_and_register(
        e2e_client,
        platform_admin.headers,
        "e2e_endpoint_post_only.py",
        POST_ONLY_WORKFLOW_CONTENT,
        "e2e_endpoint_post_only",
    )

    _enable_endpoint(e2e_client, platform_admin.headers, result["id"], ["POST"])

    yield result

    e2e_client.delete(
        "/api/files/editor?path=e2e_endpoint_post_only.py",
        headers=platform_admin.headers,
    )


@pytest.fixture(scope="module")
def endpoint_workflow_id(endpoint_workflow_file):
    return endpoint_workflow_file["id"]


@pytest.fixture(scope="module")
def post_only_workflow_id(post_only_workflow_file):
    return post_only_workflow_file["id"]


@pytest.fixture(scope="module")
def endpoint_api_key(e2e_client, platform_admin, endpoint_workflow_file):
    workflow_id = endpoint_workflow_file["id"]

    list_response = e2e_client.get(
        "/api/workflow-keys",
        headers=platform_admin.headers,
        params={"workflow_id": workflow_id},
    )

    if list_response.status_code == 200:
        keys = list_response.json()
        for existing_key in keys:
            e2e_client.delete(
                f"/api/workflow-keys/{existing_key['id']}",
                headers=platform_admin.headers,
            )

    response = e2e_client.post(
        "/api/workflow-keys",
        headers=platform_admin.headers,
        json={
            "workflow_id": workflow_id,
            "description": "E2E test API key",
        },
    )
    assert response.status_code == 201, f"Failed to create API key: {response.text}"

    key_data = response.json()
    assert "raw_key" in key_data, "Response should include raw_key"

    yield key_data["raw_key"]

    if "id" in key_data:
        e2e_client.delete(
            f"/api/workflow-keys/{key_data['id']}",
            headers=platform_admin.headers,
        )


@pytest.fixture(scope="module")
def post_only_api_key(e2e_client, platform_admin, post_only_workflow_file):
    workflow_id = post_only_workflow_file["id"]

    list_response = e2e_client.get(
        "/api/workflow-keys",
        headers=platform_admin.headers,
        params={"workflow_id": workflow_id},
    )

    if list_response.status_code == 200:
        keys = list_response.json()
        for existing_key in keys:
            e2e_client.delete(
                f"/api/workflow-keys/{existing_key['id']}",
                headers=platform_admin.headers,
            )

    response = e2e_client.post(
        "/api/workflow-keys",
        headers=platform_admin.headers,
        json={
            "workflow_id": workflow_id,
            "description": "E2E test POST-only key",
        },
    )
    assert response.status_code == 201, f"Failed to create API key: {response.text}"

    key_data = response.json()

    yield key_data["raw_key"]

    if "id" in key_data:
        e2e_client.delete(
            f"/api/workflow-keys/{key_data['id']}",
            headers=platform_admin.headers,
        )


@pytest.mark.e2e
class TestWorkflowEndpointOpenAPI:
    def test_openapi_spec_available(self, e2e_client):
        response = e2e_client.get("/openapi.json")
        assert response.status_code == 200, (
            f"OpenAPI spec not available: {response.text}"
        )
        spec = response.json()
        assert "openapi" in spec
        assert "paths" in spec

    def test_openapi_has_endpoint_security_scheme(self, e2e_client):
        response = e2e_client.get("/openapi.json")
        assert response.status_code == 200
        spec = response.json()

        schemes = spec.get("components", {}).get("securitySchemes", {})
        assert "BifrostApiKey" in schemes, "Missing BifrostApiKey security scheme"

        api_key_scheme = schemes["BifrostApiKey"]
        assert api_key_scheme["type"] == "apiKey"
        assert api_key_scheme["in"] == "header"
        assert api_key_scheme["name"] == "X-Bifrost-Key"

    def test_openapi_has_execute_response_schema(self, e2e_client):
        response = e2e_client.get("/openapi.json")
        assert response.status_code == 200
        spec = response.json()

        schemas = spec.get("components", {}).get("schemas", {})
        assert "EndpointExecuteResponse" in schemas, (
            "Missing EndpointExecuteResponse schema"
        )

        response_schema = schemas["EndpointExecuteResponse"]
        assert "execution_id" in response_schema.get("properties", {})
        assert "status" in response_schema.get("properties", {})


@pytest.mark.e2e
class TestWorkflowEndpointAuthentication:
    def test_endpoint_requires_api_key(self, e2e_client, endpoint_workflow_id):
        response = e2e_client.post(f"/api/endpoints/{endpoint_workflow_id}")
        assert response.status_code == 422, f"Expected 422, got: {response.status_code}"

    def test_invalid_api_key_returns_401(self, e2e_client, endpoint_workflow_id):
        response = e2e_client.post(
            f"/api/endpoints/{endpoint_workflow_id}",
            headers={"X-Bifrost-Key": "invalid_key_12345"},
        )
        assert response.status_code == 401, f"Expected 401, got: {response.status_code}"
        assert "Invalid" in response.json().get("detail", "")

    def test_invalid_uuid_returns_400(self, e2e_client):
        response = e2e_client.post(
            "/api/endpoints/not-a-uuid",
            headers={"X-Bifrost-Key": "some_key"},
        )
        assert response.status_code == 400, f"Expected 400, got: {response.status_code}"


@pytest.mark.e2e
class TestWorkflowEndpointExecution:
    def test_execute_endpoint_via_post(
        self,
        e2e_client,
        endpoint_workflow_file,
        endpoint_workflow_id,
        endpoint_api_key,
    ):
        response = e2e_client.post(
            f"/api/endpoints/{endpoint_workflow_id}",
            headers={"X-Bifrost-Key": endpoint_api_key},
            json={"message": "Hello E2E", "count": 3},
            timeout=60.0,
        )

        assert response.status_code == 200, (
            f"Endpoint execution failed: {response.text}"
        )

        result = response.json()
        assert "execution_id" in result
        assert result["status"] in ["Success", "Completed", "success", "completed"], (
            f"Unexpected status: {result.get('status')}"
        )

        if result.get("result"):
            assert result["result"].get("message") == "Hello E2E"
            assert result["result"].get("count") == 3
            assert len(result["result"].get("messages", [])) == 3

    def test_execute_endpoint_via_get(
        self,
        e2e_client,
        endpoint_workflow_file,
        endpoint_workflow_id,
        endpoint_api_key,
    ):
        response = e2e_client.get(
            f"/api/endpoints/{endpoint_workflow_id}",
            headers={"X-Bifrost-Key": endpoint_api_key},
            params={"message": "Hello GET", "count": "2"},
            timeout=60.0,
        )

        assert response.status_code == 200, (
            f"Endpoint execution failed: {response.text}"
        )

        result = response.json()
        assert "execution_id" in result
        assert result["status"] in ["Success", "Completed", "success", "completed"]

    def test_method_not_allowed(
        self,
        e2e_client,
        endpoint_workflow_file,
        endpoint_workflow_id,
        endpoint_api_key,
    ):
        response = e2e_client.delete(
            f"/api/endpoints/{endpoint_workflow_id}",
            headers={"X-Bifrost-Key": endpoint_api_key},
        )

        assert response.status_code == 405, f"Expected 405, got: {response.status_code}"
        assert "not allowed" in response.json().get("detail", "").lower()

    def test_workflow_not_found(self, e2e_client, endpoint_api_key):
        response = e2e_client.post(
            "/api/endpoints/00000000-0000-0000-0000-000000000000",
            headers={"X-Bifrost-Key": endpoint_api_key},
        )

        assert response.status_code in [401, 404], (
            f"Expected 401 or 404, got: {response.status_code}"
        )


@pytest.mark.e2e
class TestPostOnlyEndpoint:
    def test_post_only_rejects_get(
        self,
        e2e_client,
        post_only_workflow_file,
        post_only_workflow_id,
        post_only_api_key,
    ):
        response = e2e_client.get(
            f"/api/endpoints/{post_only_workflow_id}",
            headers={"X-Bifrost-Key": post_only_api_key},
        )

        assert response.status_code == 405, f"Expected 405, got: {response.status_code}"

    def test_post_only_accepts_post(
        self,
        e2e_client,
        post_only_workflow_file,
        post_only_workflow_id,
        post_only_api_key,
    ):
        response = e2e_client.post(
            f"/api/endpoints/{post_only_workflow_id}",
            headers={"X-Bifrost-Key": post_only_api_key},
            json={"data": "test data"},
            timeout=60.0,
        )

        assert response.status_code == 200, f"POST failed: {response.text}"
        result = response.json()
        assert result["status"] in ["Success", "Completed", "success", "completed"]


@pytest.mark.e2e
class TestEndpointExecutionResult:
    def test_result_has_execution_id(
        self,
        e2e_client,
        endpoint_workflow_file,
        endpoint_workflow_id,
        endpoint_api_key,
    ):
        response = e2e_client.post(
            f"/api/endpoints/{endpoint_workflow_id}",
            headers={"X-Bifrost-Key": endpoint_api_key},
            json={"message": "Result test", "count": 1},
            timeout=60.0,
        )

        result = response.json()
        assert "execution_id" in result
        assert result["execution_id"]

    def test_result_has_status(
        self,
        e2e_client,
        endpoint_workflow_file,
        endpoint_workflow_id,
        endpoint_api_key,
    ):
        response = e2e_client.post(
            f"/api/endpoints/{endpoint_workflow_id}",
            headers={"X-Bifrost-Key": endpoint_api_key},
            json={"message": "Status test", "count": 1},
            timeout=60.0,
        )

        result = response.json()
        assert "status" in result

    def test_result_contains_workflow_output(
        self,
        e2e_client,
        endpoint_workflow_file,
        endpoint_workflow_id,
        endpoint_api_key,
    ):
        response = e2e_client.post(
            f"/api/endpoints/{endpoint_workflow_id}",
            headers={"X-Bifrost-Key": endpoint_api_key},
            json={"message": "Output test", "count": 2},
            timeout=60.0,
        )

        result = response.json()
        if result.get("status") in ["Success", "Completed", "success", "completed"]:
            assert "result" in result
            result_data = result.get("result", {})
            if result_data:
                assert result_data.get("message") == "Output test"
                assert result_data.get("count") == 2
                assert len(result_data.get("messages", [])) == 2


@pytest.mark.e2e
def test_maintenance_blocks_sync_and_mcp_until_resume(
    e2e_client, platform_admin, org1_user, endpoint_workflow_id, endpoint_api_key, human_minter
):
    from uuid import uuid4

    human_minter(platform_admin)
    path = "/api/platform/maintenance"
    headers = platform_admin.headers
    assert e2e_client.post(f"{path}/drain", headers=org1_user.headers).status_code == 403
    response = e2e_client.post(f"{path}/drain", headers=headers)
    assert response.status_code == 200, response.text
    generation = response.json()["generation"]
    mcp_headers = {**headers, "Accept": "application/json, text/event-stream"}
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    try:
        assert e2e_client.post(f"{path}/drain", headers=headers).json()["generation"] == generation
        assert e2e_client.post(f"{path}/resume/{uuid4()}", headers=headers).status_code == 409
        assert e2e_client.get(f"{path}/status", headers=headers).json()["draining"]
        refused = e2e_client.post(
            f"/api/endpoints/{endpoint_workflow_id}", headers={"X-Bifrost-Key": endpoint_api_key},
            json={"message": "maintenance"},
        )
        assert refused.status_code == 503, refused.text
        assert refused.headers["Retry-After"] == "30"
        assert "execution_id" not in refused.json()
        assert e2e_client.post("/mcp", headers=mcp_headers, json=payload).status_code == 503
    finally:
        resumed = e2e_client.post(f"{path}/resume/{generation}", headers=headers)
        assert resumed.status_code == 200, resumed.text
    assert not resumed.json()["draining"]
    assert e2e_client.post("/mcp", headers=mcp_headers, json=payload).status_code == 200
