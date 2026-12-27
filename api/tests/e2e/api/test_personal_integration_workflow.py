"""Scheduled human work can use personal grants; system work cannot."""

import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from src.models.enums import EventSourceType, ExecutionStatus
from src.models.orm import Execution
from tests.e2e.conftest import write_and_register
from tests.e2e.fixtures.personal_integration import create_personal_integration


async def _wait_for_terminal_execution(db_session, execution_id: UUID) -> Execution:
    deadline = asyncio.get_running_loop().time() + 60
    while asyncio.get_running_loop().time() < deadline:
        await db_session.rollback()
        execution = (
            await db_session.execute(
                select(Execution).where(Execution.id == execution_id)
            )
        ).scalar_one()
        if execution.status in {
            ExecutionStatus.SUCCESS,
            ExecutionStatus.FAILED,
            ExecutionStatus.COMPLETED_WITH_ERRORS,
        }:
            return execution
        await asyncio.sleep(1)
    raise AssertionError(f"execution {execution_id} did not finish")


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_scheduled_human_workflow_uses_its_unscoped_personal_grant(
    e2e_client, platform_admin, org1, db_session
) -> None:
    """A scheduled run reloads its human identity before using that user's grant."""
    name = f"e2e_personal_sdk_{uuid4().hex[:8]}"
    organization_id = UUID(str(org1["id"]))
    assert platform_admin.user_id is not None
    integration_id = await create_personal_integration(
        e2e_client,
        platform_admin.headers,
        db_session,
        name=name,
        user_id=platform_admin.user_id,
    )

    try:
        function_name = f"e2e_personal_grant_{uuid4().hex[:8]}"
        path = f"{function_name}.py"
        workflow = write_and_register(
            e2e_client,
            platform_admin.headers,
            path,
            f'''from bifrost import integrations, workflow

@workflow(name="{function_name}")
async def {function_name}():
    integration = await integrations.get({name!r}, personal=True)
    return {{"personal": integration.oauth.personal}}
''',
            function_name,
            organization_id=str(organization_id),
        )
        scheduled = e2e_client.post(
            "/api/workflows/execute",
            headers=platform_admin.headers,
            json={
                "workflow_id": workflow["id"],
                "input_data": {},
                "delay_seconds": 2,
            },
        )
        assert scheduled.status_code == 200, scheduled.text
        execution_id = UUID(scheduled.json()["execution_id"])

        from src.core.database import reset_db_state
        import src.core.redis_client as redis_module
        from src.jobs.schedulers.deferred_execution_promoter import promote_due_executions

        reset_db_state()
        redis_module._redis_client = None
        await asyncio.sleep(3)
        await promote_due_executions()

        execution = await _wait_for_terminal_execution(db_session, execution_id)
        assert execution.status == ExecutionStatus.SUCCESS, execution.error_message
        assert execution.result == {"personal": True}
    finally:
        e2e_client.delete(f"/api/integrations/{integration_id}", headers=platform_admin.headers)
        e2e_client.delete(f"/api/files/editor?path={path}", headers=platform_admin.headers)


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_system_schedule_cannot_use_a_humans_personal_grant(
    e2e_client, platform_admin, org1, db_session
) -> None:
    """The live worker refuses a schedule trigger before it can read a personal token."""
    name = f"e2e_system_personal_{uuid4().hex[:8]}"
    organization_id = UUID(str(org1["id"]))
    assert platform_admin.user_id is not None
    integration_id = await create_personal_integration(
        e2e_client,
        platform_admin.headers,
        db_session,
        name=name,
        user_id=platform_admin.user_id,
    )
    function_name = f"e2e_system_personal_{uuid4().hex[:8]}"
    path = f"{function_name}.py"

    try:
        workflow = write_and_register(
            e2e_client,
            platform_admin.headers,
            path,
            f'''from bifrost import integrations, workflow

@workflow(name="{function_name}")
async def {function_name}():
    integration = await integrations.get({name!r}, personal=True)
    return {{"personal": integration.oauth.personal}}
''',
            function_name,
            organization_id=str(organization_id),
        )

        from shared.run_lineage import unattended_lineage
        from src.services.execution.async_executor import stage_system_workflow_execution
        from src.services.execution.workflow_dispatch import hand_off_workflow_run

        accepted = await stage_system_workflow_execution(
            db_session,
            workflow_id=workflow["id"],
            parameters={},
            org_id=str(organization_id),
            lineage=await unattended_lineage(db_session, UUID(workflow["id"])),
            event_source_type=EventSourceType.SCHEDULE,
        )
        execution_id = UUID(accepted.pending["execution_id"])
        await db_session.commit()
        await hand_off_workflow_run(accepted)

        execution = await _wait_for_terminal_execution(db_session, execution_id)
        assert execution.status == ExecutionStatus.FAILED
        assert "Personal connection required" in (execution.error_message or "")
    finally:
        e2e_client.delete(f"/api/integrations/{integration_id}", headers=platform_admin.headers)
        e2e_client.delete(f"/api/files/editor?path={path}", headers=platform_admin.headers)
