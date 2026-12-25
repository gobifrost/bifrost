import asyncio
import dataclasses
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from bifrost import context
from bifrost.cli import _run_direct
from shared.execution_context import ExecutionContextError, validate_execution_context
from src.models.enums import ExecutionStatus
from src.sdk.context import Caller, ExecutionContext, Organization, ROIContext
from src.services.execution.engine import ExecutionRequest, execute


class TestToPublicDict:

    def test_includes_all_public_fields(self):
        ctx = ExecutionContext(
            user_id="u-123",
            email="jack@test.com",
            name="Jack",
            scope="org-456",
            organization=Organization(id="org-456", name="Acme Corp", is_active=True, is_provider=False),
            is_platform_admin=True,
            is_function_key=False,
            execution_id="exec-789",
            workflow_deadline=datetime(2026, 9, 24, 12, 30, tzinfo=timezone.utc),
            workflow_timeout_seconds=60,
            workflow_name="my_workflow",
            is_agent=False,
            execution_origin="agent",
            agent_id="agent-123",
            original_user_is_platform_admin=True,
            original_user_id="user-original",
            public_url="https://bifrost.example.com",
            parameters={"ticket_id": 42},
            startup={"preloaded": True},
            form_inputs={"ticket_id": "visitor"},
            embed={"ticket_id": "signed"},
            roi=ROIContext(time_saved=15, value=100.0),
        )
        result = ctx.to_public_dict()

        assert result["user_id"] == "u-123"
        assert result["email"] == "jack@test.com"
        assert result["name"] == "Jack"
        assert result["scope"] == "org-456"
        assert result["organization"] == {"id": "org-456", "name": "Acme Corp", "is_active": True, "is_provider": False}
        assert result["is_platform_admin"] is True
        assert result["is_function_key"] is False
        assert result["execution_id"] == "exec-789"
        assert result["workflow_deadline"] == "2026-09-24T12:30:00+00:00"
        assert result["workflow_timeout_seconds"] == 60
        assert result["workflow_name"] == "my_workflow"
        assert result["is_agent"] is False
        assert result["execution_origin"] == "agent"
        assert result["agent_id"] == "agent-123"
        assert result["original_user_is_platform_admin"] is True
        assert result["original_user_id"] == "user-original"
        assert result["public_url"] == "https://bifrost.example.com"
        assert result["parameters"] == {"ticket_id": 42}
        assert result["startup"] == {"preloaded": True}
        assert result["form_inputs"] == {"ticket_id": "visitor"}
        assert result["embed"] == {"ticket_id": "signed"}
        assert result["roi"] == {"time_saved": 15, "value": 100.0}

    def test_excludes_private_fields(self):
        ctx = ExecutionContext(
            user_id="u-1", email="a@b.com", name="A",
            scope="GLOBAL", organization=None,
            is_platform_admin=False, is_function_key=False,
            execution_id="e-1",
        )
        result = ctx.to_public_dict()
        assert "_db" not in result
        assert "_integration_cache" not in result
        assert "_integration_calls" not in result
        assert "_dynamic_secrets" not in result
        assert "_scope_override" not in result

    def test_organization_none_for_global(self):
        ctx = ExecutionContext(
            user_id="u-1", email="a@b.com", name="A",
            scope="GLOBAL", organization=None,
            is_platform_admin=False, is_function_key=False,
            execution_id="e-1",
        )
        result = ctx.to_public_dict()
        assert result["organization"] is None
        assert result["scope"] == "GLOBAL"

    def test_startup_none_when_not_set(self):
        ctx = ExecutionContext(
            user_id="u-1", email="a@b.com", name="A",
            scope="GLOBAL", organization=None,
            is_platform_admin=False, is_function_key=False,
            execution_id="e-1",
        )
        result = ctx.to_public_dict()
        assert result["startup"] is None


    @pytest.mark.parametrize("field", ["parameters", "startup", "form_inputs", "embed"])
    def test_public_snapshot_scrubs_secrets_without_mutating_live_values(self, field):
        import json
        from src.core.secret_string import SecretString

        ctx = ExecutionContext(
            user_id="u-1", email="a@b.com", name="A", scope="GLOBAL",
            organization=None, is_platform_admin=False, is_function_key=False,
            execution_id="e-1",
        )
        secret = "registered-runtime-token"
        ctx._register_dynamic_secret(secret)
        shared = {"auth": f"Bearer {secret}", "count": 42, "wrapped": SecretString("tiny")}
        runtime = {"first": shared, "alias": shared, secret: "secret key", "[REDACTED_KEY_1]": "ordinary"}
        runtime["cycle"] = runtime
        setattr(ctx, field, runtime)

        snapshot = ctx.to_public_dict()[field]

        assert snapshot["first"] == {"auth": "Bearer [REDACTED]", "count": 42, "wrapped": "[REDACTED]"}
        assert snapshot["alias"] == snapshot["first"]
        assert snapshot["cycle"] == "[Circular Reference]"
        assert snapshot["[REDACTED_KEY_1]"] == "ordinary"
        assert snapshot["[REDACTED_KEY_2]"] == "secret key"
        assert secret not in json.dumps(snapshot)
        assert "tiny" not in json.dumps(snapshot)
        snapshot["first"]["count"] = 0
        assert shared["count"] == 42
        assert shared["auth"] == f"Bearer {secret}"
        assert runtime["cycle"] is runtime

    def test_snapshot_copies_containers_even_without_registered_secrets(self):
        ctx = ExecutionContext(
            user_id="u-1", email="a@b.com", name="A", scope="GLOBAL",
            organization=None, is_platform_admin=False, is_function_key=False,
            execution_id="e-1", parameters={"values": [{"name": "visible"}], "tuple": (1, 2)},
        )
        snapshot = ctx.to_public_dict()
        snapshot["parameters"]["values"][0]["name"] = "changed"
        assert ctx.parameters["values"][0]["name"] == "visible"
        assert snapshot["parameters"]["tuple"] == [1, 2]


