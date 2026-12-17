from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from src.scheduler import control as control_module
from src.scheduler.control import STARTUP_STAGGER_SECONDS, ControlPlane
from src.scheduler.registry import SCHEDULED_TASKS, ScheduledTaskDefinition, ScheduledTaskOutcome


class FakeLease:
    owner_id = "control-test"

    def __init__(self, *, renew_result: bool = False, holds: bool = True) -> None:
        self.is_leader = False
        self.holds = holds
        self.renew_result = renew_result
        self.acquire_calls = 0
        self.release_calls = 0

    def holds_lease(self) -> bool:
        return self.is_leader and self.holds

    def seconds_remaining(self) -> float:
        return 5.0 if self.holds_lease() else 0.0

    async def try_acquire(self) -> bool:
        self.acquire_calls += 1
        if self.acquire_calls > 1:
            return False
        self.is_leader = True
        return True

    async def renew(self) -> bool:
        if not self.renew_result:
            self.is_leader = False
        return self.renew_result

    async def release(self) -> None:
        self.release_calls += 1
        self.is_leader = False


def _settings() -> SimpleNamespace:
    return SimpleNamespace()


def _control(lease: FakeLease, **kwargs) -> ControlPlane:
    return ControlPlane(
        leadership_lease=lease,  # type: ignore[arg-type]
        settings=_settings(),  # type: ignore[arg-type]
        **kwargs,
    )


# Expected system schedules, including deliberate catalog changes. Moving
# control between hosts must not add, drop or retime any of these tasks.
LEGACY_SCHEDULES = {
    "app_sdk_upgrades": ("interval", {"minutes": 1}, True),
    "personal_routines": ("cron", {"minute": "*/1"}, False),
    "schedule_processor": ("cron", {"minute": "*/1"}, False),
    "summary_backfill_reconciliation": ("interval", {"seconds": 60}, True),
    "deferred_execution_promoter": ("interval", {"seconds": 60}, True),
    "workspace_bundle_preview_cleanup": ("interval", {"hours": 1}, True),
    "workflow_operation_usage_flush": ("interval", {"minutes": 15}, True),
    "usage_metering_flush": ("interval", {"minutes": 15}, True),
    "usage_reporting": ("interval", {"hours": 1}, True),
    "logo_thumbnail_backfill": ("interval", {"minutes": 1}, True),
    "execution_cleanup": ("cron", {"minute": "*/5"}, True),
    "oauth_token_refresh": ("interval", {"minutes": 15}, True),
    "metrics_refresh": ("interval", {"minutes": 60}, True),
    "knowledge_storage_refresh": ("cron", {"hour": 2, "minute": 0}, True),
    "usage_storage_snapshot": ("cron", {"hour": 2, "minute": 10}, True),
    "file_index_reconciliation": ("cron", {"hour": 1, "minute": 0}, True),
    "webhook_renewal": ("interval", {"hours": 6}, True),
    "solution_update_check": ("interval", {"hours": 6}, True),
    "solution_auto_deploy": ("interval", {"minutes": 15}, True),
    "model_catalog_refresh": ("interval", {"hours": 4}, True),
    "solution_export_job_cleanup": ("interval", {"hours": 1}, False),
    "artifact_retention_cleanup": ("cron", {"hour": 3, "minute": 30}, False),
    "github_setup_cleanup": ("interval", {"hours": 1}, True),
    "audit_access_rollups": ("interval", {"minutes": 15}, True),
    "audit_archive": ("cron", {"hour": 2, "minute": 30}, False),
    "run_retention": ("cron", {"hour": 3, "minute": 0}, False),
    "stuck_event_cleanup": ("cron", {"minute": "*/5"}, True),
    "worker_metrics_sampling": ("interval", {"seconds": 60}, True),
    "worker_metrics_cleanup": ("cron", {"hour": 4, "minute": 0}, False),
    "scheduler_diagnostics_cleanup": ("interval", {"hours": 1}, False),
    # Added with reusable executors (#769 stage 3).
    "execution_worker_cleanup": ("interval", {"hours": 1}, False),
    # Added with identity provider connections: re-raises token-expiry
    # warnings, which live an hour as notifications.
    "identity_provider_token_expiry": ("interval", {"minutes": 60}, True),
    # Applies provisioning grants in one transaction per run, so a SCIM sync
    # burst changes the global authority epoch at most once a run.
    "identity_provider_access_pass": ("interval", {"minutes": 2}, True),
}


