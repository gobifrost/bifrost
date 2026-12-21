"""
Unit tests for ProcessPoolManager (on-demand / one-shot workers).

Each route_execution call forks a fresh worker; the worker exits after
returning its single result. The pool refuses a fork only under real
memory pressure; the executor admits work by memory.

NOTE: These tests use mocks to avoid spawning real processes.
"""

import asyncio
import json
import signal
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from queue import Empty
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from src.services.execution.process_pool import (
    ExecutionInfo,
    ProcessHandle,
    ProcessPoolManager,
    ProcessState,
    ServiceInfo,
    _PidWrapper,
    _run_requirements_setup_subprocess,
)
from src.services.execution.requirements_setup_result import (
    FailedPackage,
    RequirementsInstallResult,
)


def _active_execution(execution_id: str, *, sync: bool = False) -> dict:
    return {
        "execution_id": execution_id,
        "workflow_id": "workflow-1",
        "workflow_name": "long_scan",
        "org_id": "org-1",
        "user_id": "user-1",
        "user_name": "Operator",
        "user_email": "operator@example.com",
        "sync": sync,
        "event": None,
    }


class TestProcessState:
    """Tests for ProcessState enum."""

    def test_all_states_defined(self):
        """Should have all required states."""
        assert ProcessState.BUSY.value == "busy"
        assert ProcessState.KILLED.value == "killed"

    def test_states_are_distinct(self):
        """All states should have unique values."""
        values = [state.value for state in ProcessState]
        assert len(values) == len(set(values))


class TestExecutionInfo:
    """Tests for ExecutionInfo dataclass."""

    def test_basic_creation(self):
        """Should create with required fields."""
        now = datetime.now(timezone.utc)

        info = ExecutionInfo(
            execution_id="exec-123",
            started_at=now,
            timeout_seconds=300,
            active_execution=_active_execution("exec-123"),
        )

        assert info.execution_id == "exec-123"
        assert info.started_at == now
        assert info.timeout_seconds == 300

    def test_elapsed_seconds(self):
        """Should calculate elapsed time correctly."""
        past = datetime.now(timezone.utc) - timedelta(seconds=5)

        info = ExecutionInfo(
            execution_id="exec-123",
            started_at=past,
            timeout_seconds=300,
            active_execution=_active_execution("exec-123"),
        )

        elapsed = info.elapsed_seconds
        assert 4.9 < elapsed < 6.0

    def test_is_timed_out_before_timeout(self):
        """Should return False when within timeout."""
        now = datetime.now(timezone.utc)

        info = ExecutionInfo(
            execution_id="exec-123",
            started_at=now,
            timeout_seconds=300,
            active_execution=_active_execution("exec-123"),
        )

        assert info.is_timed_out is False

    def test_is_timed_out_after_timeout(self):
        """Should return True when exceeds timeout."""
        past = datetime.now(timezone.utc) - timedelta(seconds=10)

        info = ExecutionInfo(
            execution_id="exec-123",
            started_at=past,
            timeout_seconds=5,
            active_execution=_active_execution("exec-123"),
        )

        assert info.is_timed_out is True


class TestProcessHandle:
    """Tests for ProcessHandle dataclass."""

    def test_basic_creation(self):
        """Should create with required fields."""
        mock_process = MagicMock()
        mock_process.is_alive.return_value = True
        mock_work_queue = MagicMock()
        mock_result_queue = MagicMock()
        now = datetime.now(timezone.utc)

        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=mock_work_queue,
            result_queue=mock_result_queue,
            started_at=now,
        )

        assert handle.id == "process-1"
        assert handle.pid == 12345
        assert handle.state == ProcessState.BUSY
        assert handle.current_execution is None
        assert handle.executions_completed == 0

    def test_is_alive_property(self):
        """Should delegate to process.is_alive()."""
        mock_process = MagicMock()
        mock_process.is_alive.return_value = True

        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
        )

        assert handle.is_alive is True
        mock_process.is_alive.assert_called()

    def test_uptime_seconds(self):
        """Should calculate uptime correctly."""
        mock_process = MagicMock()
        past = datetime.now(timezone.utc) - timedelta(seconds=60)

        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=past,
        )

        uptime = handle.uptime_seconds
        assert 59.0 < uptime < 61.0


class TestPidWrapper:
    """Tests for grandchild PID lifecycle tracking."""

    def test_template_exit_status_makes_process_not_alive(self):
        wrapper = _PidWrapper(12345)

        wrapper.mark_exited(0)

        with patch("src.services.execution.process_pool.os.kill") as mock_kill:
            assert wrapper.is_alive() is False
        assert wrapper.exitcode == 0
        mock_kill.assert_not_called()

    def test_join_never_attempts_to_reap_from_grandparent(self):
        wrapper = _PidWrapper(12345)
        wrapper.mark_exited(-9)

        with patch("src.services.execution.process_pool.os.waitpid") as mock_waitpid:
            wrapper.join(timeout=0.1)

        mock_waitpid.assert_not_called()


class TestProcessPoolManagerInit:
    """Tests for ProcessPoolManager initialization."""

    def test_default_values(self):
        """Should initialize with default values."""
        pool = ProcessPoolManager()

        assert pool.execution_timeout_seconds == 300
        assert pool.graceful_shutdown_seconds == 5
        assert pool.heartbeat_interval_seconds == 10
        assert pool.registration_ttl_seconds == 30
        assert pool.on_result is None
        assert len(pool.processes) == 0
        assert pool._shutdown is False
        assert pool._started is False

    def test_custom_values(self):
        """Should accept custom values."""
        callback = AsyncMock()

        pool = ProcessPoolManager(
            execution_timeout_seconds=600,
            graceful_shutdown_seconds=10,
            heartbeat_interval_seconds=30,
            registration_ttl_seconds=60,
            on_result=callback,
        )

        assert pool.execution_timeout_seconds == 600
        assert pool.graceful_shutdown_seconds == 10
        assert pool.heartbeat_interval_seconds == 30
        assert pool.registration_ttl_seconds == 60
        assert pool.on_result is callback


def test_reported_process_highwater_survives_lower_parent_sample():
    pool = ProcessPoolManager()
    handle = MagicMock()
    handle.cpu_sampler.peak_cpu_cores = 0.8
    handle.cpu_sampler.peak_process_rss_bytes = 80 * 1024 * 1024
    handle.cpu_sampler.start_process_rss_bytes = 30 * 1024 * 1024
    result = {"metrics": {"peak_process_rss_bytes": 120 * 1024 * 1024}}

    pool._attach_resource_peaks(handle, result)

    assert result["metrics"]["peak_process_rss_bytes"] == 120 * 1024 * 1024
    assert result["metrics"]["peak_cpu_cores"] == 0.8


def test_parent_reading_supplies_growth_a_run_never_reported():
    """A crashed or killed child never reports its growth; the parent's own
    samples still teach the workflow its size."""
    pool = ProcessPoolManager()
    handle = MagicMock()
    handle.cpu_sampler.peak_cpu_cores = None
    handle.cpu_sampler.peak_process_rss_bytes = 230 * 2**20
    handle.cpu_sampler.start_process_rss_bytes = 30 * 2**20
    result: dict = {}

    pool._attach_resource_peaks(handle, result)

    assert result["metrics"]["peak_memory_growth_bytes"] == 200 * 2**20


def test_child_reported_growth_wins_when_larger():
    pool = ProcessPoolManager()
    handle = MagicMock()
    handle.cpu_sampler.peak_cpu_cores = None
    handle.cpu_sampler.peak_process_rss_bytes = 80 * 2**20
    handle.cpu_sampler.start_process_rss_bytes = 30 * 2**20
    result = {"metrics": {"peak_memory_growth_bytes": 300 * 2**20}}

    pool._attach_resource_peaks(handle, result)

    assert result["metrics"]["peak_memory_growth_bytes"] == 300 * 2**20


