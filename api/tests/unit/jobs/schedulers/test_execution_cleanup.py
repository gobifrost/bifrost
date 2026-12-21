"""Regression coverage for the scheduler execution cleanup job.

The job now cleans up both workflow executions and stale AgentRun rows.
These tests pin the agent-run side so the cleanup remains generic and
does not interfere with active runs.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from src.jobs.schedulers import execution_cleanup as cleanup
from src.models.orm.agent_runs import AgentRun
from src.models.orm.agents import Conversation

pytestmark = pytest.mark.asyncio


def _stale_time(minutes: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def _fresh_time(minutes: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


async def _seed_agent_runs(db_session, agent, *, stale_minutes: int = 10) -> tuple[AgentRun, AgentRun, AgentRun]:
    agent.max_run_timeout = 60
    agent.updated_at = datetime.now(timezone.utc)

    queued = AgentRun(
        id=uuid4(),
        agent_id=agent.id,
        trigger_type="api",
        status="queued",
        iterations_used=0,
        tokens_used=0,
        created_at=_stale_time(stale_minutes),
    )
    running = AgentRun(
        id=uuid4(),
        agent_id=agent.id,
        trigger_type="api",
        status="running",
        iterations_used=1,
        tokens_used=25,
        created_at=_stale_time(stale_minutes),
        started_at=_stale_time(stale_minutes),
    )
    fresh_running = AgentRun(
        id=uuid4(),
        agent_id=agent.id,
        trigger_type="api",
        status="running",
        iterations_used=1,
        tokens_used=25,
        created_at=_fresh_time(2),
        started_at=_fresh_time(2),
    )

    db_session.add_all([agent, queued, running, fresh_running])
    await db_session.commit()
    return queued, running, fresh_running


def _patch_cleanup_dependencies(monkeypatch, async_session_factory):
    monkeypatch.setattr(cleanup, "get_session_factory", lambda: async_session_factory)
    monkeypatch.setattr(cleanup, "publish_execution_update", AsyncMock())
    monkeypatch.setattr(cleanup, "publish_history_update", AsyncMock())
    monkeypatch.setattr(cleanup, "publish_agent_run_update", AsyncMock())
    monkeypatch.setattr(cleanup, "publish_chat_run_event", AsyncMock())


async def _load_run(async_session_factory, run_id):
    async with async_session_factory() as db_session:
        result = await db_session.execute(select(AgentRun).where(AgentRun.id == run_id))
        return result.scalar_one()


def _agent_run_updates(mock_publish):
    return [(call.args[0].id, call.args[0].status) for call in mock_publish.await_args_list]


class TestExecutionCleanupAgentRuns:
    async def test_cleanup_stale_agent_runs_terminalizes_and_broadcasts(
        self,
        db_session,
        async_session_factory,
        seed_agent,
        monkeypatch,
    ) -> None:
        _patch_cleanup_dependencies(monkeypatch, async_session_factory)
        queued, running, fresh_running = await _seed_agent_runs(db_session, seed_agent)

        results = await cleanup.cleanup_stuck_executions()

        assert results["agent_run_queued_timeouts"] == 1
        assert results["agent_run_running_timeouts"] == 1
        assert results["agent_run_total_cleaned"] == 2

        queued_reloaded = await _load_run(async_session_factory, queued.id)
        running_reloaded = await _load_run(async_session_factory, running.id)
        fresh_reloaded = await _load_run(async_session_factory, fresh_running.id)

        assert queued_reloaded.status == "failed"
        assert queued_reloaded.completed_at is not None
        assert "waiting in queue" in queued_reloaded.error

        assert running_reloaded.status == "timeout"
        assert running_reloaded.completed_at is not None
        assert "timed out after 360 seconds" in running_reloaded.error

        assert fresh_reloaded.status == "running"
        assert fresh_reloaded.completed_at is None

        assert cleanup.publish_agent_run_update.await_count == 2
        assert set(_agent_run_updates(cleanup.publish_agent_run_update)) == {
            (queued.id, "failed"),
            (running.id, "timeout"),
        }

    async def test_cleanup_is_idempotent_and_skips_active_runs(
        self,
        db_session,
        async_session_factory,
        seed_agent,
        monkeypatch,
    ) -> None:
        _patch_cleanup_dependencies(monkeypatch, async_session_factory)
        queued, running, fresh_running = await _seed_agent_runs(db_session, seed_agent)

        first = await cleanup.cleanup_stuck_executions()
        queued_first = await _load_run(async_session_factory, queued.id)
        running_first = await _load_run(async_session_factory, running.id)
        fresh_first = await _load_run(async_session_factory, fresh_running.id)

        second = await cleanup.cleanup_stuck_executions()
        queued_second = await _load_run(async_session_factory, queued.id)
        running_second = await _load_run(async_session_factory, running.id)
        fresh_second = await _load_run(async_session_factory, fresh_running.id)

        assert first["agent_run_total_cleaned"] == 2
        assert second["agent_run_total_cleaned"] == 0
        assert queued_first.status == queued_second.status == "failed"
        assert running_first.status == running_second.status == "timeout"
        assert fresh_first.status == fresh_second.status == "running"
        assert fresh_second.completed_at is None

    async def test_cleanup_terminalizes_agentless_chat_and_publishes_terminal_event(
        self,
        db_session,
        async_session_factory,
        seed_user,
        monkeypatch,
    ) -> None:
        _patch_cleanup_dependencies(monkeypatch, async_session_factory)
        conversation = Conversation(
            id=uuid4(),
            user_id=seed_user.id,
            title="Stale chat",
        )
        run = AgentRun(
            id=uuid4(),
            agent_id=None,
            conversation_id=conversation.id,
            trigger_type="chat",
            status="running",
            iterations_used=0,
            tokens_used=0,
            created_at=_stale_time(40),
            started_at=_stale_time(40),
        )
        db_session.add_all([conversation, run])
        await db_session.commit()

        results = await cleanup.cleanup_stuck_executions()

        assert results["agent_run_running_timeouts"] == 1
        assert results["agent_run_total_cleaned"] == 1
        reloaded = await _load_run(async_session_factory, run.id)
        assert reloaded.status == "timeout"
        assert reloaded.completed_at is not None
        cleanup.publish_agent_run_update.assert_awaited_once()
        cleanup.publish_chat_run_event.assert_awaited_once()
        kwargs = cleanup.publish_chat_run_event.await_args.kwargs
        assert kwargs["conversation_id"] == conversation.id
        assert kwargs["run_id"] == str(run.id)
        assert kwargs["kind"] == "error"
        assert kwargs["status"] == "timeout"
        assert kwargs["payload"].run_status == "timeout"

    async def test_cleanup_cancels_runs_stuck_in_cancelling(
        self,
        db_session,
        async_session_factory,
        seed_agent,
        monkeypatch,
    ) -> None:
        _patch_cleanup_dependencies(monkeypatch, async_session_factory)
        # 60s + 5 min grace means the run timeout would not fire at 5 minutes;
        # only the cancelling rule can sweep the stale run.
        seed_agent.max_run_timeout = 60
        seed_agent.updated_at = datetime.now(timezone.utc)
        stale = AgentRun(
            id=uuid4(),
            agent_id=seed_agent.id,
            trigger_type="api",
            status="cancelling",
            iterations_used=1,
            tokens_used=25,
            created_at=_stale_time(5),
            started_at=_stale_time(5),
            cancel_requested_at=_stale_time(5),
        )
        db_session.add_all([seed_agent, stale])
        await db_session.commit()

        results = await cleanup.cleanup_stuck_executions()

        assert results["agent_run_cancelling_timeouts"] == 1
        assert results["agent_run_running_timeouts"] == 0
        assert results["agent_run_total_cleaned"] == 1

        stale_reloaded = await _load_run(async_session_factory, stale.id)
        assert stale_reloaded.status == "cancelled"
        assert stale_reloaded.completed_at is not None
        assert "stuck in cancelling" in stale_reloaded.error

        assert _agent_run_updates(cleanup.publish_agent_run_update) == [
            (stale.id, "cancelled"),
        ]
        cleanup.publish_chat_run_event.assert_not_awaited()

    async def test_cleanup_measures_cancelling_from_cancel_request(
        self,
        db_session,
        async_session_factory,
        seed_agent,
        monkeypatch,
    ) -> None:
        _patch_cleanup_dependencies(monkeypatch, async_session_factory)
        # Started an hour ago but cancelled a minute ago: the worker is still
        # inside its cancellation window, so the run must be left alone.
        recently_cancelled = AgentRun(
            id=uuid4(),
            agent_id=seed_agent.id,
            trigger_type="api",
            status="cancelling",
            iterations_used=1,
            tokens_used=25,
            created_at=_stale_time(60),
            started_at=_stale_time(60),
            cancel_requested_at=_fresh_time(1),
        )
        db_session.add_all([seed_agent, recently_cancelled])
        await db_session.commit()

        results = await cleanup.cleanup_stuck_executions()

        assert results["agent_run_cancelling_timeouts"] == 0
        assert results["agent_run_total_cleaned"] == 0
        reloaded = await _load_run(async_session_factory, recently_cancelled.id)
        assert reloaded.status == "cancelling"
        assert reloaded.completed_at is None
        assert reloaded.error is None
        cleanup.publish_agent_run_update.assert_not_awaited()

    async def test_cleanup_cancels_stuck_cancelling_chat_and_publishes_cancelled_event(
        self,
        db_session,
        async_session_factory,
        seed_user,
        monkeypatch,
    ) -> None:
        _patch_cleanup_dependencies(monkeypatch, async_session_factory)
        conversation = Conversation(
            id=uuid4(),
            user_id=seed_user.id,
            title="Stuck cancelling chat",
        )
        run = AgentRun(
            id=uuid4(),
            agent_id=None,
            conversation_id=conversation.id,
            trigger_type="chat",
            status="cancelling",
            iterations_used=0,
            tokens_used=0,
            created_at=_stale_time(5),
            started_at=_stale_time(5),
            cancel_requested_at=_stale_time(5),
        )
        db_session.add_all([conversation, run])
        await db_session.commit()

        results = await cleanup.cleanup_stuck_executions()

        assert results["agent_run_cancelling_timeouts"] == 1
        assert results["agent_run_total_cleaned"] == 1
        reloaded = await _load_run(async_session_factory, run.id)
        assert reloaded.status == "cancelled"
        cleanup.publish_agent_run_update.assert_awaited_once()
        cleanup.publish_chat_run_event.assert_awaited_once()
        kwargs = cleanup.publish_chat_run_event.await_args.kwargs
        assert kwargs["conversation_id"] == conversation.id
        assert kwargs["run_id"] == str(run.id)
        assert kwargs["kind"] == "cancelled"
        assert kwargs["status"] == "cancelled"
        assert kwargs["payload"].type == "cancelled"
        assert kwargs["payload"].run_status == "cancelled"


async def test_maintenance_protects_queued_agents_during_hold_and_after_resume(
    db_session, async_session_factory, seed_agent, monkeypatch,
):
    from sqlalchemy import delete
    from src.models.orm.config import SystemConfig
    from src.models.orm.work_dispatches import WorkDispatch
    from src.services import maintenance
    from src.services.execution.agent_run_dispatch import stage_agent_run

    _patch_cleanup_dependencies(monkeypatch, async_session_factory)
    queued, _, _ = await _seed_agent_runs(db_session, seed_agent)
    stage_agent_run(db_session, run_id=queued.id, context={"sync": False}, message={"sync": False})
    drain = await maintenance.transition(db_session)
    await db_session.commit()
    try:
        await cleanup.cleanup_stuck_executions()
        assert (await _load_run(async_session_factory, queued.id)).status == "queued"
        await maintenance.transition(db_session, resume=drain.generation)
        await db_session.commit()
        await cleanup.cleanup_stuck_executions()
        assert (await _load_run(async_session_factory, queued.id)).status == "queued"
    finally:
        await db_session.execute(delete(WorkDispatch).where(WorkDispatch.subject_id == queued.id))
        await db_session.execute(delete(SystemConfig).where(SystemConfig.id == maintenance._STATE_ID))
        await db_session.commit()