def test_catalog_preserves_every_legacy_schedule() -> None:
    actual = {
        task.task_id: (task.trigger, task.trigger_args, task.run_at_startup)
        for task in SCHEDULED_TASKS
    }
    assert actual == LEGACY_SCHEDULES


def test_every_catalog_callback_resolves() -> None:
    for task in SCHEDULED_TASKS:
        assert callable(control_module.resolve_callback(task.callback)), task.task_id


@pytest.mark.asyncio
async def test_leader_installs_the_full_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(control_module, "publish_task_states", AsyncMock())
    control = _control(FakeLease())
    await control._start_leader_services()
    try:
        scheduler = control._scheduler
        assert scheduler is not None
        assert {job.id for job in scheduler.get_jobs()} == set(LEGACY_SCHEDULES)
        startup_ids = [task.task_id for task in SCHEDULED_TASKS if task.run_at_startup]
        first_runs = sorted(scheduler.get_job(task_id).next_run_time for task_id in startup_ids)
        # The startup burst is spread out, never deferred past a few seconds.
        assert len(set(first_runs)) == len(first_runs)
        assert (first_runs[-1] - first_runs[0]).total_seconds() == pytest.approx(
            STARTUP_STAGGER_SECONDS * (len(first_runs) - 1)
        )
        assert first_runs[0] <= datetime.now(timezone.utc)
        deferred = scheduler.get_job("audit_archive")
        assert deferred is not None
        assert deferred.next_run_time.hour == 2 and deferred.next_run_time.minute == 30
        assert str(deferred.next_run_time.tzinfo) in {"UTC", "utc"}
    finally:
        await control._stop_leader_services()


@pytest.mark.asyncio
async def test_trigger_services_run_only_while_lease_is_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lease = FakeLease()
    control = _control(lease)
    control._start_leader_services = AsyncMock()  # type: ignore[method-assign]
    control._stop_leader_services = AsyncMock()  # type: ignore[method-assign]

    waits = 0

    async def wait_then_stop(stop_event: asyncio.Event, _seconds: float) -> None:
        nonlocal waits
        waits += 1
        if waits == 2:
            stop_event.set()

    monkeypatch.setattr(control_module, "wait_or_stop", wait_then_stop)

    await control._leadership_loop()

    control._start_leader_services.assert_awaited_once()
    assert control._stop_leader_services.await_count >= 1
    assert lease.acquire_calls == 2
    assert lease.release_calls >= 1


@pytest.mark.asyncio
async def test_renewal_that_outlives_the_lease_surrenders_leadership() -> None:
    lease = FakeLease(renew_result=True)
    lease.is_leader = True

    async def hung_renew() -> bool:
        await asyncio.Future()
        return True

    lease.renew = hung_renew  # type: ignore[method-assign]
    lease.seconds_remaining = lambda: 0.05  # type: ignore[method-assign]
    control = _control(lease)

    assert await control._renew_within_lease() is False


def _leading_control(lease: FakeLease, stop_after_waits: int, monkeypatch: pytest.MonkeyPatch):
    """A control plane whose leader services are mocks, a fake wait that stops the
    loop after ``stop_after_waits`` waits, and a record of surrenders made while
    still running (the loop's own ``finally`` surrender is excluded)."""
    control = _control(lease)
    control._start_leader_services = AsyncMock()  # type: ignore[method-assign]
    control._stop_leader_services = AsyncMock()  # type: ignore[method-assign]
    record = SimpleNamespace(waits=[], surrenders_while_running=0)
    surrender = control._surrender

    async def counted_surrender() -> None:
        if not control._stop_event.is_set():
            record.surrenders_while_running += 1
        await surrender()

    async def wait(stop_event: asyncio.Event, seconds: float) -> None:
        record.waits.append(seconds)
        if len(record.waits) >= stop_after_waits:
            stop_event.set()

    control._surrender = counted_surrender  # type: ignore[method-assign]
    monkeypatch.setattr(control_module, "wait_or_stop", wait)
    return control, record


@pytest.mark.asyncio
async def test_raised_renewal_retries_while_the_lease_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    lease = FakeLease(renew_result=True)
    attempts = 0

    async def renew() -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("database restarted")
        return True

    lease.renew = renew  # type: ignore[method-assign]
    control, record = _leading_control(lease, stop_after_waits=3, monkeypatch=monkeypatch)

    await control._leadership_loop()

    assert attempts == 2
    assert record.surrenders_while_running == 0
    control._start_leader_services.assert_awaited_once()
    # renew interval, a retry no longer than the lease left, renew interval
    assert record.waits == [control._renew_seconds, min(control._retry_seconds, 5.0), control._renew_seconds]


