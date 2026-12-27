"""What workflow code can see of its execution when the engine runs it."""

import pytest

from bifrost import context as sdk_context
from bifrost._context import get_execution_context
from src.models.enums import ExecutionStatus
from src.sdk.context import Caller, ExecutionContext, Organization
from src.sdk.error_handling import ValidationError
from src.services.execution.engine import ExecutionRequest, execute

EXECUTION_ID = "11111111-1111-4111-8111-111111111111"
ORG = Organization(id="22222222-2222-4222-8222-222222222222", name="Acme", is_active=True)
CALLER = Caller(
    user_id="00000000-0000-0000-0000-000000000001",
    email="caller@example.com",
    name="Caller",
)


def _request(func, organization: Organization | None = ORG, **parameters) -> ExecutionRequest:
    return ExecutionRequest(
        execution_id=EXECUTION_ID,
        caller=CALLER,
        organization=organization,
        name="context_workflow",
        func=func,
        parameters=parameters,
    )


async def test_workflow_receives_the_requests_org_caller_and_execution():
    async def reads_context(context: ExecutionContext):
        return {
            "org_id": context.org_id,
            "org_name": context.org_name,
            "scope": context.scope,
            "user_id": context.user_id,
            "email": context.email,
            "execution_id": context.execution_id,
        }

    result = await execute(_request(reads_context))

    assert result.status == ExecutionStatus.SUCCESS, result.error_message
    assert result.result == {
        "org_id": ORG.id,
        "org_name": "Acme",
        "scope": ORG.id,
        "user_id": CALLER.user_id,
        "email": "caller@example.com",
        "execution_id": EXECUTION_ID,
    }


async def test_workflow_without_an_organization_runs_in_global_scope():
    async def reads_scope(context: ExecutionContext):
        return {"org_id": context.org_id, "scope": context.scope}

    result = await execute(_request(reads_scope, organization=None))

    assert result.status == ExecutionStatus.SUCCESS, result.error_message
    assert result.result == {"org_id": None, "scope": "GLOBAL"}


async def test_workflow_without_a_context_parameter_reads_it_from_the_sdk():
    async def reads_sdk_context(name: str):
        return {"name": name, "org_id": sdk_context.org_id}

    result = await execute(_request(reads_sdk_context, name="Bob"))

    assert result.status == ExecutionStatus.SUCCESS, result.error_message
    assert result.result == {"name": "Bob", "org_id": ORG.id}
    with pytest.raises(RuntimeError):
        get_execution_context()  # cleared with the execution that set it


async def test_workflow_validation_error_fails_the_run_with_its_type():
    async def rejects_input(email: str):
        raise ValidationError("Invalid email format", field="email")

    result = await execute(_request(rejects_input, email="invalid"))

    assert result.status == ExecutionStatus.FAILED
    assert result.error_type == "ValidationError"
    assert "Invalid email format" in (result.error_message or "")