class TestProcessPoolManagerStart:
    """Tests for pool startup."""

    @pytest.mark.asyncio
    async def test_pool_starts_with_no_workers(self):
        """Start should boot the template but not pre-spawn any workers."""
        pool = ProcessPoolManager()

        spawned: list[None] = []

        def mock_spawn():
            spawned.append(None)
            return MagicMock()

        pool._fork_process = mock_spawn
        startup_order: list[str] = []

        def install():
            startup_order.append("install")
            return RequirementsInstallResult()

        async def start_template():
            startup_order.append("template")

        with patch.object(pool, "_get_redis", new_callable=AsyncMock) as mock_redis:
            mock_redis.return_value = AsyncMock()
            with patch.object(pool, "_start_template", side_effect=start_template), \
                 patch.object(pool, "_register_worker", new_callable=AsyncMock), \
                 patch.object(pool, "_monitor_loop", new_callable=AsyncMock), \
                 patch.object(pool, "_heartbeat_loop", new_callable=AsyncMock), \
                 patch.object(pool, "_cancel_listener_loop", new_callable=AsyncMock), \
                 patch.object(pool, "_command_listener_loop", new_callable=AsyncMock), \
                 patch("src.services.execution.process_pool._run_requirements_setup_subprocess", side_effect=install):
                await pool.start()

        assert startup_order == ["install", "template"]
        assert pool._requirements_installed == 0
        assert pool._requirements_total == 0
        assert spawned == [], "start() must not pre-spawn workers in on-demand mode"
        assert len(pool.processes) == 0
        assert pool._started is True
        assert pool._last_active_execution_refresh is not None

        # Cleanup
        pool._shutdown = True
        for task in [pool._monitor_task, pool._heartbeat_task,
                     pool._cancel_task, pool._command_task, *pool._result_tasks]:
            if task:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    # Expected — we just cancelled the task during cleanup
                    pass

        # start() also boots the worker-local SDK socket server; stop it so
        # the socket and its temporary directory do not leak across tests.
        if pool._sdk_http is not None:
            await pool._sdk_http.stop()
            pool._sdk_http = None

    @pytest.mark.asyncio
    async def test_recycle_installs_before_template_restart(self):
        pool = ProcessPoolManager()
        order: list[str] = []

        async def setup_requirements():
            order.append("install")
            return RequirementsInstallResult(
                attempted=["demo-wheel"],
                installed=["demo-wheel"],
                requirements_installed=1,
                requirements_total=1,
            )

        async def drain_and_restart():
            order.append("template")

        with patch(
            "src.services.execution.process_pool._run_requirements_setup_subprocess",
            side_effect=setup_requirements,
        ), patch(
            "src.services.execution.process_pool._notify_requirements_failures",
            new_callable=AsyncMock,
        ), patch.object(
            pool, "drain_and_restart_template", side_effect=drain_and_restart
        ), patch(
            "src.core.pubsub.publish_pool_scaling", new_callable=AsyncMock
        ):
            await pool._recycle_via_drain("test")

        assert order == ["install", "template"]
        assert pool._requirements_installed == 1
        assert pool._requirements_total == 1

