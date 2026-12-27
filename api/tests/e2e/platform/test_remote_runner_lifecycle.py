"""Live remote-launcher recovery contracts.

The test runner cannot restart the API container, so owner-transfer fencing is
covered by focused database tests.  These tests instead run a physical
``Launcher`` in the test process against the live API, sever only its WebSocket,
and prove that its child process survives the reconnect without a second run.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select, update

from shared.policies.probe import make_seed_admin_bypass
from shared.version import get_version
from src.config import get_settings
from src.core.redis_client import get_redis_client
from src.models.enums import ExecutionStatus
from src.models.orm.execution_workers import ExecutionWorker, ExecutionWorkerClaim
from src.models.orm.executions import Execution
from src.models.orm.package_changes import PackageChange
from src.models.orm.tables import Document, Table
from src.worker.remote import module_code
from src.worker.remote.identity import LauncherIdentity
from src.worker.remote.launcher import Launcher
from src.worker.remote.protocol import ControlEnvelope, FragmentAssembler


pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]

_LARGE_RESULT_BYTES = 33 * 1024 * 1024


async def _wait_for(
    predicate: Callable[[], Awaitable[Any | None]], *, timeout: float, description: str
) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = await predicate()
        if last is not None:
            return last
        await asyncio.sleep(0.1)
    raise AssertionError(f"Timed out waiting for {description}: {last!r}")


class _TestLauncher:
    """One physical launcher whose WebSocket can be deliberately severed."""

    def __init__(self, *, api_url: str, identity: LauncherIdentity) -> None:
        self._control_url = api_url.replace("http://", "ws://", 1).rstrip("/")
        self._control_url += "/api/worker-control"
        self._identity = identity
        self._launcher: Launcher | None = None
        self._socket: Any = None
        self._receiver: asyncio.Task[None] | None = None
        self.ready = asyncio.Event()

    @property
    def generation(self) -> int:
        assert self._launcher is not None
        return self._launcher.session_generation

    async def connect(self, *, before_inventory: Callable[[], Awaitable[None]] | None = None) -> None:
        from websockets.asyncio.client import connect

        socket = await connect(self._control_url, max_size=2**20, open_timeout=10)
        try:
            if self._launcher is None:
                self._launcher = Launcher(
                    socket,
                    identity=self._identity,
                    secret=get_settings().secret_key,
                    on_ready=self.ready.set,
                )
                await self._launcher.hello({})
                await self._launcher.start()
                if before_inventory is not None:
                    await before_inventory()
            else:
                await self._launcher.reconnect(socket, self._launcher.requirements)
            await self._launcher.send({
                "event": "inventory", "inventory": self._launcher.inventory(),
                "requirements": self._launcher.requirements,
            })
            for event in self._launcher.pending_terminal.values():
                await self._launcher.send(event)
        except BaseException:
            await socket.close()
            raise
        self._socket = socket
        self._receiver = asyncio.create_task(self._receive(socket))

    async def disconnect_and_reconnect(
        self, *, before_reconnect: Callable[[], Awaitable[None]] | None = None
    ) -> None:
        """Drop transport only; the launcher and its physical children stay alive."""
        socket, receiver = self._socket, self._receiver
        assert socket is not None
        await socket.close()
        if receiver is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(receiver, timeout=5)
        if before_reconnect is not None:
            await before_reconnect()
        await self.connect()

    async def stop(self) -> None:
        if self._receiver is not None:
            self._receiver.cancel()
            await asyncio.gather(self._receiver, return_exceptions=True)
        if self._socket is not None:
            await self._socket.close()
        if self._launcher is not None:
            await self._launcher.stop()

    async def request_drain(self) -> None:
        """Tell the API owner to drain; fixture teardown owns local shutdown."""
        assert self._launcher is not None
        await self._launcher.send({"event": "draining"})

    async def _receive(self, socket: Any) -> None:
        assert self._launcher is not None
        assembler = FragmentAssembler()
        async for raw in socket:
            frame = ControlEnvelope.from_json(raw)
            if frame.session_generation != self._launcher.session_generation:
                raise RuntimeError("test launcher received a stale API control session")
            if frame.sequence <= self._launcher._last_command_sequence:
                raise RuntimeError("test launcher received a stale API control command")
            self._launcher._last_command_sequence = frame.sequence
            command = assembler.feed(frame)
            if command is None:
                continue
            if command.kind == "ack":
                event_id = command.payload.get("event_id")
                if isinstance(event_id, str):
                    self._launcher.pending_terminal.pop(event_id, None)
                    self._launcher.pending_terminal_inventory.pop(event_id, None)
                continue
            if command.kind != "command":
                raise RuntimeError("test launcher received an unexpected control message")
            self._launcher.task(
                self._launcher.command(
                    command.payload, generation=self._launcher.session_generation
                )
            )


@pytest.fixture
async def remote_launcher(async_session_factory, e2e_api_url):
    """Give this test one exclusive, live remote workflow executor."""
    identity = LauncherIdentity(
        launcher_id=uuid4(),
        incarnation_id=uuid4(),
        job_uid=None,
        pod_uid=None,
        hostname=f"e2e-remote-{uuid4().hex[:8]}",
        form="static",
    )
    removed_capabilities: dict[UUID, list[str]] = {}
    launcher = _TestLauncher(api_url=e2e_api_url, identity=identity)

    async def retired() -> bool | None:
        async with async_session_factory() as db:
            worker = await db.get(ExecutionWorker, identity.incarnation_id)
            if worker is None or worker.state == "retired":
                return True
        return None

    try:
        await launcher.connect()

        async def ready() -> bool | None:
            async with async_session_factory() as db:
                worker = await db.get(ExecutionWorker, identity.incarnation_id)
                if (
                    worker is not None
                    and worker.state == "ready"
                    and worker.remote_owner_id is not None
                    and worker.memory_budget_bytes is not None
                ):
                    return True
            return None

        await _wait_for(ready, timeout=30, description="test remote launcher readiness")

        async def stack_executors_ready() -> bool | None:
            async with async_session_factory() as db:
                count = await db.scalar(
                    select(func.count(ExecutionWorker.id)).where(
                        ExecutionWorker.id != identity.incarnation_id,
                        ExecutionWorker.form == "static",
                        ExecutionWorker.state == "ready",
                        ExecutionWorker.remote_owner_id.is_not(None),
                        ExecutionWorker.supported_handlers.op("?")("workflow.execute"),
                    )
                )
            # The E2E profile starts both scheduler and worker launchers.
            # Waiting for both rows closes the delayed-container-registration
            # window before this test removes their workflow capability.
            return True if count is not None and count >= 2 else None

        await _wait_for(
            stack_executors_ready,
            timeout=30,
            description="scheduler and worker remote executor registration",
        )

        # Narrow persisted workflow capability only after every normal
        # launcher is registered, giving this fixture an exclusive dispatcher
        # without racing a late stack launcher.
        async with async_session_factory() as db:
            workers = (
                await db.scalars(
                    select(ExecutionWorker).where(
                        ExecutionWorker.id != identity.incarnation_id,
                        ExecutionWorker.supported_handlers.op("?")("workflow.execute"),
                    )
                )
            ).all()
            for worker in workers:
                removed_capabilities[worker.id] = list(worker.supported_handlers)
                worker.supported_handlers = [
                    handler
                    for handler in worker.supported_handlers
                    if handler != "workflow.execute"
                ]
            await db.commit()
        yield launcher, identity.incarnation_id
    finally:
        try:
            try:
                # Use the supported transport event so the API-owned executor
                # begins its physical drain before the launcher socket closes.
                if launcher.ready.is_set() and not await retired():
                    await launcher.request_drain()
                    await _wait_for(retired, timeout=20, description="test remote launcher retirement")
            finally:
                await launcher.stop()
        finally:
            # Always give the stack's executors their workflow capability
            # back: a failed retirement must fail this test, not leave every
            # later workflow test without an executor.
            async with async_session_factory() as db:
                for worker_id, handlers in removed_capabilities.items():
                    worker = await db.get(ExecutionWorker, worker_id)
                    if worker is not None:
                        worker.supported_handlers = handlers
                await db.execute(
                    delete(ExecutionWorker).where(ExecutionWorker.id == identity.incarnation_id)
                )
                await db.commit()


@pytest.mark.parametrize("form", ["static", "job", "external"])
async def test_remote_launcher_replays_a_package_change_before_ready(
    async_session_factory, e2e_api_url, form: str,
) -> None:
    identity = LauncherIdentity(
        launcher_id=uuid4(),
        incarnation_id=uuid4(),
        job_uid=str(uuid4()) if form == "job" else None,
        pod_uid=str(uuid4()) if form == "job" else None,
        resource_uid=str(uuid4()) if form == "external" else None,
        hostname=f"e2e-package-{uuid4().hex[:8]}",
        form=form,
    )
    launcher = _TestLauncher(api_url=e2e_api_url, identity=identity)
    run_id = str(uuid4())
    change = PackageChange(action="uninstall", package=f"bifrost-fixture-{uuid4().hex}", run_id=run_id)

    async def record_after_requirements() -> None:
        # This synthetic package is absent. Its uninstall exercises the real
        # launcher command and recycle without a package download.
        async with async_session_factory() as db:
            db.add(change)
            await db.flush()
            await db.commit()

    async def retired() -> bool | None:
        async with async_session_factory() as db:
            worker = await db.get(ExecutionWorker, identity.incarnation_id)
            return True if worker is None or worker.state == "retired" else None

    try:
        if form != "static":
            async with async_session_factory() as db:
                db.add(ExecutionWorker(
                    id=identity.incarnation_id,
                    form=form,
                    state="starting",
                    kubernetes_job_uid=identity.job_uid,
                    capacity_resource_uid=identity.resource_uid,
                    version=get_version(),
                ))
                await db.commit()
        await launcher.connect(before_inventory=record_after_requirements)
        # The control message signals that the executor has opened claims,
        # including for managed forms whose database row was already admitted.
        await asyncio.wait_for(launcher.ready.wait(), timeout=35)
        redis = await get_redis_client()._get_redis()
        progress = await cast(Awaitable[str | None], redis.hget(
            f"bifrost:pkg-install:{run_id}", str(identity.incarnation_id),
        ))
        assert progress is not None
        assert json.loads(progress)["phase"] == "recycled"
    finally:
        try:
            if launcher._socket is not None:
                await launcher.request_drain()

                await _wait_for(retired, timeout=20, description="package test launcher retirement")
        finally:
            await launcher.stop()
            async with async_session_factory() as db:
                await db.execute(delete(PackageChange).where(PackageChange.run_id == run_id))
                await db.execute(delete(ExecutionWorker).where(ExecutionWorker.id == identity.incarnation_id))
                await db.commit()


async def _register_workflow(
    e2e_client, headers, *, source: str, function_name: str
) -> dict[str, Any]:
    from tests.e2e.conftest import write_and_register

    return write_and_register(
        e2e_client,
        headers,
        f"workflows/{function_name}.py",
        source,
        function_name,
    )


async def _start(e2e_client, headers, workflow_id: str, **inputs: Any) -> str:
    response = e2e_client.post(
        "/api/workflows/execute",
        headers=headers,
        json={"workflow_id": workflow_id, "input_data": inputs},
    )
    assert response.status_code == 200, response.text
    execution_id = response.json().get("execution_id")
    assert isinstance(execution_id, str)
    return execution_id


async def _document_count(async_session_factory, table_id: UUID) -> int:
    async with async_session_factory() as db:
        return await db.scalar(
            select(func.count(Document.id)).where(Document.table_id == table_id)
        ) or 0


async def _execution(async_session_factory, execution_id: str) -> Execution | None:
    async with async_session_factory() as db:
        return await db.get(Execution, UUID(execution_id))


@pytest.fixture(params=["compiler", "no compiler"])
def compiler_runs(request, monkeypatch) -> bool:
    if request.param == "no compiler":
        monkeypatch.setattr(module_code, "_COMPILER", (sys.executable, "-c", "raise SystemExit(1)"))
    return request.param == "compiler"


async def test_fresh_runs_share_compiled_code_and_work_without_the_compiler(
    async_session_factory, e2e_client, platform_admin, compiler_runs, remote_launcher,
):
    launcher, _ = remote_launcher
    name = f"e2e_compiled_{uuid4().hex}"
    paths = [f"modules/{name}.py", f"workflows/{name}.py"]
    module = f'VALUE = "{name}"\n' + "# padding\n" * 400
    source = f'''import sys
from bifrost import workflow

@workflow(name="{name}")
async def {name}():
    runs = sys.modules["shared.module_code"]
    compile_here, compiled = runs._compile, []
    runs._compile = lambda source, path: compiled.append(path) or compile_here(source, path)
    from modules import {name} as module
    return {{"value": module.VALUE, "compiled": len(compiled)}}
'''
    try:
        written = e2e_client.put(
            "/api/files/editor/content", headers=platform_admin.headers,
            json={"path": paths[0], "content": module, "encoding": "utf-8"},
        )
        assert written.status_code in (200, 201), written.text
        workflow = await _register_workflow(
            e2e_client, platform_admin.headers, source=source, function_name=name
        )

        async def run() -> Any:
            execution_id = await _start(e2e_client, platform_admin.headers, workflow["id"])

            async def finished() -> Execution | None:
                execution = await _execution(async_session_factory, execution_id)
                return execution if execution is not None and execution.completed_at else None

            execution = await _wait_for(finished, timeout=30, description="workflow result")
            assert execution.status == ExecutionStatus.SUCCESS, execution.error_message
            return execution.result

        assert await run() == {"value": name, "compiled": 1}

        async def compiled_for_later() -> bool | None:
            return True if launcher._launcher.module_code._compiling is None else None

        await _wait_for(compiled_for_later, timeout=10, description="the launcher's compiler")
        assert await run() == {"value": name, "compiled": 0 if compiler_runs else 1}
    finally:
        for path in paths:
            e2e_client.delete(f"/api/files/editor?path={path}", headers=platform_admin.headers)


async def test_remote_reconnect_keeps_one_side_effect_and_delivers_a_large_result(
    async_session_factory,
    e2e_client,
    platform_admin,
    remote_launcher,
):
    launcher, worker_id = remote_launcher
    suffix = uuid4().hex
    table_id = uuid4()
    table_name = f"e2e_remote_lifecycle_{suffix}"
    function_name = f"e2e_remote_large_{suffix}"
    source = f'''from bifrost import tables, workflow
import time
import uuid

@workflow(name="{function_name}")
async def {function_name}():
    await tables.insert(
        "{table_name}", {{"marker": "{suffix}"}}, id=str(uuid.uuid4()), scope="global"
    )
    time.sleep(3)
    return {{"marker": "{suffix}", "payload": "x" * {_LARGE_RESULT_BYTES}}}
'''
    try:
        async with async_session_factory() as db:
            db.add(
                Table(
                    id=table_id,
                    name=table_name,
                    organization_id=None,
                    created_by="e2e",
                    # Directly seeded tables are default-deny unless they
                    # carry the same platform-admin policy the table API
                    # supplies for a new table. The workflow runs as this
                    # fixture's platform-admin caller.
                    access=make_seed_admin_bypass(),
                )
            )
            await db.commit()
        workflow = await _register_workflow(
            e2e_client, platform_admin.headers, source=source, function_name=function_name
        )
        execution_id = await _start(e2e_client, platform_admin.headers, workflow["id"])

        async def started_once() -> bool | None:
            if await _document_count(async_session_factory, table_id) != 1:
                return None
            async with async_session_factory() as db:
                claimed = await db.scalar(
                    select(ExecutionWorkerClaim.id).where(
                        ExecutionWorkerClaim.worker_id == worker_id,
                        ExecutionWorkerClaim.family == "workflow_execution",
                        ExecutionWorkerClaim.subject_id == UUID(execution_id),
                    )
                )
            return True if claimed is not None else None

        await _wait_for(started_once, timeout=30, description="one remote workflow side effect")
        first_generation = launcher.generation
        # Telemetry can expire while a recently renewed owner lease remains
        # valid. Keep that precise exposing condition deterministic: losing
        # the API owner must not retire the physical launcher's pending result.
        async with async_session_factory() as db:
            await db.execute(
                update(ExecutionWorker)
                .where(ExecutionWorker.id == worker_id)
                .values(remote_owner_lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1))
            )
            await db.commit()

        async def wait_for_owner_release() -> None:
            async def released() -> bool | None:
                async with async_session_factory() as db:
                    worker = await db.get(ExecutionWorker, worker_id)
                    assert worker is not None
                    assert worker.state not in ("retired", "lost")
                    expiry = worker.remote_owner_lease_expires_at
                    if expiry is not None and expiry <= datetime.now(timezone.utc):
                        return True
                return None

            await _wait_for(released, timeout=40, description="expired telemetry releases its API owner")
            execution = await _execution(async_session_factory, execution_id)
            assert execution is not None and execution.status == ExecutionStatus.RUNNING

        await launcher.disconnect_and_reconnect(before_reconnect=wait_for_owner_release)
        assert launcher.generation > first_generation

        async def complete() -> Execution | None:
            execution = await _execution(async_session_factory, execution_id)
            if execution is not None and execution.status == ExecutionStatus.SUCCESS:
                return execution
            return None

        execution = await _wait_for(complete, timeout=90, description="large remote result")
        assert execution.result == {"marker": suffix, "payload": "x" * _LARGE_RESULT_BYTES}
        assert await _document_count(async_session_factory, table_id) == 1
    finally:
        async with async_session_factory() as db:
            await db.execute(delete(Table).where(Table.id == table_id))
            await db.commit()
        e2e_client.delete(
            f"/api/files/editor?path=workflows/{function_name}.py",
            headers=platform_admin.headers,
        )


async def test_remote_reconnect_preserves_cancellation_of_the_original_child(
    async_session_factory,
    e2e_client,
    platform_admin,
    remote_launcher,
):
    launcher, _worker_id = remote_launcher
    suffix = uuid4().hex
    table_id = uuid4()
    table_name = f"e2e_remote_cancel_{suffix}"
    function_name = f"e2e_remote_cancel_{suffix}"
    source = f'''from bifrost import tables, workflow
import time
import uuid

@workflow(name="{function_name}")
async def {function_name}():
    await tables.insert(
        "{table_name}", {{"marker": "{suffix}"}}, id=str(uuid.uuid4()), scope="global"
    )
    time.sleep(30)
    return {{"unexpected": True}}
'''
    try:
        async with async_session_factory() as db:
            db.add(
                Table(
                    id=table_id,
                    name=table_name,
                    organization_id=None,
                    created_by="e2e",
                    access=make_seed_admin_bypass(),
                )
            )
            await db.commit()
        workflow = await _register_workflow(
            e2e_client, platform_admin.headers, source=source, function_name=function_name
        )
        execution_id = await _start(e2e_client, platform_admin.headers, workflow["id"])
        await _wait_for(
            lambda: _one_document(async_session_factory, table_id),
            timeout=30,
            description="cancellable remote workflow start",
        )
        await launcher.disconnect_and_reconnect()
        cancelled = e2e_client.post(
            f"/api/executions/{execution_id}/cancel", headers=platform_admin.headers
        )
        assert cancelled.status_code == 200, cancelled.text

        async def terminal() -> Execution | None:
            execution = await _execution(async_session_factory, execution_id)
            if execution is not None and execution.status == ExecutionStatus.CANCELLED:
                return execution
            return None

        await _wait_for(terminal, timeout=60, description="remote workflow cancellation")
        assert await _document_count(async_session_factory, table_id) == 1
    finally:
        async with async_session_factory() as db:
            await db.execute(delete(Table).where(Table.id == table_id))
            await db.commit()
        e2e_client.delete(
            f"/api/files/editor?path=workflows/{function_name}.py",
            headers=platform_admin.headers,
        )


async def _one_document(async_session_factory, table_id: UUID) -> bool | None:
    return True if await _document_count(async_session_factory, table_id) == 1 else None


async def test_mixed_key_locals_complete_and_worker_accepts_next_execution(
    async_session_factory, e2e_client, platform_admin, remote_launcher,
):
    launcher, _worker_id = remote_launcher
    function_name = f"e2e_mixed_keys_{uuid4().hex}"
    source = f'''from bifrost import workflow

@workflow(name="{function_name}")
async def {function_name}():
    ids = {{None: 1, "abc": 2}}
    return {{"ok": True}}
'''
    try:
        workflow = await _register_workflow(
            e2e_client, platform_admin.headers, source=source, function_name=function_name,
        )
        generation = launcher.generation
        # Two executions prove the worker remains usable after the offending
        # locals travel through real child IPC, the control socket and storage.
        for _ in range(2):
            execution_id = await _start(e2e_client, platform_admin.headers, workflow["id"])

            async def complete() -> Execution | None:
                execution = await _execution(async_session_factory, execution_id)
                if execution is not None and execution.status == ExecutionStatus.SUCCESS:
                    return execution
                return None

            execution = await _wait_for(complete, timeout=30, description="mixed-key workflow result")
            assert execution.result == {"ok": True}
            assert execution.variables["ids"] == {"null": 1, "abc": 2}
            assert launcher.generation == generation
    finally:
        e2e_client.delete(
            f"/api/files/editor?path=workflows/{function_name}.py", headers=platform_admin.headers,
        )


async def test_static_worker_acknowledges_handoff_while_its_workflow_finishes(
    async_session_factory, e2e_api_url, e2e_client, platform_admin, remote_launcher, tmp_path,
):
    _, old_id = remote_launcher
    replacement_identity = LauncherIdentity(
        launcher_id=uuid4(), incarnation_id=uuid4(), job_uid=None, pod_uid=None,
        hostname=f"e2e-handoff-{uuid4().hex[:8]}", form="static",
    )
    replacement = _TestLauncher(api_url=e2e_api_url, identity=replacement_identity)
    function_name = f"e2e_handoff_{uuid4().hex}"
    started = tmp_path / "started"
    release = tmp_path / "release"
    source = f'''from bifrost import workflow
import asyncio
from pathlib import Path

@workflow(name="{function_name}")
async def {function_name}(hold: bool = False):
    if hold:
        Path({str(started)!r}).touch()
        while not Path({str(release)!r}).exists():
            await asyncio.sleep(0.1)
    return {{"held": hold}}
'''

    async def old_started() -> bool | None:
        return True if started.exists() else None

    async def old_inventory() -> dict[str, Any]:
        response = e2e_client.get(
            "/api/platform/workers/instances",
            params={"form": "static", "limit": 100},
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, response.text
        return next(item for item in response.json()["items"] if item["id"] == str(old_id))

    async def acknowledged() -> str | None:
        item = await old_inventory()
        if item["state"] == "draining":
            return item["drain_acknowledged_at"]
        return None

    async def retired() -> dict[str, Any] | None:
        item = await old_inventory()
        return item if item["state"] == "retired" else None

    async def succeeded(execution_id: str) -> Execution | None:
        execution = await _execution(async_session_factory, execution_id)
        if execution is not None and execution.status == ExecutionStatus.SUCCESS:
            return execution
        return None

    try:
        workflow = await _register_workflow(
            e2e_client, platform_admin.headers, source=source, function_name=function_name,
        )
        old_run = await _start(e2e_client, platform_admin.headers, workflow["id"], hold=True)
        await _wait_for(old_started, timeout=30, description="old worker's running child")
        assert (await old_inventory())["drain_acknowledged_at"] is None

        # Drive the canonical drain transition while the launcher stays up and
        # neither worker is on the SIGTERM timer. Repeating the request for
        # this exact incarnation is safe while the handoff is in progress.
        drain = e2e_client.post(
            f"/api/platform/workers/{old_id}/drain", headers=platform_admin.headers,
        )
        assert drain.status_code == 200, drain.text
        assert drain.json()["id"] == str(old_id)
        assert drain.json()["state"] == "draining"
        repeated_drain = e2e_client.post(
            f"/api/platform/workers/{old_id}/drain", headers=platform_admin.headers,
        )
        assert repeated_drain.status_code == 200, repeated_drain.text
        assert repeated_drain.json()["id"] == str(old_id)
        assert repeated_drain.json()["state"] == "draining"
        assert repeated_drain.json()["end_reason"] == "planned_upgrade"
        ack = await _wait_for(acknowledged, timeout=15, description="old worker's handoff acknowledgement")

        queued_run = await _start(e2e_client, platform_admin.headers, workflow["id"])
        queued = await _execution(async_session_factory, queued_run)
        assert queued is not None and queued.status == ExecutionStatus.PENDING

        await replacement.connect()
        second = await _wait_for(
            lambda: succeeded(queued_run), timeout=30, description="replacement worker's result"
        )
        assert second.result == {"held": False}
        async with async_session_factory() as db:
            claimed_by = await db.scalar(
                select(ExecutionWorkerClaim.worker_id).where(
                    ExecutionWorkerClaim.family == "workflow_execution",
                    ExecutionWorkerClaim.subject_id == UUID(queued_run),
                )
            )
        assert claimed_by == replacement_identity.incarnation_id
        old = await _execution(async_session_factory, old_run)
        assert old is not None and old.status == ExecutionStatus.RUNNING

        release.touch()
        first = await _wait_for(
            lambda: succeeded(old_run), timeout=30, description="old worker's result"
        )
        assert first.result == {"held": True}
        receipt = await _wait_for(retired, timeout=20, description="old worker retirement")
        assert receipt["drain_acknowledged_at"] == ack
    finally:
        release.touch()
        try:
            await replacement.stop()
        finally:
            async with async_session_factory.begin() as db:
                await db.execute(
                    delete(ExecutionWorker).where(ExecutionWorker.id == replacement_identity.incarnation_id)
                )
            e2e_client.delete(
                f"/api/files/editor?path=workflows/{function_name}.py", headers=platform_admin.headers,
            )


async def test_heartbeat_loss_requires_new_static_incarnation_without_disrupting_peer(
    async_session_factory, e2e_api_url,
) -> None:
    from websockets.asyncio.client import connect

    from src.worker.remote.launcher import StaticIncarnationLost

    control_url = e2e_api_url.replace("http://", "ws://", 1).rstrip("/") + "/api/worker-control"
    lost_identity = LauncherIdentity.from_environment({"HOSTNAME": "lost-static"})
    peer_identity = LauncherIdentity.from_environment({"HOSTNAME": "peer-static"})
    replacement_identity = LauncherIdentity.from_environment({"HOSTNAME": "lost-static"})
    secret = get_settings().secret_key
    worker_ids = [identity.incarnation_id for identity in (lost_identity, peer_identity, replacement_identity)]

    try:
        async with connect(control_url) as socket:
            lost = Launcher(socket, identity=lost_identity, secret=secret)
            await lost.hello({})
        async with connect(control_url) as socket:
            peer = Launcher(socket, identity=peer_identity, secret=secret)
            await peer.hello({})

        # Model the committed outcome of heartbeat-loss reconciliation for
        # this worker without delaying the test or changing its neighbor.
        async with async_session_factory() as db:
            await db.execute(
                update(ExecutionWorker).where(ExecutionWorker.id == lost_identity.incarnation_id)
                .values(state="lost", end_reason="heartbeat_lost", ended_at=func.now())
            )
            await db.commit()

        async with connect(control_url) as socket:
            with pytest.raises(StaticIncarnationLost):
                await lost.reconnect(socket, {})
        async with connect(control_url) as socket:
            await peer.reconnect(socket, {})
            assert peer.session_generation == 2
        async with connect(control_url) as socket:
            replacement = Launcher(socket, identity=replacement_identity, secret=secret)
            await replacement.hello({})
            assert replacement.session_generation == 1

        async with async_session_factory() as db:
            old = await db.get(ExecutionWorker, lost_identity.incarnation_id)
            assert old is not None
            assert (old.state, old.end_reason, old.remote_session_generation) == ("lost", "heartbeat_lost", 1)
    finally:
        async with async_session_factory() as db:
            await db.execute(delete(ExecutionWorker).where(ExecutionWorker.id.in_(worker_ids)))
            await db.commit()
