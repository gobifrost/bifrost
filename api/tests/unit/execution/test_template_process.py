"""
Unit tests for TemplateProcess.

Tests the template process lifecycle: startup, fork requests, shutdown.
Uses real multiprocessing (not mocks) since fork behavior can't be mocked.
"""

import logging
import os
import signal
import subprocess
import sys
import textwrap
import time
from base64 import b64encode
from contextlib import suppress
from pathlib import Path

import pytest

from src.services.execution.template_process import TemplateProcess

logger = logging.getLogger(__name__)

# These tests fork real OS processes (see module docstring — fork behavior
# can't be mocked), so they cost seconds each, not milliseconds. They are
# integration tests living in the unit tree. Mark the whole module `slow` so
# the every-PR unit lane (`./test.sh unit`, which runs `-m "not slow"`) skips
# them; they still run in `./test.sh all` and nightly. This file alone was
# ~90s of the ~140s unit-suite cost. Fork EXECUTION is also covered end-to-end
# by tests/e2e/platform/test_fork_pool.py; these cover the TemplateProcess
# primitive directly, so the coverage is retained, just at the right cadence.
pytestmark = pytest.mark.slow


def _wait_for_pid_to_die(pid: int, timeout: float = 5.0) -> None:
    """
    Wait for a process to exit without calling waitpid.

    os.waitpid can only be called by the direct parent. Forked children
    of the template process are grandchildren of the test runner, so we
    poll os.kill(pid, 0) instead.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
            time.sleep(0.05)
        except OSError:
            break  # Process is gone
    # Best-effort — don't raise if still alive (zombie will be reaped by template)


def _wait_for_pid_to_disappear(pid: int, timeout: float = 5.0) -> None:
    """Wait until a template child is gone from the process table."""
    deadline = time.monotonic() + timeout
    last_state = "unknown"
    while time.monotonic() < deadline:
        try:
            with open(f"/proc/{pid}/stat") as stat_file:
                last_state = stat_file.read().split()[2]
        except FileNotFoundError:
            return
        time.sleep(0.05)

    pytest.fail(
        f"forked child PID {pid} remained in the process table "
        f"with state {last_state}"
    )


def _fd_count() -> int:
    try:
        return len(os.listdir("/proc/self/fd"))
    except FileNotFoundError:
        pytest.skip("/proc is required for fd cleanup assertions")


class TestTemplateProcessLifecycle:
    """Tests for template process startup and shutdown."""

    def test_start_and_ready(self):
        """Template process should start and signal ready."""
        template = TemplateProcess()
        template.start()
        try:
            assert template.is_alive()
            assert template.pid is not None
            assert template.start_method == "spawn"
            assert template.process_name == "template-process"
        finally:
            template.shutdown()

    def test_shutdown_stops_process(self):
        """Shutdown should terminate the template process."""
        template = TemplateProcess()
        template.start()
        pid = template.pid
        pipe = template._pipe
        template.shutdown()

        assert not template.is_alive()
        assert pipe is not None
        assert pipe.closed
        # Process should be gone
        with pytest.raises(OSError):
            os.kill(pid, 0)

    def test_double_start_is_noop(self):
        """Starting twice should not create a second process."""
        template = TemplateProcess()
        template.start()
        try:
            pid1 = template.pid
            template.start()  # Should be a no-op
            assert template.pid == pid1
        finally:
            template.shutdown()

    def test_shutdown_without_start_is_safe(self):
        """Shutting down before starting should not raise."""
        template = TemplateProcess()
        template.shutdown()  # Should not raise

    def test_start_does_not_launch_resource_tracker(self):
        """A fresh interpreter should start/fork/shutdown without a tracker."""
        api_root = Path(__file__).resolve().parents[3]
        script = textwrap.dedent(
            """
            import os
            import signal
            import time
            from multiprocessing import resource_tracker

            from src.services.execution.template_process import TemplateProcess

            def tracker_descendants(root_pid):
                children_by_parent = {}
                cmdlines = {}
                for name in os.listdir("/proc"):
                    if not name.isdigit():
                        continue
                    pid = int(name)
                    try:
                        with open(f"/proc/{name}/stat") as stat_file:
                            stat = stat_file.read()
                        ppid = int(stat.rsplit(")", 1)[1].split()[1])
                        with open(f"/proc/{name}/cmdline", "rb") as cmdline_file:
                            cmdline = cmdline_file.read().replace(b"\\x00", b" ")
                    except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
                        continue
                    children_by_parent.setdefault(ppid, []).append(pid)
                    cmdlines[pid] = cmdline

                found = []
                stack = list(children_by_parent.get(root_pid, []))
                while stack:
                    pid = stack.pop()
                    if b"multiprocessing.resource_tracker" in cmdlines.get(pid, b""):
                        found.append(pid)
                    stack.extend(children_by_parent.get(pid, []))
                return found

            template = TemplateProcess()
            template.start()
            child_pid, work_queue, result_queue = template.fork()
            work_queue.close()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                except OSError:
                    break
                time.sleep(0.05)
            result_queue.close()
            template.shutdown()

            assert resource_tracker._resource_tracker._pid is None
            assert tracker_descendants(os.getpid()) == []
            """
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = str(api_root)
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=api_root,
            env=env,
            text=True,
            capture_output=True,
            timeout=150,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    def test_start_after_shutdown_launches_fresh_template(self):
        """A stopped wrapper should be reusable for a fresh template process."""
        template = TemplateProcess()
        template.start()
        first_pid = template.pid
        template.shutdown()

        template.start()
        try:
            assert template.is_alive()
            assert template.pid is not None
            assert template.pid != first_pid
        finally:
            template.shutdown()

    def test_start_failure_cleans_up_and_remains_reusable(self, monkeypatch):
        """A failed subprocess launch should close state and allow a later start."""
        from src.services.execution import template_process

        template = TemplateProcess()
        before_fds = _fd_count()
        monkeypatch.setattr(template_process.sys, "executable", "/bin/false")

        with pytest.raises((BrokenPipeError, ConnectionResetError, EOFError, RuntimeError)):
            template.start()

        assert template.pid is None
        assert template._pipe is None
        assert template._process is None
        assert not template.is_alive()
        assert _fd_count() == before_fds

        monkeypatch.undo()
        template.start()
        try:
            assert template.is_alive()
        finally:
            template.shutdown()

    def test_start_missing_executable_cleans_up_file_descriptors(self, monkeypatch):
        """Popen failure should close both control pipe ends."""
        from src.services.execution import template_process

        template = TemplateProcess()
        before_fds = _fd_count()
        monkeypatch.setattr(template_process.sys, "executable", "/definitely/not/bifrost-python")

        with pytest.raises(OSError):
            template.start()

        assert template.pid is None
        assert template._pipe is None
        assert template._process is None
        assert not template.is_alive()
        assert _fd_count() == before_fds


class TestTemplateProcessFork:
    """Tests for forking children from the template."""

    def test_fork_returns_child_pid_and_queues(self):
        """Fork should return a valid child PID and queue pair."""
        template = TemplateProcess()
        template.start()
        try:
            child_pid, work_queue, result_queue = template.fork()
            assert child_pid > 0
            assert work_queue is not None
            assert result_queue is not None

            # Child should be alive
            os.kill(child_pid, 0)  # Should not raise

            # Clean up child (grandchild of test runner — cannot waitpid)
            os.kill(child_pid, signal.SIGTERM)
            _wait_for_pid_to_die(child_pid)
        finally:
            template.shutdown()

    def test_fork_multiple_children(self):
        """Should be able to fork multiple children."""
        template = TemplateProcess()
        template.start()
        children = []
        try:
            for _ in range(3):
                child_pid, wq, rq = template.fork()
                children.append((child_pid, wq, rq))

            # All should be unique PIDs
            child_pids = [child_pid for child_pid, _, _ in children]
            assert len(set(child_pids)) == 3

            # All should be alive
            for pid in child_pids:
                os.kill(pid, 0)  # Should not raise
        finally:
            for pid, work_queue, result_queue in children:
                try:
                    os.kill(pid, signal.SIGTERM)
                    _wait_for_pid_to_die(pid)
                except OSError as e:
                    # Child already gone (race with shutdown) — fine
                    logger.debug(f"could not signal child {pid} during cleanup: {e}")
                work_queue.close()
                result_queue.close()
            template.shutdown()

    def test_exited_child_is_reaped_by_template(self):
        """A one-shot child must not remain as a zombie under the template."""
        template = TemplateProcess()
        template.start()
        child_pid = None
        work_queue = None
        result_queue = None
        try:
            child_pid, work_queue, result_queue = template.fork()

            # Closing the only sending end makes the idle child receive EOF and
            # exit without requiring a full workflow execution.
            work_queue.close()

            _wait_for_pid_to_disappear(child_pid)
            assert template.collect_child_exit_statuses()[child_pid] == 0
        finally:
            if work_queue is not None:
                work_queue.close()
            if result_queue is not None:
                result_queue.close()
            if child_pid is not None:
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    # Expected once the template has already reaped the child.
                    pass
            template.shutdown()

    def test_repeated_fork_exit_statuses_are_collected(self):
        """Repeated fork/exit cycles should return every one-shot child status."""
        template = TemplateProcess()
        template.start()
        children = []
        try:
            for i in range(3):
                child_pid, work_queue, result_queue = template.fork(worker_id=f"exit-{i}")
                children.append((child_pid, work_queue, result_queue))
                work_queue.close()

            for child_pid, _, _ in children:
                _wait_for_pid_to_disappear(child_pid)

            statuses = template.collect_child_exit_statuses()
            for child_pid, _, _ in children:
                assert statuses[child_pid] == 0
        finally:
            for child_pid, work_queue, result_queue in children:
                work_queue.close()
                result_queue.close()
                with suppress(ProcessLookupError):
                    os.kill(child_pid, signal.SIGKILL)
            template.shutdown()

    def test_forked_child_can_execute_and_return_result(self):
        """Forked child should be able to receive work and return results."""
        template = TemplateProcess()
        template.start()
        try:
            child_pid, work_queue, result_queue = template.fork()

            # A malformed context is sufficient to verify that the complete
            # work item crosses the private pipe and a structured failure comes
            # back. Include the one-shot token every queued production item
            # carries so this test cannot activate the legacy direct-engine
            # credential-persistence path in the shared test filesystem.
            work_queue.put((
                "test-exec-id",
                {"engine_token": "one-shot-test-token"},
            ))

            result = result_queue.get(timeout=5.0)
            assert result["execution_id"] == "test-exec-id"
            assert result["success"] is False
            _wait_for_pid_to_disappear(child_pid)
        finally:
            template.shutdown()


def test_forked_child_logs_execution_id_with_worker_prefix_and_redaction(capfd):
    template = TemplateProcess()
    template.start()
    worker_id = "child-log-test"
    execution_id = "11111111-1111-4111-8111-111111111111"
    secret = "synthetic-child-log-token"
    code = b'import os\nraise TypeError(os.environ["BIFROST_ACCESS_TOKEN"])'
    try:
        _, work_queue, result_queue = template.fork(worker_id=worker_id)
        try:
            work_queue.put((execution_id, {
                "caller": {
                    "user_id": "00000000-0000-0000-0000-000000000001",
                    "email": "engine@bifrost.internal",
                    "name": "Bifrost Engine",
                },
                "engine_token": secret,
                "name": "failing-script",
                "code": b64encode(code).decode("ascii"),
            }))
            result = result_queue.get(timeout=5.0)
            assert work_queue.deadline_stage() == "returning_result"
        finally:
            work_queue.close()
            result_queue.close()
    finally:
        template.shutdown()

    assert result["success"] is False
    assert result["error_type"] == "TypeError"
    stderr = capfd.readouterr().err
    error_line, = (line for line in stderr.splitlines() if "Execution error: failing-script" in line)
    assert error_line.startswith(f"[{worker_id}] ERROR - ")
    assert error_line.count(f"[{worker_id}]") == 1
    assert "TypeError: [REDACTED]" in stderr
    assert secret not in stderr
    assert error_line.count(f"execution_id={execution_id}") == 1
    stages = (
        "work received",
        "preparing workspace modules",
        "SDK context ready",
    )
    assert [line for line in stderr.splitlines() if "Execution startup:" in line] == [
        f"[{worker_id}] INFO - Execution startup: {stage} execution_id={execution_id}"
        for stage in stages
    ]
    assert all("Execution startup:" not in log["message"] for log in result["logs"])


def test_forked_child_logs_http_client_warnings_but_not_each_request(capfd):
    template = TemplateProcess()
    template.start()
    # Scripts get a wrapped logging module, so log through httpx's own logger as
    # the SDK's requests do.
    code = (
        b'import httpx\n'
        b'httpx._client.logger.info("HTTP Request: synthetic-request-line")\n'
        b'httpx._client.logger.warning("synthetic-httpx-warning")\n'
        b'raise TypeError("done")'
    )
    try:
        _, work_queue, result_queue = template.fork(worker_id="child-httpx-log-test")
        try:
            work_queue.put(("22222222-2222-4222-8222-222222222222", {
                "caller": {
                    "user_id": "00000000-0000-0000-0000-000000000001",
                    "email": "engine@bifrost.internal",
                    "name": "Bifrost Engine",
                },
                "engine_token": "synthetic-httpx-log-token",
                "name": "httpx-log-script",
                "code": b64encode(code).decode("ascii"),
            }))
            result = result_queue.get(timeout=5.0)
        finally:
            work_queue.close()
            result_queue.close()
    finally:
        template.shutdown()

    assert result["success"] is False
    stderr = capfd.readouterr().err
    assert "synthetic-httpx-warning" in stderr
    assert "synthetic-request-line" not in stderr


def test_forked_child_redacts_long_secret_in_correlation_field(capfd):
    template = TemplateProcess()
    template.start()
    execution_id = "11111111-1111-4111-8111-111111111111"
    secret = "qZ8v" + "synthetic-token-value" * 20
    code = (
        b'import logging, os\n'
        b'from src.services.execution import engine\n'
        b'engine.write_log = lambda **kwargs: None\n'
        b'logging.getLogger(__name__).warning("Workflow correlation", '
        b'extra={"user_id": os.environ["BIFROST_ACCESS_TOKEN"]})'
    )
    try:
        _, work_queue, result_queue = template.fork(worker_id="correlation-test")
        try:
            work_queue.put((execution_id, {
                "caller": {
                    "user_id": "00000000-0000-0000-0000-000000000001",
                    "email": "engine@bifrost.internal",
                    "name": "Bifrost Engine",
                },
                "engine_token": secret,
                "name": "correlation-script",
                "code": b64encode(code).decode("ascii"),
            }))
            result = result_queue.get(timeout=5.0)
        finally:
            work_queue.close()
            result_queue.close()
    finally:
        template.shutdown()

    assert result["success"] is True
    stderr = capfd.readouterr().err
    assert secret[:4] not in stderr
    assert "Workflow correlation user_id=[REDACTED]" in stderr


def test_forked_child_redacts_multiline_secret_in_log_with_execution_id(capfd):
    template = TemplateProcess()
    template.start()
    execution_id = "11111111-1111-4111-8111-111111111111"
    secret = "qZ8vK7mN\n4sX9tJ6p"
    code = (
        'import logging, os\n'
        'from src.services.execution import engine\n'
        'engine.write_log = lambda **kwargs: None\n'
        'logging.getLogger(__name__).warning("Workflow credential %s", '
        'os.environ["BIFROST_ACCESS_TOKEN"], '
        f'extra={{"execution_id": {execution_id!r}}})'
    ).encode()
    try:
        _, work_queue, result_queue = template.fork(worker_id="multiline-log-test")
        try:
            work_queue.put((execution_id, {
                "caller": {
                    "user_id": "00000000-0000-0000-0000-000000000001",
                    "email": "engine@bifrost.internal",
                    "name": "Bifrost Engine",
                },
                "engine_token": secret,
                "name": "multiline-log-script",
                "code": b64encode(code).decode("ascii"),
            }))
            result = result_queue.get(timeout=5.0)
        finally:
            work_queue.close()
            result_queue.close()
    finally:
        template.shutdown()

    assert result["success"] is True
    stderr = capfd.readouterr().err
    assert secret not in stderr
    for part in secret.splitlines():
        for offset in range(len(part) - 3):
            assert part[offset:offset + 4] not in stderr
    assert f"Workflow credential [REDACTED] execution_id={execution_id}" in stderr


class TestTemplateProcessCrashRecovery:
    """Tests for template crash detection."""

    def test_is_alive_returns_false_after_crash(self):
        """Should detect when template process has died."""
        template = TemplateProcess()
        template.start()
        pid = template.pid

        # Kill the template process directly
        os.kill(pid, signal.SIGKILL)
        time.sleep(0.2)

        assert not template.is_alive()
        template.shutdown()  # Cleanup should not raise


def _get_rss_kb(pid: int) -> int:
    """Read VmRSS from /proc/{pid}/status in KB."""
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except (OSError, ValueError) as e:
        # /proc not available (macOS) or process gone — caller treats -1 as unknown
        logger.debug(f"could not read VmRSS for pid {pid}: {e}")
    return -1


def _get_private_dirty_kb(pid: int) -> int:
    """Read Private_Dirty from /proc/{pid}/smaps_rollup in KB."""
    try:
        with open(f"/proc/{pid}/smaps_rollup") as f:
            for line in f:
                if line.startswith("Private_Dirty:"):
                    return int(line.split()[1])
    except (OSError, ValueError) as e:
        # /proc not available (macOS) or process gone — caller treats -1 as unknown
        logger.debug(f"could not read Private_Dirty for pid {pid}: {e}")
    return -1


def _is_pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _spawn_noop(ready_q, rq, name):
    """Minimal spawn target — must be module-level for pickling."""
    if ready_q is not None:
        ready_q.put("ready")
    time.sleep(5)


class TestForkPerformance:
    """Benchmark tests: fork latency, memory, and COW effectiveness."""

    def test_fork_latency_under_100ms(self):
        """Forking a child from the template should take < 100ms."""
        template = TemplateProcess()
        template.start()
        try:
            times = []
            for i in range(5):
                start = time.monotonic()
                child_pid, _, _ = template.fork(worker_id=f"latency-{i}")
                elapsed_ms = (time.monotonic() - start) * 1000
                times.append(elapsed_ms)
                os.kill(child_pid, signal.SIGTERM)
                _wait_for_pid_to_die(child_pid)

            avg_ms = sum(times) / len(times)
            print(f"\n  Fork latency: avg={avg_ms:.1f}ms "
                  f"min={min(times):.1f}ms max={max(times):.1f}ms")
            assert avg_ms < 100, f"Fork too slow: {avg_ms:.1f}ms avg"
        finally:
            template.shutdown()

    def test_can_fork_10_concurrent_children(self):
        """Should sustain 10 concurrent forked children from one template."""
        template = TemplateProcess()
        template.start()
        children = []
        try:
            template_rss_kb = _get_rss_kb(template.pid)
            template_rss_mb = template_rss_kb / 1024 if template_rss_kb > 0 else -1

            start = time.monotonic()
            for i in range(10):
                child_pid, work_queue, result_queue = template.fork(
                    worker_id=f"mem-{i}",
                )
                children.append((child_pid, work_queue, result_queue))
            fork_all_ms = (time.monotonic() - start) * 1000

            time.sleep(0.1)

            alive = sum(1 for pid, _, _ in children if _is_pid_alive(pid))

            print(f"\n  Template RSS: {template_rss_mb:.0f}MB")
            print(f"  Forked 10 children in {fork_all_ms:.0f}ms ({alive} alive)")
            print(f"  Spawn would need: ~{10 * template_rss_mb:.0f}MB (10 x {template_rss_mb:.0f}MB)")
            print("  Fork shares template memory via COW — actual unique memory is minimal")

            assert alive >= 8, f"Only {alive}/10 children alive"
        finally:
            for pid, work_queue, result_queue in children:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError as e:
                    # Child already gone — fine
                    logger.debug(f"could not signal child {pid} during cleanup: {e}")
                work_queue.close()
                result_queue.close()
            time.sleep(0.3)
            template.shutdown()

    def test_fork_faster_than_spawn(self):
        """Fork from template should be faster than multiprocessing.spawn."""
        import multiprocessing

        # Measure spawn — wait for child to actually be running
        spawn_times = []
        for i in range(3):
            ctx = multiprocessing.get_context("spawn")
            ready_q = ctx.Queue()

            start = time.monotonic()
            p = ctx.Process(
                target=_spawn_noop, args=(ready_q, None, f"s-{i}"),
            )
            p.start()
            # Wait for child to signal ready (proves it's actually running)
            ready_q.get(timeout=30)
            elapsed_ms = (time.monotonic() - start) * 1000
            spawn_times.append(elapsed_ms)
            p.terminate()
            p.join(timeout=2)

        # Measure fork — child is ready immediately after fork returns
        template = TemplateProcess()
        template.start()
        try:
            fork_times = []
            for i in range(3):
                start = time.monotonic()
                child_pid, _, _ = template.fork(worker_id=f"cmp-{i}")
                elapsed_ms = (time.monotonic() - start) * 1000
                fork_times.append(elapsed_ms)
                os.kill(child_pid, signal.SIGTERM)
                _wait_for_pid_to_die(child_pid)

            spawn_avg = sum(spawn_times) / len(spawn_times)
            fork_avg = sum(fork_times) / len(fork_times)
            speedup = spawn_avg / fork_avg if fork_avg > 0 else float("inf")

            print(f"\n  Spawn avg: {spawn_avg:.0f}ms (includes Python re-import)")
            print(f"  Fork avg:  {fork_avg:.1f}ms (COW, no re-import)")
            print(f"  Speedup:   {speedup:.1f}x")

            assert fork_avg < spawn_avg, (
                f"Fork ({fork_avg:.0f}ms) not faster than spawn ({spawn_avg:.0f}ms)"
            )
        finally:
            template.shutdown()