class TestProcessPoolManagerRouting:
    """Tests for execution routing."""

    @pytest.mark.asyncio
    async def test_route_forks_fresh_worker(self):
        """Every route_execution call should fork a fresh one-shot worker."""
        pool = ProcessPoolManager()

        forked: list[ProcessHandle] = []

        def mock_spawn():
            new_process = MagicMock()
            new_process.is_alive.return_value = True
            new_process.pid = 12346 + len(forked)
            new_work_queue = MagicMock()
            new_handle = ProcessHandle(
                id=f"process-{len(forked) + 1}",
                process=new_process,
                pid=new_process.pid,
                state=ProcessState.BUSY,
                work_queue=new_work_queue,
                result_queue=MagicMock(),
                started_at=datetime.now(timezone.utc),
            )
            pool.processes[new_handle.id] = new_handle
            forked.append(new_handle)
            return new_handle

        pool._fork_process = mock_spawn

        with patch.object(pool, "_write_context_to_redis", new_callable=AsyncMock), \
             patch.object(pool, "_register_result_reader"), \
             patch("src.services.execution.process_pool.under_pressure", return_value=False):
            await pool.route_execution(
                "exec-123",
                {"timeout_seconds": 300},
                _active_execution("exec-123"),
            )

        assert len(forked) == 1
        h = forked[0]
        assert h.state == ProcessState.BUSY
        assert h.current_execution is not None
        assert h.current_execution.execution_id == "exec-123"
        queued_id, queued_context = h.work_queue.put_nowait.call_args.args[0]
        assert queued_id == "exec-123"
        assert queued_context["timeout_seconds"] == 300
        assert datetime.fromisoformat(queued_context["workflow_deadline"]) == (
            h.current_execution.started_at + timedelta(seconds=300)
        )

    @pytest.mark.asyncio
    async def test_write_context_to_redis_excludes_engine_token(self):
        """The Redis diagnostic copy must not carry the execution's credential.

        The child still receives the full context (including its token)
        over the private work pipe - only the Redis record read by queue
        display/diagnostics is scrubbed.
        """
        pool = ProcessPoolManager()
        fake_redis = AsyncMock()

        with patch.object(pool, "_get_redis", AsyncMock(return_value=fake_redis)):
            context = {
                "execution_id": "exec-secret",
                "workflow_id": "workflow-1",
                "name": "long_scan",
                "engine_token": "super-secret-jwt-value",
            }
            await pool._write_context_to_redis("exec-secret", context)

        fake_redis.setex.assert_awaited_once()
        stored_key, stored_ttl, stored_json = fake_redis.setex.call_args.args
        assert stored_key == "bifrost:exec:exec-secret:context"
        assert stored_ttl == 3600
        stored = json.loads(stored_json)
        assert "engine_token" not in stored
        assert stored["workflow_id"] == "workflow-1"
        # The original context object (handed to the child) is untouched.
        assert context["engine_token"] == "super-secret-jwt-value"

    @pytest.mark.asyncio
    async def test_write_context_to_redis_excludes_refresh_and_nested_service_tokens(self):
        """Run refresh tokens and nested service credentials are scrubbed too."""
        pool = ProcessPoolManager()
        fake_redis = AsyncMock()

        with patch.object(pool, "_get_redis", AsyncMock(return_value=fake_redis)):
            context = {
                "execution_id": "exec-secret",
                "engine_token": "access-jwt-value",
                "engine_refresh_token": "run-refresh-jwt-value",
                "service": {"attempt_id": "a-1", "token": "svc-access", "refresh_token": "svc-refresh"},
            }
            await pool._write_context_to_redis("exec-secret", context)

        stored_json = fake_redis.setex.call_args.args[2]
        for secret in ("access-jwt-value", "run-refresh-jwt-value", "svc-access", "svc-refresh"):
            assert secret not in stored_json
        assert json.loads(stored_json)["service"] == {"attempt_id": "a-1"}
        # The child's copy is untouched.
        assert context["service"]["token"] == "svc-access"

    def test_local_children_speak_the_claims_credential_protocol(self):
        from src.services.execution.process_pool import CredentialRoute

        assert ProcessPoolManager().credential_route() == CredentialRoute(2)

    @pytest.mark.asyncio
    async def test_route_execution_sends_full_context_to_child_despite_redis_scrub(self):
        """route_execution must still hand the child its engine token."""
        pool = ProcessPoolManager()

        new_process = MagicMock()
        new_process.is_alive.return_value = True
        new_process.pid = 55555
        handle = ProcessHandle(
            id="process-1",
            process=new_process,
            pid=new_process.pid,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
        )
        pool.processes[handle.id] = handle
        pool._fork_process = lambda: handle

        fake_redis = AsyncMock()

        with patch.object(pool, "_get_redis", AsyncMock(return_value=fake_redis)), \
             patch.object(pool, "_register_result_reader"), \
             patch("src.services.execution.process_pool.under_pressure", return_value=False):
            await pool.route_execution(
                "exec-secret",
                {"timeout_seconds": 300, "engine_token": "super-secret-jwt-value"},
                _active_execution("exec-secret"),
            )

        # Redis never saw the token...
        stored_json = fake_redis.setex.call_args.args[2]
        assert "engine_token" not in json.loads(stored_json)
        # ...but the child did, over its private work pipe.
        queued_id, queued_context = handle.work_queue.put_nowait.call_args.args[0]
        assert queued_id == "exec-secret"
        assert queued_context["engine_token"] == "super-secret-jwt-value"

    @pytest.mark.asyncio
    async def test_drain_active_executions_waits_until_child_result_clears_handle(self):
        """Graceful shutdown must track child work after queue dispatch returns."""
        pool = ProcessPoolManager()
        process = MagicMock()
        process.is_alive.return_value = True
        handle = ProcessHandle(
            id="process-active",
            process=process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-active",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-active"),
            ),
        )
        pool.processes[handle.id] = handle

        sleep_calls = 0

        async def finish_on_sleep(_delay: float) -> None:
            nonlocal sleep_calls
            sleep_calls += 1
            pool.processes.pop(handle.id, None)

        with patch("src.services.execution.process_pool.asyncio.sleep", finish_on_sleep):
            drained = await pool.drain_active_executions(drain_timeout=1.0)

        assert drained is True
        assert sleep_calls == 1
        assert pool.active_execution_count() == 0

    @pytest.mark.asyncio
    async def test_drain_active_executions_reports_bounded_timeout(self):
        """A stuck child should consume only the supplied shutdown grace."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)
        process = MagicMock()
        process.is_alive.return_value = True
        handle = ProcessHandle(
            id="process-stuck",
            process=process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-stuck",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-stuck"),
            ),
        )
        pool.processes[handle.id] = handle

        drained = await pool.drain_active_executions(drain_timeout=0.01)

        assert drained is False
        callback.assert_awaited_once()
        result = callback.await_args.args[0]
        assert result["execution_id"] == "exec-stuck"
        assert result["success"] is False
        assert result["error_type"] == "WorkerShutdown"
        assert handle.result_reported is True
        assert pool.active_execution_count() == 1

    @pytest.mark.asyncio
    async def test_drain_active_executions_counts_in_progress_terminal_callback(self):
        """A callback already in progress must keep shutdown ownership bounded."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)
        process = MagicMock()
        process.is_alive.return_value = True
        handle = ProcessHandle(
            id="process-reporting",
            process=process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-reporting",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-reporting"),
            ),
            result_reported=True,
        )
        pool.processes[handle.id] = handle

        drained = await pool.drain_active_executions(drain_timeout=0.01)

        assert drained is False
        callback.assert_not_awaited()
        assert pool.active_execution_count() == 1

    @pytest.mark.asyncio
    async def test_restart_cannot_begin_between_context_write_and_dispatch(self):
        """A template restart must stay exclusive through child dispatch."""
        pool = ProcessPoolManager()
        process = MagicMock()
        process.is_alive.return_value = True
        handle = ProcessHandle(
            id="process-1",
            process=process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
        )

        def fork_process():
            pool.processes[handle.id] = handle
            return handle

        context_write_started = asyncio.Event()
        finish_context_write = asyncio.Event()

        async def write_context(*_args, **_kwargs):
            context_write_started.set()
            await finish_context_write.wait()

        with patch.object(pool, "_write_context_to_redis", side_effect=write_context), \
             patch.object(pool, "_register_result_reader"), \
             patch.object(pool, "_fork_process", side_effect=fork_process) as mock_fork, \
             patch(
                 "src.services.execution.process_pool.under_pressure",
                 return_value=False,
             ):
            route_task = asyncio.create_task(
                pool.route_execution(
                    "exec-during-restart",
                    {"timeout_seconds": 300},
                    _active_execution("exec-during-restart"),
                )
            )
            await context_write_started.wait()

            await pool._restart_lock.acquire()
            finish_context_write.set()
            await asyncio.sleep(0)
            assert not route_task.done()
            mock_fork.assert_not_called()
            handle.work_queue.put_nowait.assert_not_called()

            pool._restart_lock.release()
            await asyncio.wait_for(route_task, timeout=1.0)

        mock_fork.assert_called_once_with()
        handle.work_queue.put_nowait.assert_called_once()

    @pytest.mark.asyncio
    async def test_dispatch_failure_removes_active_lease_and_context(self):
        pool = ProcessPoolManager()
        redis = AsyncMock()
        pool._redis = redis
        handle = ProcessHandle(
            id="process-1",
            process=MagicMock(),
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
        )
        handle.work_queue.put_nowait.side_effect = BrokenPipeError("closed")

        def fork_process():
            pool.processes[handle.id] = handle
            return handle

        with (
            patch.object(pool, "_fork_process", side_effect=fork_process),
            patch.object(pool, "_register_result_reader"),
            patch.object(pool, "_unregister_result_reader"),
        ):
            with pytest.raises(BrokenPipeError, match="closed"):
                await pool._dispatch_to_child(
                    "exec-failed-dispatch",
                    {"timeout_seconds": 300},
                    300,
                    _active_execution("exec-failed-dispatch"),
                )

        redis.delete.assert_awaited_once_with(
            "bifrost:exec:exec-failed-dispatch:active",
            "bifrost:exec:exec-failed-dispatch:context",
        )
        assert handle.id not in pool.processes