@pytest.mark.asyncio
async def test_raised_renewals_surrender_only_once_the_lease_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    lease = FakeLease()
    attempts = 0

    async def renew() -> bool:
        nonlocal attempts
        attempts += 1
        if attempts == 3:
            lease.holds = False  # the local lease ran out while renewals kept failing
        raise ConnectionError("database restarted")

    lease.renew = renew  # type: ignore[method-assign]
    # renew interval, two retries, then the post-surrender acquire retry stops the loop
    control, record = _leading_control(lease, stop_after_waits=4, monkeypatch=monkeypatch)

    await control._leadership_loop()

    assert attempts == 3
    assert record.surrenders_while_running == 1
    assert lease.acquire_calls == 2


@pytest.mark.asyncio
async def test_refused_renewal_surrenders_without_retrying(monkeypatch: pytest.MonkeyPatch) -> None:
    lease = FakeLease(renew_result=False)
    attempts = 0
    refuse = lease.renew

    async def renew() -> bool:
        nonlocal attempts
        attempts += 1
        return await refuse()

    lease.renew = renew  # type: ignore[method-assign]
    control, record = _leading_control(lease, stop_after_waits=2, monkeypatch=monkeypatch)

    await control._leadership_loop()

    assert attempts == 1
    assert record.surrenders_while_running == 1
    assert record.waits == [control._renew_seconds, control._retry_seconds]


@pytest.mark.asyncio
async def test_stopping_leader_services_cancels_running_callback() -> None:
    control = _control(FakeLease())
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def running_callback() -> None:
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    apscheduler = AsyncIOScheduler()
    apscheduler.add_job(running_callback, next_run_time=datetime.now(timezone.utc))
    apscheduler.start()
    control._scheduler = apscheduler

    await asyncio.wait_for(started.wait(), timeout=1)
    await control._stop_leader_services()
    await asyncio.wait_for(cancelled.wait(), timeout=1)


@pytest.mark.asyncio
async def test_failed_scheduler_shutdown_is_reported() -> None:
    control = _control(FakeLease())
    apscheduler = MagicMock()
    apscheduler.shutdown.side_effect = RuntimeError("scheduler still active")
    control._scheduler = apscheduler

    with pytest.raises(RuntimeError, match="scheduler still active"):
        await control._stop_leader_services()

    assert control._scheduler is None
    apscheduler.shutdown.assert_called_once_with(wait=False)


