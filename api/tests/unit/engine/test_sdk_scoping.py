"""
Which organization a workflow execution runs in.

- Org-scoped workflows run in the workflow's organization
- Global workflows run in the caller's organization
"""

from unittest.mock import AsyncMock, Mock, patch

import pytest

from src.jobs.consumers.workflow_execution import WorkflowExecutionConsumer
from src.sdk.context import ExecutionContext, Organization
from src.services.execution.process_pool import CredentialRoute

CONSUMER = "src.jobs.consumers.workflow_execution"
EXECUTION_ID = "00000000-0000-0000-0000-000000000001"
WORKFLOW_ID = "00000000-0000-0000-0000-000000000002"
WORKFLOW_ORG = "00000000-0000-0000-0000-00000000000a"
CALLER_ORG = "00000000-0000-0000-0000-00000000000b"


async def _run_through_consumer(
    workflow_org: str | None, caller_org: str | None
) -> tuple[dict, dict]:
    """Return what the consumer writes to the execution row and sends to the worker."""
    metadata = {
        "name": "scoped", "function_name": "run", "path": "workflows/scoped.py",
        "type": "workflow", "cache_ttl_seconds": 0, "timeout_seconds": 300,
        "time_saved": 0, "value": 0, "organization_id": workflow_org, "solution_id": None,
    }
    claimed = {
        "execution_id": EXECUTION_ID,
        "workflow_id": WORKFLOW_ID,
        "script_name": None,
        "parameters": {},
        "org_id": caller_org,
        "user_id": "00000000-0000-0000-0000-0000000000aa",
        "user_name": "Person",
        "user_email": "p@example.com",
        "lineage": None,
    }

    async def organization(_repository, org_id: str) -> Organization:
        return Organization(id=org_id, name="Org", is_active=True)

    consumer = WorkflowExecutionConsumer.__new__(WorkflowExecutionConsumer)
    consumer._redis_client = AsyncMock()
    consumer._pool = AsyncMock()
    consumer._pool.credential_route = Mock(return_value=CredentialRoute(1))
    with (
        patch(f"{CONSUMER}.create_execution", new=AsyncMock()) as create,
        patch(f"{CONSUMER}.publish_execution_update", new=AsyncMock()),
        patch(f"{CONSUMER}.publish_history_update", new=AsyncMock()),
        patch("src.services.execution.queue_tracker.request_queue_position_refresh", new=Mock()),
        patch(
            "src.repositories.organizations.OrganizationRepository.get_with_cache",
            new=organization,
        ),
    ):
        await consumer.process_message(
            {
                "execution_id": EXECUTION_ID,
                "workflow_id": WORKFLOW_ID,
                "dispatch_metadata": metadata,
            },
            claimed,  # type: ignore[arg-type]
        )

    consumer._pool.route_execution.assert_awaited_once()
    return (
        dict(create.await_args.kwargs),
        consumer._pool.route_execution.await_args.kwargs["context"],
    )


class TestScopeResolutionInConsumer:
    """The execution row and the worker context agree on the resolved organization."""

    @pytest.mark.parametrize("caller_org", [CALLER_ORG, None])
    async def test_org_workflow_runs_in_its_own_org(self, caller_org):
        row, context = await _run_through_consumer(WORKFLOW_ORG, caller_org)

        assert row["org_id"] == WORKFLOW_ORG
        assert context["organization"]["id"] == WORKFLOW_ORG

    async def test_global_workflow_runs_in_the_callers_org(self):
        row, context = await _run_through_consumer(None, CALLER_ORG)

        assert row["org_id"] == CALLER_ORG
        assert context["organization"]["id"] == CALLER_ORG

    async def test_global_workflow_without_a_caller_org_runs_globally(self):
        row, context = await _run_through_consumer(None, None)

        assert row["org_id"] is None
        assert context["organization"] is None


class TestContextPropertyAccessors:
    """Test that context properties correctly expose scope information."""

    def test_org_id_returns_organization_id_when_set(self):
        """org_id property returns organization.id when organization is set."""
        org = Organization(id="test-org-123", name="Test Org", is_active=True)
        context = ExecutionContext(
            user_id="user-1",
            email="test@example.com",
            name="Test User",
            scope="test-org-123",
            organization=org,
            is_platform_admin=False,
            is_function_key=False,
            execution_id="exec-1"
        )

        assert context.org_id == "test-org-123"
        assert context.org_name == "Test Org"

    def test_org_id_returns_none_for_global_scope(self):
        """org_id property returns None when organization is None."""
        context = ExecutionContext(
            user_id="admin-1",
            email="admin@example.com",
            name="Admin User",
            scope="GLOBAL",
            organization=None,
            is_platform_admin=True,
            is_function_key=False,
            execution_id="exec-2"
        )

        assert context.org_id is None
        assert context.org_name is None
        assert context.is_global_scope is True

    def test_is_global_scope_true_for_global(self):
        """is_global_scope returns True when scope is GLOBAL."""
        context = ExecutionContext(
            user_id="admin-1",
            email="admin@example.com",
            name="Admin",
            scope="GLOBAL",
            organization=None,
            is_platform_admin=True,
            is_function_key=False,
            execution_id="exec-3"
        )

        assert context.is_global_scope is True

    def test_is_global_scope_false_for_org_scope(self):
        """is_global_scope returns False when scope is an org ID."""
        org = Organization(id="org-abc", name="ABC Corp", is_active=True)
        context = ExecutionContext(
            user_id="user-1",
            email="user@example.com",
            name="User",
            scope="org-abc",
            organization=org,
            is_platform_admin=False,
            is_function_key=False,
            execution_id="exec-4"
        )

        assert context.is_global_scope is False