class TestDangerousMemory:
    """Only dangerous memory stops a run, and then the one that grew most."""

    @pytest.fixture(autouse=True)
    def _no_live_child(self, monkeypatch):  # type: ignore[no-untyped-def]
        # These handles have no real child behind them. Without this, the
        # final sample in _attach_resource_peaks reads whatever runs as the
        # sampler's PID (the test runner itself, as PID 1 in the container),
        # so the reported growth depended on the suite's own memory.
        from src.services.execution import cpu_sampler

        monkeypatch.setattr(cpu_sampler, "read_proc_status_rss", lambda pid: None)
        monkeypatch.setattr(cpu_sampler, "read_proc_stat", lambda pid: None)

    def _busy(self, pool, name: str, growth_mib: int):  # type: ignore[no-untyped-def]
        from src.services.execution.cpu_sampler import CPUSampler

        sampler = CPUSampler(pid=1, clock_ticks=100)
        sampler.start_process_rss_bytes = 60 * 2**20
        sampler.last_process_rss_bytes = (60 + growth_mib) * 2**20
        handle = ProcessHandle(
            id=name, process=MagicMock(), pid=None, state=ProcessState.BUSY,
            work_queue=MagicMock(), result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id=f"exec-{name}", started_at=datetime.now(timezone.utc),
                timeout_seconds=300, active_execution=_active_execution(f"exec-{name}"),
            ),
        )
        handle.cpu_sampler = sampler
        pool.processes[name] = handle
        return handle

    @pytest.mark.asyncio
    async def test_below_the_dangerous_line_every_run_keeps_going(self, monkeypatch):
        from src.services.execution import process_pool as module

        pool = ProcessPoolManager(on_result=AsyncMock())
        self._busy(pool, "big", 900)
        monkeypatch.setattr(module, "memory_ratio", lambda: 0.9)

        await pool._stop_largest_when_dangerous()

        assert "big" in pool.processes
        pool.on_result.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_past_the_dangerous_line_the_run_that_grew_most_is_stopped(self, monkeypatch):
        from src.services.execution import process_pool as module

        pool = ProcessPoolManager(on_result=AsyncMock())
        self._busy(pool, "small", 40)
        self._busy(pool, "big", 900)
        monkeypatch.setattr(module, "memory_ratio", lambda: 0.97)

        await pool._stop_largest_when_dangerous()

        assert set(pool.processes) == {"small"}
        [result] = pool.on_result.await_args.args
        assert result["execution_id"] == "exec-big"
        assert result["error_type"] == "MemoryLimitExceeded"
        assert result["metrics"]["peak_memory_growth_bytes"] == 900 * 2**20


    @pytest.mark.asyncio
    async def test_a_service_that_grew_most_is_stopped_too(self, monkeypatch):
        from src.services.execution import process_pool as module
        from src.services.execution.cpu_sampler import CPUSampler
        from src.services.execution.process_pool import ServiceInfo

        pool = ProcessPoolManager(on_result=AsyncMock(), on_service_result=AsyncMock())
        self._busy(pool, "run", 40)
        sampler = CPUSampler(pid=1, clock_ticks=100)
        sampler.start_process_rss_bytes = 60 * 2**20
        sampler.last_process_rss_bytes = 760 * 2**20
        service = ProcessHandle(
            id="svc", process=MagicMock(), pid=None, state=ProcessState.BUSY,
            work_queue=MagicMock(), result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
        )
        service.service = ServiceInfo(
            service_id="service-1", attempt_id="attempt-1", lease_token="lease",
            graceful_shutdown_seconds=5,
        )
        service.cpu_sampler = sampler
        pool.service_processes["svc"] = service
        monkeypatch.setattr(module, "memory_ratio", lambda: 0.97)

        await pool._stop_largest_when_dangerous()

        assert pool.service_processes == {}
        assert set(pool.processes) == {"run"}
        [envelope] = pool.on_service_result.await_args.args
        assert envelope["attempt_id"] == "attempt-1"
        assert envelope["error_type"] == "MemoryLimitExceeded"
        pool.on_result.assert_not_awaited()


class TestProcessPoolManagerTimeouts:
    """Tests for timeout handling."""

    @pytest.mark.asyncio
    async def test_timeout_kills_process(self):
        """Should kill process when execution times out."""
        pool = ProcessPoolManager()

        # Create a busy process with timed-out execution
        mock_process = MagicMock()
        mock_process.is_alive.return_value = True

        timed_out_execution = ExecutionInfo(
            execution_id="exec-timeout",
            started_at=datetime.now(timezone.utc) - timedelta(seconds=400),
            timeout_seconds=300,
            active_execution=_active_execution("exec-timeout"),
        )

        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=timed_out_execution,
        )
        pool.processes["process-1"] = handle

        # Track callbacks
        killed = False
        timeout_reported = False
        spawned = False

        async def mock_kill(h: ProcessHandle) -> None:
            nonlocal killed
            killed = True
            h.state = ProcessState.KILLED

        async def mock_report_timeout(h: ProcessHandle) -> None:
            nonlocal timeout_reported
            timeout_reported = True

        def mock_spawn() -> ProcessHandle:
            nonlocal spawned
            spawned = True
            raise AssertionError("timeout must not spawn replacements in on-demand mode")

        pool._kill_process = mock_kill
        pool._report_timeout = mock_report_timeout
        pool._fork_process = mock_spawn

        await pool._check_timeouts()

        assert killed is True
        assert timeout_reported is True
        assert "process-1" not in pool.processes
        # One-shot mode: timeout cleanup does not spawn a replacement;
        # the next route_execution will fork a fresh worker on demand.
        assert spawned is False


class TestProcessPoolManagerCrashDetection:
    """Tests for crash detection."""

    @pytest.mark.asyncio
    async def test_crash_detection_removes_handle(self):
        """Should detect a crashed process, fire the crash callback, and remove the handle.

        One-shot workers are not replaced here — the next execution's
        route_execution will fork on demand.
        """
        pool = ProcessPoolManager()

        # Create a crashed process
        mock_process = MagicMock()
        mock_process.is_alive.return_value = False  # Crashed
        mock_process.exitcode = -9  # SIGKILL

        crashed_execution = ExecutionInfo(
            execution_id="exec-crash",
            started_at=datetime.now(timezone.utc) - timedelta(seconds=10),
            timeout_seconds=300,
            active_execution=_active_execution("exec-crash"),
        )

        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=crashed_execution,
        )
        pool.processes["process-1"] = handle

        crash_reported = False
        spawn_count = 0

        async def mock_report_crash(h: ProcessHandle) -> None:
            nonlocal crash_reported
            crash_reported = True

        def mock_spawn() -> ProcessHandle:
            nonlocal spawn_count
            spawn_count += 1
            raise AssertionError("crash detection must not spawn replacements")

        pool._report_crash = mock_report_crash
        pool._fork_process = mock_spawn

        await pool._check_process_health()

        assert crash_reported is True
        assert "process-1" not in pool.processes
        assert spawn_count == 0


class TestProcessPoolManagerHeartbeat:
    """Tests for heartbeat functionality."""

    def test_build_heartbeat(self):
        """Should build heartbeat with process state."""
        pool = ProcessPoolManager()
        pool.worker_id = "test-worker-123"

        # Create processes in different states
        idle_process = MagicMock()
        idle_process.is_alive.return_value = True

        busy_process = MagicMock()
        busy_process.is_alive.return_value = True

        pool.processes["process-1"] = ProcessHandle(
            id="process-1",
            process=idle_process,
            pid=12345,
            state=ProcessState.KILLED,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            executions_completed=5,
        )

        pool.processes["process-2"] = ProcessHandle(
            id="process-2",
            process=busy_process,
            pid=12346,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-busy",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-busy"),
            ),
            executions_completed=10,
        )

        heartbeat = pool._build_heartbeat()

        assert heartbeat["type"] == "worker_heartbeat"
        assert heartbeat["worker_id"] == "test-worker-123"
        assert heartbeat["pool_size"] == 2
        # KILLED handles are pending removal and never counted as idle/busy.
        assert heartbeat["idle_count"] == 0
        assert heartbeat["busy_count"] == 1
        assert len(heartbeat["processes"]) == 2

        # Find busy process info
        busy_info = next(p for p in heartbeat["processes"] if p["process_id"] == "process-2")
        assert busy_info["state"] == "busy"
        assert "execution" in busy_info
        assert busy_info["execution"]["execution_id"] == "exec-busy"

    @pytest.mark.asyncio
    async def test_refresh_active_execution_leases_recreates_compact_records_in_one_pipeline(
        self,
    ):
        from src.core.cache.keys import TTL_ACTIVE_EXECUTION, active_execution_key

        pool = ProcessPoolManager()
        pipeline = MagicMock()
        pipeline.execute = AsyncMock()
        redis = AsyncMock()
        redis.pipeline = MagicMock(return_value=pipeline)
        pool._redis = redis

        for number in (1, 2):
            execution_id = f"exec-{number}"
            pool.processes[f"process-{number}"] = ProcessHandle(
                id=f"process-{number}",
                process=MagicMock(),
                pid=12340 + number,
                state=ProcessState.BUSY,
                work_queue=MagicMock(),
                result_queue=MagicMock(),
                started_at=datetime.now(timezone.utc),
                current_execution=ExecutionInfo(
                    execution_id=execution_id,
                    started_at=datetime.now(timezone.utc),
                    timeout_seconds=14400,
                    active_execution=_active_execution(execution_id),
                ),
            )
        pool.processes["process-killed"] = ProcessHandle(
            id="process-killed",
            process=MagicMock(),
            pid=12999,
            state=ProcessState.KILLED,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-killed",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=14400,
                active_execution=_active_execution("exec-killed"),
            ),
        )

        await pool._refresh_active_execution_leases()

        redis.pipeline.assert_called_once_with(transaction=False)
        assert pipeline.setex.call_count == 2
        pipeline.setex.assert_any_call(
            active_execution_key("exec-1"),
            TTL_ACTIVE_EXECUTION,
            json.dumps(_active_execution("exec-1")),
        )
        pipeline.setex.assert_any_call(
            active_execution_key("exec-2"),
            TTL_ACTIVE_EXECUTION,
            json.dumps(_active_execution("exec-2")),
        )
        pipeline.execute.assert_awaited_once_with()
        serialized = pipeline.setex.call_args_list[0].args[2]
        assert not ({"parameters", "startup", "form_inputs", "embed"} & json.loads(serialized).keys())

    @pytest.mark.asyncio
    async def test_active_execution_lease_refresh_has_sparse_cadence(self):
        pool = ProcessPoolManager()
        pool._refresh_active_execution_leases = AsyncMock()

        await pool._refresh_active_execution_leases_if_due(1000.0)
        await pool._refresh_active_execution_leases_if_due(1599.0)
        await pool._refresh_active_execution_leases_if_due(1600.0)

        assert pool._refresh_active_execution_leases.await_count == 2


