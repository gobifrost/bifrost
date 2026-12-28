"""A result the database refuses still ends its run.

A remote worker sends a result again until it is accepted, so refusing one
forever would stop the worker. These run against the real database: it, and
its driver, decide what is refused.
"""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError

from src.core.cache import get_redis
from src.core.cache.keys import execution_logs_stream_key
from src.jobs.consumers import workflow_execution
from src.jobs.consumers.workflow_execution import WorkflowExecutionConsumer
from src.models.enums import ExecutionStatus
from src.models.orm import Execution, ExecutionLog


@pytest_asyncio.fixture
async def run(async_session_factory, monkeypatch):
    """A running execution, its consumer and a way to read it back."""
    monkeypatch.setattr("src.core.database.get_session_factory", lambda: async_session_factory)
    monkeypatch.setattr("src.services.events.builtins.emit_workflow_failure_events", AsyncMock())
    monkeypatch.setattr("src.services.events.builtins.emit_workflow_completed_event", AsyncMock())
    monkeypatch.setattr(WorkflowExecutionConsumer, "_record_completion_metrics", AsyncMock())
    execution_id = uuid4()
    async with async_session_factory() as session:
        session.add(Execution(
            id=execution_id, workflow_name="unstorable", executed_by_name="test",
            status=ExecutionStatus.RUNNING,
        ))
        await session.commit()

    async def finish(**result) -> Execution:
        consumer = WorkflowExecutionConsumer(pool=MagicMock())
        await consumer._handle_result({"execution_id": str(execution_id), "sync": False, "duration_ms": 1, **result})
        async with async_session_factory() as session:
            return await session.get_one(Execution, execution_id)

    yield execution_id, finish

    async with get_redis() as redis:
        await redis.delete(execution_logs_stream_key(str(execution_id)))
    async with async_session_factory() as session:
        await session.execute(delete(ExecutionLog).where(ExecutionLog.execution_id == execution_id))
        await session.execute(delete(Execution).where(Execution.id == execution_id))
        await session.commit()


@pytest.mark.parametrize(
    "refused",
    [
        {"success": True, "result": "private", "roi": {"value": 250_000_000}},
        {"success": True, "result": "private", "roi": {"time_saved": 3_000_000_000}},
        {"success": False, "error": "private", "error_type": "E" * 80},
        {"success": False, "error": "private", "details": {"body": "private\x00"}},
    ],
    ids=["roi-value", "roi-time-saved", "error-type", "error-details"],
)
async def test_a_refused_value_ends_the_run_as_failed(run, refused) -> None:
    _, finish = run

    row = await finish(**refused)

    assert row.status == ExecutionStatus.FAILED
    assert row.error_type == "SerializationError"
    assert row.completed_at is not None
    assert "could not store" in row.error_message
    assert "private" not in row.error_message


async def test_an_error_keeps_its_text_when_one_character_is_refused(run) -> None:
    _, finish = run

    row = await finish(success=False, error="bad reply: a\x00b", error_type="ValueError")

    assert (row.status, row.error_type) == (ExecutionStatus.FAILED, "ValueError")
    assert row.error_message == "bad reply: a\N{REPLACEMENT CHARACTER}b"


async def test_a_log_line_the_database_refuses_does_not_change_the_outcome(run, async_session_factory) -> None:
    execution_id, finish = run
    key = execution_logs_stream_key(str(execution_id))
    entry = {"timestamp": "2026-12-24T13:00:00+00:00", "level": "INFO", "metadata": "{}"}
    async with get_redis() as redis:
        await redis.xadd(key, {**entry, "message": "read a\x00b"})
        await redis.xadd(key, {**entry, "message": "unusable metadata", "metadata": '{"raw": "\\u0000"}'})
        await redis.xadd(key, {**entry, "message": "done"})

    row = await finish(success=True, result={"ok": True})

    assert (row.status, row.result) == (ExecutionStatus.SUCCESS, {"ok": True})
    async with async_session_factory() as session:
        stored = await session.scalars(
            select(ExecutionLog.message)
            .where(ExecutionLog.execution_id == execution_id)
            .order_by(ExecutionLog.sequence)
        )
        assert list(stored) == ["read a\N{REPLACEMENT CHARACTER}b", "done"]


async def test_an_unreachable_database_still_raises_so_the_result_is_sent_again(run, monkeypatch) -> None:
    _, finish = run
    unreachable = DBAPIError("UPDATE executions", {}, ConnectionRefusedError(111, "Connect call failed"))
    write = AsyncMock(side_effect=unreachable)
    monkeypatch.setattr(workflow_execution, "update_execution", write)

    with pytest.raises(DBAPIError):
        await finish(success=True, result={"ok": True})

    write.assert_awaited_once()