class TestNoConfigField:
    """Regression guard: ExecutionContext must not carry eager config state.

    Config was removed so CLI and platform paths build identical contexts.
    If _config or get_config reappear, CLI/platform parity breaks.
    """

    def test_no_config_field(self):
        """ExecutionContext must not have a _config field."""
        field_names = {f.name for f in dataclasses.fields(ExecutionContext)}
        assert "_config" not in field_names
        assert "_config_resolver" not in field_names

    def test_no_get_config_method(self):
        """ExecutionContext must not have a get_config method."""
        assert not hasattr(ExecutionContext, "get_config")


class TestCLIPlatformParity:
    """A workflow sees the same identity, scope and authorization on both paths.

    `bifrost run` builds its context from the /api/sdk/context response, the
    engine from the ExecutionRequest. Both run the same workflow here, which
    records what it reads through the SDK's context proxy.
    """

    @pytest.mark.parametrize(
        ("organization", "is_admin"),
        [
            pytest.param({"id": "org-123", "name": "Acme Corp", "is_provider": False}, True, id="org"),
            pytest.param({"id": "org-prov", "name": "Provider", "is_provider": True}, False, id="provider"),
            pytest.param(None, False, id="global"),
        ],
    )
    async def test_workflow_sees_the_same_context(self, organization, is_admin):
        org_data = {**organization, "is_active": True} if organization else None
        seen: list[dict] = []

        async def workflow():
            org = context.organization
            seen.append({
                "user_id": context.user_id,
                "email": context.email,
                "name": context.name,
                "scope": context.scope,
                "org_id": context.org_id,
                "organization": dataclasses.asdict(org) if org else None,
                "is_platform_admin": context.is_platform_admin,
                "is_function_key": context.is_function_key,
                "workflow_name": context.workflow_name,
            })

        client = SimpleNamespace(
            user={"id": "user-abc", "email": "dev@test.com", "name": "Dev", "is_superuser": is_admin},
            organization=org_data,
        )
        with patch("bifrost.cli.BifrostClient.get_instance", return_value=client):
            # A thread, because the CLI starts its own event loop. It also gets
            # a copy of the context variables, so nothing leaks into this test.
            exit_code = await asyncio.to_thread(_run_direct, "my_wf", {"my_wf": workflow}, {})
        result = await execute(
            ExecutionRequest(
                execution_id="11111111-1111-4111-8111-111111111111",
                caller=Caller(user_id="user-abc", email="dev@test.com", name="Dev"),
                organization=Organization(**org_data) if org_data else None,
                name="my_wf",
                func=workflow,
                is_platform_admin=is_admin,
            )
        )

        assert exit_code == 0
        assert result.status == ExecutionStatus.SUCCESS, result.error_message
        org_id = organization["id"] if organization else None
        expected = {
            "user_id": "user-abc",
            "email": "dev@test.com",
            "name": "Dev",
            "scope": org_id or "GLOBAL",
            "org_id": org_id,
            "organization": org_data,
            "is_platform_admin": is_admin,
            "is_function_key": False,
            "workflow_name": "my_wf",
        }
        assert seen == [expected, expected], "first the CLI's view, then the engine's"


class TestValidateExecutionContext:
    """Fail-closed identity validation for parent-owned execution context.

    A malformed identity must raise ``ExecutionContextError`` before any
    dispatch side effect, never silently widen the child's scope.
    """

    def test_valid_plain_workflow(self):
        validate_execution_context({"organization": {"id": str(uuid4())}})

    def test_valid_global_workflow(self):
        validate_execution_context({})

    def test_valid_service_identity(self):
        validate_execution_context(
            {
                "organization": {"id": str(uuid4())},
                "service": {"service_id": str(uuid4())},
            }
        )

    def test_valid_uuid_objects_accepted(self):
        validate_execution_context(
            {
                "organization": {"id": uuid4()},
                "solution_id": uuid4(),
            }
        )

    def test_malformed_nonempty_organization_uuid(self):
        with pytest.raises(ExecutionContextError):
            validate_execution_context({"organization": {"id": "not-a-uuid"}})

    def test_non_mapping_organization_fails_closed(self):
        # A string has no ``.get``; the validator must raise the domain error
        # instead of leaking ``AttributeError``.
        with pytest.raises(ExecutionContextError):
            validate_execution_context({"organization": "org-1"})

    def test_non_mapping_organization_list_fails_closed(self):
        with pytest.raises(ExecutionContextError):
            validate_execution_context({"organization": ["org-1"]})

    def test_malformed_service_identity(self):
        with pytest.raises(ExecutionContextError):
            validate_execution_context({"service": {"service_id": "not-a-uuid"}})

    def test_non_mapping_service_identity_fails_closed(self):
        with pytest.raises(ExecutionContextError):
            validate_execution_context({"service": "service-1"})

    def test_malformed_solution_id(self):
        with pytest.raises(ExecutionContextError):
            validate_execution_context({"solution_id": "not-a-uuid"})

    def test_non_string_solution_id_fails_closed(self):
        with pytest.raises(ExecutionContextError):
            validate_execution_context({"solution_id": 42})

    def test_non_boolean_global_repo_access(self):
        with pytest.raises(ExecutionContextError):
            validate_execution_context({"solution_global_repo_access": "yes"})

    def test_int_global_repo_access_fails_closed(self):
        with pytest.raises(ExecutionContextError):
            validate_execution_context({"solution_global_repo_access": 1})