class TestProcessPoolManagerResultHandling:
    """Tests for result handling."""

    def test_register_result_reader_watches_child_pipe(self):
        """Result delivery should use fd readiness instead of interval polling."""
        pool = ProcessPoolManager()
        result_queue = MagicMock()
        result_queue.fileno.return_value = 42
        handle = ProcessHandle(
            id="process-1",
            process=MagicMock(),
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=result_queue,
            started_at=datetime.now(timezone.utc),
        )
        loop = MagicMock()

        with patch(
            "src.services.execution.process_pool.asyncio.get_running_loop",
            return_value=loop,
        ):
            pool._register_result_reader(handle)

        assert handle.result_reader_fd == 42
        loop.add_reader.assert_called_once_with(
            42, pool._on_result_ready, "process-1", 42
        )

    @pytest.mark.asyncio
    async def test_consume_ready_result_forwards_immediately(self):
        pool = ProcessPoolManager()
        result = {"type": "result", "execution_id": "exec-123", "success": True}
        result_queue = MagicMock()
        result_queue.get_nowait.return_value = result
        handle = ProcessHandle(
            id="process-1",
            process=MagicMock(),
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=result_queue,
            started_at=datetime.now(timezone.utc),
        )
        pool.processes[handle.id] = handle

        with patch.object(pool, "_handle_result", new_callable=AsyncMock) as handler:
            await pool._consume_ready_result(handle.id)

        handler.assert_awaited_once_with(handle, result)

    @pytest.mark.asyncio
    async def test_handle_result_removes_handle(self):
        """Should remove the handle (one-shot worker) after result."""
        pool = ProcessPoolManager()

        mock_process = MagicMock()
        mock_process.is_alive.return_value = True

        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-123",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-123", sync=True),
            ),
        )
        pool.processes["process-1"] = handle

        result_data = {
            "type": "result",
            "execution_id": "exec-123",
            "success": True,
            "result": {"data": "value"},
        }

        await pool._handle_result(handle, result_data)

        assert "process-1" not in pool.processes
        assert handle.current_execution is None
        assert handle.executions_completed == 1
        assert handle.result_reported is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reported_id", ["exec-123", "different-execution"])
    async def test_handle_result_calls_callback(self, reported_id):
        """Should forward result to callback."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)

        mock_process = MagicMock()
        mock_process.is_alive.return_value = True

        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-123",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-123", sync=True),
            ),
        )
        pool.processes["process-1"] = handle

        result_data = {
            "type": "result",
            "execution_id": reported_id,
            "success": True,
            "result": {"data": "value"},
        }

        await pool._handle_result(handle, result_data)

        callback.assert_awaited_once()
        result = callback.await_args.args[0]
        assert result["execution_id"] == "exec-123"
        assert result["sync"] is True
        if reported_id == "exec-123":
            assert result == {**result_data, "sync": True}
        else:
            assert result["success"] is False
            assert result["error_type"] == "ResultIdentityMismatch"
            assert "result" not in result

    @pytest.mark.asyncio
    async def test_handle_result_relays_child_spans_and_strips_them(self):
        """Spans a traced child returns are exported here, never forwarded."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)
        handle = ProcessHandle(
            id="process-1",
            process=MagicMock(),
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-123",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-123", sync=True),
            ),
        )
        pool.processes[handle.id] = handle
        spans = [{"name": "workflow.run"}]

        with patch("src.core.telemetry.relay_child_spans") as relay:
            await pool._handle_result(
                handle, {"execution_id": "exec-123", "success": True, "_otel_spans": spans}
            )

        relay.assert_called_once_with(spans)
        forwarded = callback.call_args.args[0]
        assert "_otel_spans" not in forwarded and forwarded["success"] is True

    @pytest.mark.asyncio
    async def test_late_child_result_does_not_duplicate_shutdown_terminal_callback(self):
        """A child success racing shutdown failure must not fire a second callback."""
        callback_started = asyncio.Event()
        release_callback = asyncio.Event()
        results: list[dict] = []

        async def callback(result: dict) -> None:
            results.append(result)
            callback_started.set()
            await release_callback.wait()

        pool = ProcessPoolManager(on_result=callback)

        mock_process = MagicMock()
        mock_process.is_alive.return_value = True
        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-123",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-123", sync=True),
            ),
        )
        pool.processes[handle.id] = handle

        shutdown_task = asyncio.create_task(pool._report_shutdown(handle))
        await callback_started.wait()
        assert handle.result_reported is True

        await pool._handle_result(
            handle,
            {
                "type": "result",
                "execution_id": "exec-123",
                "success": True,
                "result": {"data": "late"},
            },
        )

        release_callback.set()
        await shutdown_task

        assert len(results) == 1
        assert results[0]["error_type"] == "WorkerShutdown"
        assert handle.id not in pool.processes
        assert handle.current_execution is None
        assert handle.executions_completed == 1


class TestResultTransportMetadata:
    """Every terminal path carries parent-owned sync routing metadata."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("report_method", "error_type"),
        [
            ("_report_timeout", "TimeoutError"),
            ("_report_cancellation", "CancelledError"),
            ("_report_crash", "ProcessCrashError"),
            ("_report_orphan", "OrphanedExecution"),
        ],
    )
    async def test_synthetic_results_carry_sync_flag(
        self, report_method: str, error_type: str
    ):
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)
        handle = ProcessHandle(
            id="process-1",
            process=MagicMock(),
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-123",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-123", sync=True),
            ),
        )

        await getattr(pool, report_method)(handle)

        terminal_result = callback.await_args.args[0]
        assert terminal_result["sync"] is True
        assert terminal_result["error_type"] == error_type


class TestProcessPoolManagerStatus:
    """Tests for status reporting."""

    def test_get_status(self):
        """Should return current pool status."""
        pool = ProcessPoolManager()
        pool._started = True
        pool.worker_id = "test-worker"

        mock_process = MagicMock()
        mock_process.is_alive.return_value = True

        pool.processes["process-1"] = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            executions_completed=5,
        )

        status = pool.get_status()

        assert status["started"] is True
        assert status["shutdown"] is False
        assert status["worker_id"] == "test-worker"
        assert status["pool_size"] == 1
        assert len(status["processes"]) == 1
        assert status["processes"][0]["process_id"] == "process-1"
        assert status["processes"][0]["state"] == "busy"


class TestProcessPoolManagerIntegration:
    """Integration tests for full workflows."""

    @pytest.mark.asyncio
    async def test_full_execution_cycle(self):
        """Test routing and completing an execution (one-shot fork → result)."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)

        # Mock the fork — route_execution will create a fresh BUSY handle.
        mock_work_queue = MagicMock()

        def mock_spawn() -> ProcessHandle:
            mock_process = MagicMock()
            mock_process.is_alive.return_value = True
            new_handle = ProcessHandle(
                id="process-1",
                process=mock_process,
                pid=12345,
                state=ProcessState.BUSY,
                work_queue=mock_work_queue,
                result_queue=MagicMock(),
                started_at=datetime.now(timezone.utc),
            )
            pool.processes[new_handle.id] = new_handle
            return new_handle

        pool._fork_process = mock_spawn

        with patch.object(pool, "_write_context_to_redis", new_callable=AsyncMock), \
             patch.object(pool, "_register_result_reader"), \
             patch("src.services.execution.process_pool.under_pressure", return_value=False):
            await pool.route_execution(
                "exec-123",
                {"timeout_seconds": 300},
                _active_execution("exec-123"),
            )

        handle = pool.processes["process-1"]
        assert handle.state == ProcessState.BUSY
        queued_id, queued_context = mock_work_queue.put_nowait.call_args.args[0]
        assert queued_id == "exec-123"
        assert queued_context["timeout_seconds"] == 300
        assert datetime.fromisoformat(queued_context["workflow_deadline"]) == (
            handle.current_execution.started_at + timedelta(seconds=300)
        )

        result_data = {
            "type": "result",
            "execution_id": "exec-123",
            "success": True,
            "result": {"output": "done"},
        }

        await pool._handle_result(handle, result_data)

        # One-shot worker: handle is removed after completion.
        assert "process-1" not in pool.processes
        callback.assert_called_once_with({**result_data, "sync": False})