@pytest.mark.asyncio
async def test_callback_does_not_start_without_a_current_lease(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start_run = AsyncMock()
    monkeypatch.setattr(control_module, "start_scheduler_run", start_run)
    lease = FakeLease(holds=False)
    lease.is_leader = True
    callback = AsyncMock()

    await _control(lease)._run_scheduled_task("schedule_processor", callback)

    start_run.assert_not_awaited()
    callback.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_finished_run_records_only_its_own_next_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published = AsyncMock()
    monkeypatch.setattr(control_module, "publish_task_states", published)
    monkeypatch.setattr(control_module, "start_scheduler_run", AsyncMock())
    monkeypatch.setattr(control_module, "finish_scheduler_run", AsyncMock())
    control = _control(FakeLease())
    await control._start_leader_services()
    try:
        assert len(published.await_args.args[0]) == len(SCHEDULED_TASKS)
        control.lease.is_leader = True  # type: ignore[attr-defined]

        await control._run_scheduled_task("schedule_processor", AsyncMock())

        [(definition, next_run_at)] = published.await_args.args[0]
        assert definition.task_id == "schedule_processor"
        assert next_run_at == control._scheduler.get_job("schedule_processor").next_run_time  # type: ignore[union-attr]
    finally:
        await control._stop_leader_services()


@pytest.mark.asyncio
async def test_failed_callback_outcome_records_a_failed_scheduler_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finish = AsyncMock()
    monkeypatch.setattr(control_module, "start_scheduler_run", AsyncMock())
    monkeypatch.setattr(control_module, "finish_scheduler_run", finish)
    control = _control(FakeLease())
    control.lease.is_leader = True  # type: ignore[attr-defined]

    await control._run_scheduled_task(
        "schedule_processor",
        AsyncMock(return_value=ScheduledTaskOutcome("one source failed", failed=True)),
    )

    assert finish.await_args.kwargs == {
        "status": "failed",
        "summary": "one source failed",
        "error_message": "one source failed",
        "platform_job_id": None,
    }


@pytest.mark.asyncio
async def test_recurring_callbacks_are_not_throttled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slow callback must not hold back another task's run: APScheduler
    counts a waiting run as a running instance and would skip its next firing."""
    monkeypatch.setattr(control_module, "start_scheduler_run", AsyncMock())
    monkeypatch.setattr(control_module, "finish_scheduler_run", AsyncMock())
    lease = FakeLease()
    lease.is_leader = True
    control = _control(lease)
    release = asyncio.Event()
    running = 0

    async def callback() -> None:
        nonlocal running
        running += 1
        await release.wait()

    tasks = [
        asyncio.create_task(control._run_scheduled_task(f"task-{n}", callback))
        for n in range(len(SCHEDULED_TASKS))
    ]
    for _ in range(10):
        await asyncio.sleep(0)
    assert running == len(SCHEDULED_TASKS)
    release.set()
    await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_unexpected_control_exit_is_reported_but_stop_is_not() -> None:
    failures: list[str] = []
    control = _control(FakeLease(), on_failure=lambda task: failures.append(task.get_name()))

    async def exits() -> None:
        return

    control.running = True
    task = asyncio.create_task(exits(), name="control-leadership")
    task.add_done_callback(control._task_done)
    await asyncio.wait_for(task, timeout=1)
    await asyncio.sleep(0)
    assert failures == ["control-leadership"]

    failures.clear()
    control._leadership_loop = AsyncMock()  # type: ignore[method-assign]
    control._dispatch_reconcile_loop = AsyncMock()  # type: ignore[method-assign]
    control.running = False
    await control.start()
    await control.stop()
    await asyncio.sleep(0)
    assert failures == []


@pytest.mark.asyncio
async def test_kubernetes_loops_follow_the_job_permission_not_a_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.jobs.schedulers import kubernetes_jobs
    from src.services import kubernetes_control
    from src.services.worker_pool import controller

    async def idle(stop_event: asyncio.Event, *_args: object) -> None:
        await stop_event.wait()

    monkeypatch.setattr(kubernetes_jobs, "kubernetes_build_loop", idle)
    monkeypatch.setattr(controller, "worker_pool_loop", idle)

    always = {"control-leadership", "work-dispatch-reconciler"}
    loops = always | {"worker-pool-controller", "kubernetes-build-controller"}
    for permitted, expected in ((False, always), (True, loops)):
        monkeypatch.setattr(
            kubernetes_control, "may_manage_jobs", AsyncMock(return_value=permitted)
        )
        control = ControlPlane(
            leadership_lease=FakeLease(),  # type: ignore[arg-type]
            settings=_settings(),  # type: ignore[arg-type]
        )
        control._leadership_loop = AsyncMock()  # type: ignore[method-assign]
        control._dispatch_reconcile_loop = AsyncMock()  # type: ignore[method-assign]
        await control.start()
        assert {task.get_name() for task in control.tasks} == expected
        await control.stop()


@pytest.mark.asyncio
async def test_settings_are_imported_before_the_kubernetes_loops_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No controller may run a pass on defaults an install never chose."""
    from src.services import kubernetes_control, kubernetes_execution

    order: list[str] = []

    async def imported(_db: object, environ: object) -> list[str]:
        assert environ is os.environ
        order.append("import")
        return []

    async def loops(*_args: object) -> list[asyncio.Task[None]]:
        order.append("loops")
        return []

    monkeypatch.setattr(kubernetes_execution, "import_kubernetes_policy_from_env", imported)
    monkeypatch.setattr(kubernetes_control, "start_kubernetes_loops", loops)
    control = _control(FakeLease())
    control._leadership_loop = AsyncMock()  # type: ignore[method-assign]
    control._dispatch_reconcile_loop = AsyncMock()  # type: ignore[method-assign]
    await control.start()
    await control.stop()

    assert order == ["import", "loops"]


def test_catalog_definitions_are_hashable_values() -> None:
    first = ScheduledTaskDefinition("a", "A", "Hourly", trigger_args={"hours": 1})
    assert hash(first) == hash(ScheduledTaskDefinition("a", "A", "Hourly", trigger_args={"hours": 2}))