class TestAdmissionControl:
    """Tests for cgroup-based admission control."""

    @pytest.mark.asyncio
    async def test_route_execution_checks_memory_pressure(self):
        """Should reject execution when memory pressure is too high."""
        pool = ProcessPoolManager()
        pool._started = True

        with patch(
            "src.services.execution.process_pool.under_pressure",
            return_value=True,
        ):
            with patch.object(pool, '_write_context_to_redis', new_callable=AsyncMock):
                with pytest.raises(MemoryError, match="memory pressure"):
                    await pool.route_execution(
                        "exec-123",
                        {"timeout_seconds": 300},
                        _active_execution("exec-123"),
                    )

    @pytest.mark.asyncio
    async def test_route_execution_allows_when_memory_ok(self):
        """Should allow execution when memory is within threshold."""
        pool = ProcessPoolManager()
        pool._started = True
        lease_write = AsyncMock()

        mock_handle = ProcessHandle(
            id="process-1",
            process=MagicMock(is_alive=MagicMock(return_value=True)),
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
        )

        def mock_spawn():
            pool.processes[mock_handle.id] = mock_handle
            return mock_handle

        with patch(
            "src.services.execution.process_pool.under_pressure",
            return_value=False,
        ):
            with patch.object(pool, '_write_context_to_redis', new_callable=AsyncMock):
                with patch.object(pool, '_fork_process', side_effect=mock_spawn), \
                     patch.object(pool, "_register_result_reader"), \
                     patch.object(
                         pool,
                         "_write_active_execution_lease",
                         lease_write,
                     ):
                    await pool.route_execution(
                        "exec-123",
                        {"timeout_seconds": 300},
                        _active_execution("exec-123"),
                    )
                    assert mock_handle.state == ProcessState.BUSY
                    assert mock_handle.current_execution is not None
                    assert mock_handle.current_execution.execution_id == "exec-123"
                    lease_write.assert_awaited_once_with(
                        mock_handle.current_execution
                    )


class TestOrphanedKilledHandleSweep:
    """Tests for _check_process_health sweeping orphaned KILLED handles."""

    @pytest.mark.asyncio
    async def test_check_process_health_sweeps_orphaned_killed_handles(self):
        """A handle whose state is KILLED but result_reported=False should
        have a synthetic orphan callback fired so the DB doesn't sit orphaned."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)

        mock_process = MagicMock()
        mock_process.is_alive.return_value = False
        mock_process.exitcode = -9

        exec_info = ExecutionInfo(
            execution_id="exec-orphan-123",
            started_at=datetime.now(timezone.utc) - timedelta(seconds=10),
            timeout_seconds=300,
            active_execution=_active_execution("exec-orphan-123"),
        )

        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.KILLED,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=exec_info,
            result_reported=False,
            killed_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        pool.processes["process-1"] = handle

        await pool._check_process_health()

        # Orphan callback must have fired exactly once
        callback.assert_awaited_once()
        call_args = callback.call_args[0][0]
        assert call_args["success"] is False
        assert call_args["error_type"] == "OrphanedExecution"
        assert call_args["execution_id"] == "exec-orphan-123"

        # Handle must be removed from pool
        assert "process-1" not in pool.processes

    @pytest.mark.asyncio
    async def test_check_process_health_orphan_idempotent_when_already_reported(self):
        """If result_reported is already True, the orphan callback must NOT fire
        even when state is KILLED."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)

        mock_process = MagicMock()
        mock_process.is_alive.return_value = False
        mock_process.exitcode = -9

        exec_info = ExecutionInfo(
            execution_id="exec-already-reported",
            started_at=datetime.now(timezone.utc) - timedelta(seconds=10),
            timeout_seconds=300,
            active_execution=_active_execution("exec-already-reported"),
        )

        handle = ProcessHandle(
            id="process-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.KILLED,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=exec_info,
            result_reported=True,
            killed_at=datetime.now(timezone.utc) - timedelta(hours=1),
        )
        pool.processes["process-1"] = handle

        await pool._check_process_health()

        # Callback must not fire again
        callback.assert_not_awaited()

        # Handle still removed from pool (cleanup still happens)
        assert "process-1" not in pool.processes


    @pytest.mark.asyncio
    async def test_check_process_health_does_not_race_with_kill_grace_sleep(self):
        """
        During _kill_process's grace-sleep window, _check_process_health must NOT
        fire an orphan callback. The cancel/timeout path is about to report
        legitimately; orphan-sweeping now would duplicate it.
        """
        callback = AsyncMock()
        pool = ProcessPoolManager(
            graceful_shutdown_seconds=5,
            on_result=callback,
        )
        mock_process = MagicMock()
        mock_process.is_alive.return_value = False
        handle = ProcessHandle(
            id="proc-1",
            process=mock_process,
            pid=12345,
            state=ProcessState.KILLED,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-mid-cancel",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-mid-cancel"),
            ),
            result_reported=False,
            killed_at=datetime.now(timezone.utc),  # JUST killed — inside grace window
        )
        pool.processes["proc-1"] = handle

        await pool._check_process_health()

        # The in-flight cancel will report; we must not duplicate
        callback.assert_not_awaited()
        # Handle still in pool — not orphan-removed yet
        assert "proc-1" in pool.processes


class TestCrashedProcessReport:
    """Tests that a SIGKILLed worker with an in-flight execution gets reported immediately.

    Conceptual note: a SIGKILL on a BUSY worker triggers Case A in
    _check_process_health (state != KILLED, is_alive == False), which calls
    _report_crash. This is the *crash* path, not the orphan path. The orphan
    path (Case B) covers KILLED-state handles where the cancel/timeout handler
    crashed before it could fire the result callback — that is covered by
    TestOrphanedKilledHandleSweep. This class proves the crash path fires the
    on_result callback immediately (no waiting) and sets result_reported=True so
    the reaper-of-last-resort never double-fires it.
    """

    @pytest.mark.asyncio
    async def test_sigkilled_worker_crashes_get_reported_within_seconds(self):
        """A BUSY worker whose process died unexpectedly (e.g. SIGSEGV) should
        have on_result called with success=False and error_type='ProcessCrashError'
        synchronously within _check_process_health — no reaper wait needed."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)

        mock_process = MagicMock()
        mock_process.is_alive.return_value = False  # process is dead
        mock_process.exitcode = -11  # SIGSEGV

        exec_info = ExecutionInfo(
            execution_id="exec-sigkill-789",
            started_at=datetime.now(timezone.utc) - timedelta(seconds=3),
            timeout_seconds=300,
            active_execution=_active_execution("exec-sigkill-789"),
        )

        handle = ProcessHandle(
            id="process-sigkill",
            process=mock_process,
            pid=99999,
            state=ProcessState.BUSY,  # still BUSY — crash was unexpected
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=exec_info,
            result_reported=False,
        )
        pool.processes["process-sigkill"] = handle

        await pool._check_process_health()

        # Callback must fire exactly once with the crash payload
        callback.assert_awaited_once()
        call_args = callback.call_args[0][0]
        assert call_args["success"] is False
        assert call_args["error_type"] == "ProcessCrashError"
        assert call_args["execution_id"] == "exec-sigkill-789"

        # Handle must be removed from the pool
        assert "process-sigkill" not in pool.processes

        # result_reported must be True — reaper-of-last-resort must not re-fire
        assert handle.result_reported is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("peer_kind", "sampled_growth_mib", "learned_growth_mib"),
        [
            (None, None, 530),
            ("workflow", 80, 80),
            ("service", 80, 80),
            ("workflow", None, None),
        ],
        ids=["exclusive", "shared-with-workflow", "shared-with-service", "shared-unsampled"],
    )
    async def test_a_child_the_kernel_killed_is_reported_as_out_of_memory(
        self, peer_kind, sampled_growth_mib, learned_growth_mib
    ):
        """An OOM victim supplies the full budget only with exclusive pool ownership."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)
        pool.memory_kill_growth_bytes = 530 * 2**20

        mock_process = MagicMock()
        mock_process.is_alive.return_value = False
        mock_process.exitcode = -9  # SIGKILL, not sent by the pool

        handle = ProcessHandle(
            id="process-oom",
            process=mock_process,
            pid=99998,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-oom",
                started_at=datetime.now(timezone.utc) - timedelta(seconds=1),
                timeout_seconds=300,
                active_execution=_active_execution("exec-oom"),
            ),
            result_reported=False,
        )
        handle.result_queue.get_nowait.side_effect = Empty
        pool.processes["process-oom"] = handle
        if sampled_growth_mib is not None:
            handle.cpu_sampler = MagicMock(
                start_process_rss_bytes=20 * 2**20,
                peak_process_rss_bytes=(20 + sampled_growth_mib) * 2**20,
                peak_cpu_cores=None,
            )
        if peer_kind is not None:
            peer = replace(handle, id="peer", pid=99997, process=MagicMock())
            if peer_kind == "workflow":
                peer.current_execution = ExecutionInfo(
                    execution_id="exec-peer",
                    started_at=handle.started_at,
                    timeout_seconds=300,
                    active_execution=_active_execution("exec-peer"),
                )
                pool.processes[peer.id] = peer
            else:
                peer.current_execution = None
                peer.service = ServiceInfo("service-1", "attempt-1", "lease")
                pool.service_processes[peer.id] = peer

        await pool._check_process_health()

        callback.assert_awaited_once()
        result = callback.call_args[0][0]
        assert result["success"] is False
        assert result["error_type"] == "MemoryLimitExceeded"
        metrics = result.get("metrics", {})
        if learned_growth_mib is None:
            assert "peak_memory_growth_bytes" not in metrics
        else:
            assert metrics["peak_memory_growth_bytes"] == learned_growth_mib * 2**20
        if sampled_growth_mib is not None:
            assert metrics["peak_process_rss_bytes"] == (20 + sampled_growth_mib) * 2**20

    @pytest.mark.asyncio
    async def test_sigkilled_worker_already_reported_does_not_double_fire(self):
        """If a crashed BUSY worker already had result_reported=True (rare race
        where the result came back on the queue before the health check ran),
        the crash callback must NOT fire again."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)

        mock_process = MagicMock()
        mock_process.is_alive.return_value = False
        mock_process.exitcode = -9

        exec_info = ExecutionInfo(
            execution_id="exec-already-done",
            started_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            timeout_seconds=300,
            active_execution=_active_execution("exec-already-done"),
        )

        handle = ProcessHandle(
            id="process-sigkill-2",
            process=mock_process,
            pid=99998,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=exec_info,
            result_reported=True,  # already reported
        )
        pool.processes["process-sigkill-2"] = handle

        await pool._check_process_health()

        # Callback must not fire — already reported
        callback.assert_not_awaited()

        # Handle still removed from pool (cleanup still happens)
        assert "process-sigkill-2" not in pool.processes

    @pytest.mark.asyncio
    async def test_clean_exit_waits_for_pending_result_instead_of_reporting_crash(self):
        """A reaped clean exit gets time for its result pipe to become readable."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)

        mock_process = MagicMock()
        mock_process.is_alive.return_value = False
        mock_process.exitcode = 0

        result = {
            "type": "result",
            "execution_id": "exec-clean",
            "success": True,
            "result": {"status": "ok"},
        }
        result_queue = MagicMock()
        result_queue.get_nowait.side_effect = Empty
        handle = ProcessHandle(
            id="process-clean",
            process=mock_process,
            pid=99997,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=result_queue,
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-clean",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-clean"),
            ),
        )
        pool.processes[handle.id] = handle

        await pool._check_process_health()

        callback.assert_not_awaited()
        assert handle.id in pool.processes
        assert handle.clean_exit_observed_at is not None

        result_queue.get_nowait.side_effect = None
        result_queue.get_nowait.return_value = result
        await pool._check_process_health()

        callback.assert_awaited_once_with({**result, "sync": False})
        assert handle.id not in pool.processes

    @pytest.mark.asyncio
    async def test_clean_exit_without_result_reports_crash_after_grace(self):
        """A clean exit that never produced a result eventually fails loudly."""
        callback = AsyncMock()
        pool = ProcessPoolManager(on_result=callback)

        mock_process = MagicMock()
        mock_process.is_alive.return_value = False
        mock_process.exitcode = 0
        result_queue = MagicMock()
        result_queue.get_nowait.side_effect = Empty
        handle = ProcessHandle(
            id="process-clean-no-result",
            process=mock_process,
            pid=99996,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=result_queue,
            started_at=datetime.now(timezone.utc),
            current_execution=ExecutionInfo(
                execution_id="exec-clean-no-result",
                started_at=datetime.now(timezone.utc),
                timeout_seconds=300,
                active_execution=_active_execution("exec-clean-no-result"),
            ),
            clean_exit_observed_at=(
                datetime.now(timezone.utc) - timedelta(seconds=3)
            ),
        )
        pool.processes[handle.id] = handle

        await pool._check_process_health()

        callback.assert_awaited_once()
        assert callback.await_args.args[0]["error_type"] == "ProcessCrashError"
        assert handle.id not in pool.processes

    def test_collects_authoritative_exit_status_from_template(self):
        pool = ProcessPoolManager()
        template = MagicMock()
        template.collect_child_exit_statuses.return_value = {99995: -9}
        pool._template = template
        wrapper = _PidWrapper(99995)
        handle = ProcessHandle(
            id="process-reaped",
            process=wrapper,
            pid=99995,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
        )
        pool.processes[handle.id] = handle

        pool._collect_child_exit_statuses()

        assert wrapper.exitcode == -9


# ---------------------------------------------------------------------------
# Requirements setup helper subprocess
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_requirements_setup_subprocess_parses_json_result():
    process = AsyncMock()
    process.returncode = 0
    process.communicate.return_value = (
        json.dumps(
            {
                "attempted": ["demo-wheel"],
                "installed": ["demo-wheel"],
                "failed": [],
                "requirements_installed": 1,
                "requirements_total": 1,
            }
        ).encode(),
        b"",
    )

    with patch(
        "src.services.execution.process_pool.asyncio.create_subprocess_exec",
        new_callable=AsyncMock,
        return_value=process,
    ) as create:
        result = await _run_requirements_setup_subprocess()

    assert result.attempted == ["demo-wheel"]
    assert result.requirements_installed == 1
    args = create.await_args.args
    assert args[:3] == (
        sys.executable,
        "-m",
        "src.services.execution.requirements_setup_helper",
    )
    assert create.await_args.kwargs["start_new_session"] is True


@pytest.mark.asyncio
async def test_requirements_setup_subprocess_failure_does_not_echo_output():
    process = AsyncMock()
    process.returncode = 2
    process.communicate.return_value = (b"", b"https://token@example.invalid/simple")

    with patch(
        "src.services.execution.process_pool.asyncio.create_subprocess_exec",
        new_callable=AsyncMock,
        return_value=process,
    ):
        with pytest.raises(RuntimeError) as exc:
            await _run_requirements_setup_subprocess()

    message = str(exc.value)
    assert "exit=2" in message
    assert "stderr_bytes=" in message
    assert "token@example" not in message


@pytest.mark.asyncio
async def test_requirements_setup_subprocess_cancellation_kills_process_group():
    release = asyncio.Event()

    class FakeProcess:
        pid = 4242
        returncode = None

        async def communicate(self):
            await release.wait()
            return b"", b""

        async def wait(self):
            self.returncode = -15
            return self.returncode

    process = FakeProcess()
    with patch(
        "src.services.execution.process_pool.asyncio.create_subprocess_exec",
        new_callable=AsyncMock,
        return_value=process,
    ), patch("src.services.execution.process_pool.os.killpg") as killpg:
        task = asyncio.create_task(_run_requirements_setup_subprocess())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert killpg.call_args_list == [
        call(4242, signal.SIGTERM),
        call(4242, signal.SIGKILL),
    ]


# ---------------------------------------------------------------------------
# _notify_requirements_failures
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_failed_install_notifies_admins():
    """A result with failed packages creates a deduped admin notification."""
    from src.services.execution.process_pool import _notify_requirements_failures

    result = RequirementsInstallResult(
        attempted=["anthropic", "xhtml2pdf"],
        installed=["anthropic"],
        failed=[FailedPackage(package="xhtml2pdf", error="Unknown compiler(s): cc")],
    )

    svc = AsyncMock()
    svc.find_admin_notification_by_title.return_value = None  # no existing dup
    with patch(
        "src.services.execution.process_pool.get_notification_service",
        return_value=svc,
    ):
        await _notify_requirements_failures(result)

    svc.create_notification.assert_awaited_once()
    kwargs = svc.create_notification.await_args.kwargs
    assert kwargs["for_admins"] is True
    assert kwargs["user_id"] == "system"
    assert "xhtml2pdf" in kwargs["request"].description


@pytest.mark.asyncio
async def test_failed_install_dedups_existing_notification():
    from src.services.execution.process_pool import _notify_requirements_failures

    result = RequirementsInstallResult(
        attempted=["xhtml2pdf"],
        installed=[],
        failed=[FailedPackage(package="xhtml2pdf", error="boom")],
    )
    svc = AsyncMock()
    svc.find_admin_notification_by_title.return_value = object()  # dup exists
    with patch(
        "src.services.execution.process_pool.get_notification_service",
        return_value=svc,
    ):
        await _notify_requirements_failures(result)

    svc.create_notification.assert_not_awaited()


@pytest.mark.asyncio
async def test_successful_install_does_not_notify():
    from src.services.execution.process_pool import _notify_requirements_failures

    result = RequirementsInstallResult(
        attempted=["anthropic"], installed=["anthropic"], failed=[]
    )
    with patch(
        "src.services.execution.process_pool.get_notification_service",
    ) as get_svc:
        await _notify_requirements_failures(result)

    get_svc.assert_not_called()


class TestBurstRaceRegression:
    """Regression tests for issue #316 follow-up:

    Under concurrent burst load, _check_process_health, _check_timeouts, and
    _handle_cancel_request all hold a handle reference across an await
    (_report_crash / _kill_process / _report_cancellation) and then issue an
    unconditional `del self.processes[id]`. If a peer coroutine
    (_handle_result, another health-check pass, a cancellation) removes the
    same id during that await, the `del` raises KeyError and aborts the
    cleanup.
    """

    @pytest.mark.asyncio
    async def test_check_process_health_concurrent_delete_does_not_raise(self):
        """A concurrent _handle_result for the same id must not break
        _check_process_health's cleanup loop with KeyError / RuntimeError.

        Reporter symptom on prod (`KeyError: 'process-N'`) matches the post-
        iteration `del self.processes[process_id]` path at line 1164 when a
        peer coroutine (result loop, cancel handler) deleted the same id
        during the `_report_crash` await mid-iteration.
        """
        crash_started = asyncio.Event()
        crash_release = asyncio.Event()

        async def slow_report_crash(_h):
            crash_started.set()
            await crash_release.wait()

        pool = ProcessPoolManager()
        # Patch _report_crash so we get a deterministic suspension point
        # without needing on_result (whose await is what trips the race in
        # prod, but is equivalent to suspending inside _report_crash here).
        pool._report_crash = slow_report_crash  # type: ignore[method-assign]

        mock_process = MagicMock()
        mock_process.is_alive.return_value = False
        mock_process.exitcode = -9

        exec_info = ExecutionInfo(
            execution_id="exec-race",
            started_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            timeout_seconds=300,
            active_execution=_active_execution("exec-race"),
        )
        handle = ProcessHandle(
            id="process-race",
            process=mock_process,
            pid=12345,
            state=ProcessState.BUSY,
            work_queue=MagicMock(),
            result_queue=MagicMock(),
            started_at=datetime.now(timezone.utc),
            current_execution=exec_info,
            result_reported=False,
        )
        pool.processes["process-race"] = handle

        health_task = asyncio.create_task(pool._check_process_health())
        await crash_started.wait()

        # Simulate _handle_result deleting the id during the await.
        del pool.processes["process-race"]

        crash_release.set()

        # Must complete without raising. Pre-fix this raises either
        # `KeyError` (at the post-iteration `del`) or `RuntimeError:
        # dictionary changed size during iteration` (at the iterator
        # advance after the await).
        await asyncio.wait_for(health_task, timeout=2.0)

# ---------------------------------------------------------------------------
# Worker-local engine SDK socket injection (Gate A)
# ---------------------------------------------------------------------------


def _fork_reply(pid: int) -> tuple:
    return (
        pid,
        MagicMock(),
        MagicMock(),
    )


def test_fork_process_injects_worker_socket_path():
    pool = ProcessPoolManager()
    template = MagicMock()
    template.is_alive.return_value = True
    template.fork.return_value = _fork_reply(4242)
    pool._template = template
    server = MagicMock()
    server.socket_path = "/tmp/bifrost-engine.sock"
    pool._sdk_http = server

    handle = pool._fork_process()

    assert handle.pid == 4242
    assert template.fork.call_args.kwargs["sdk_socket_path"] == (
        "/tmp/bifrost-engine.sock"
    )


def test_fork_process_requires_authenticated_socket():
    pool = ProcessPoolManager()
    template = MagicMock()
    template.is_alive.return_value = True
    template.fork.return_value = _fork_reply(4243)
    pool._template = template
    assert pool._sdk_http is None

    with pytest.raises(RuntimeError, match="authenticated SDK socket is unavailable"):
        pool._fork_process()
    template.fork.assert_not_called()
