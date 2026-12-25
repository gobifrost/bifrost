"""Remote bridge dispatch for launcher-originated Solution SDK calls."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID

import pytest

from src.worker.remote.host import Bridge
from src.worker.remote.ownership import RemoteOwnerLease


LEASE = RemoteOwnerLease(
    worker_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
    owner_id=UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"),
    launcher_id=UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
    session_generation=1,
)


def _bridge(execution_id: str) -> tuple[Bridge, object]:
    bridge = Bridge(
        Mock(),
        {"current": 1, "limit": 100, "requirements": {}, "hostname": "runner"},
        LEASE,
    )
    info = SimpleNamespace(execution_id=execution_id)
    bridge.pool = SimpleNamespace(
        processes={
            "workflow-route": SimpleNamespace(
                current_execution=info, result_reported=False
            )
        }
    )
    bridge.pool.handle_event = AsyncMock()
    bridge.reconciliation_ready.set()
    bridge.request = AsyncMock()  # type: ignore[method-assign]
    return bridge, info


@pytest.mark.asyncio
async def test_solution_call_dispatches_without_blocking_bridge_receive() -> None:
    bridge, info = _bridge("execution-1")
    started = asyncio.Event()
    release = asyncio.Event()

    async def handle_call_event(received_info, event):  # type: ignore[no-untyped-def]
        assert received_info is info
        assert event["action"] == "authorize"
        started.set()
        await release.wait()
        return {"token": "opaque"}

    with patch(
        "src.services.execution.solution_invocation.handle_call_event",
        new=handle_call_event,
    ):
        await bridge.receive(
            {
                "event": "solution_call",
                "request_id": "request-1",
                "execution_id": "execution-1",
                "action": "authorize",
            }
        )
        await asyncio.wait_for(started.wait(), timeout=1)

        # A slow SDK call must not prevent control telemetry from being accepted.
        await bridge.receive({"event": "sample", "current": 2, "limit": 100})
        assert bridge.current == 2

        release.set()
        await asyncio.gather(*tuple(bridge.results))

    bridge.request.assert_awaited_once_with(
        "solution_reply",
        {"request_id": "request-1", "result": {"token": "opaque"}},
        expected_generation=LEASE.session_generation,
    )


@pytest.mark.asyncio
async def test_solution_call_refuses_stale_or_unmatched_execution() -> None:
    bridge, _ = _bridge("execution-1")

    with patch(
        "src.services.execution.solution_invocation.handle_call_event",
        new=AsyncMock(),
    ) as handle_call_event:
        await bridge.receive(
            {
                "event": "solution_call",
                "request_id": "request-2",
                "execution_id": "missing-execution",
                "action": "finish",
            }
        )
        await asyncio.gather(*tuple(bridge.results))

    handle_call_event.assert_not_awaited()
    bridge.request.assert_awaited_once_with(
        "solution_reply",
        {"request_id": "request-2", "result": {"error": "Solution call unavailable"}},
        expected_generation=LEASE.session_generation,
    )


@pytest.mark.asyncio
async def test_solution_call_is_fenced_when_the_bridge_generation_changes() -> None:
    bridge, _ = _bridge("execution-1")

    with patch(
        "src.services.execution.solution_invocation.handle_call_event",
        new=AsyncMock(),
    ) as handle_call_event:
        await bridge.receive(
            {
                "event": "solution_call",
                "request_id": "request-3",
                "execution_id": "execution-1",
                "action": "authorize",
            }
        )
        bridge.lease = replace(LEASE, session_generation=2)
        await asyncio.gather(*tuple(bridge.results))

    handle_call_event.assert_not_awaited()
    bridge.request.assert_awaited_once_with(
        "solution_reply",
        {"request_id": "request-3", "result": {"error": "Solution call unavailable"}},
        expected_generation=LEASE.session_generation,
    )


@pytest.mark.asyncio
async def test_private_socket_binds_the_peer_and_never_forwards_arguments():
    import json
    import os
    from src.worker.remote.solution_calls import SolutionCalls

    child = SimpleNamespace(
        pid=os.getpid(),
        execution_id="trusted",
        agent_run=False,
        service=None,
        stopping=False,
        terminal_reason=None,
    )
    launcher = SimpleNamespace(children={"route": child})
    calls = SolutionCalls(launcher)
    events = []

    async def send(event):
        events.append(event)
        calls.deliver(
            {
                "request_id": event["request_id"],
                "result": {"success": False, "error": "denied"},
            }
        )

    launcher.send = send

    async def attempt(**extra):
        reader, writer = await asyncio.open_unix_connection(calls.path)
        payload = {
            "module_name": "docs",
            "module": "records",
            "function": "escrow",
            "args": ["private"],
            "kwargs": {"password": "private"},
            **extra,
        }
        body = json.dumps(payload).encode()
        writer.write(len(body).to_bytes(4, "big") + body)
        size = int.from_bytes(await reader.readexactly(4), "big")
        reply = json.loads(await reader.readexactly(size))
        writer.close()
        await writer.wait_closed()
        return reply

    await calls.start()
    try:
        assert (await attempt())["error"] == "denied"
        assert events[0]["execution_id"] == "trusted"
        assert "private" not in str(events)
        assert not (await attempt(execution_id="spoof"))["success"]
        child.stopping = True
        assert not (await attempt())["success"]
        assert len(events) == 1
    finally:
        await calls.stop()


@pytest.mark.asyncio
async def test_disconnected_caller_kills_the_export_and_finishes_the_grant(monkeypatch):
    import os
    from src.worker.remote.solution_calls import SolutionCalls

    read, write = os.pipe()
    result = Mock(fileno=lambda: read)
    work = Mock()
    launcher = SimpleNamespace(
        _template_lock=asyncio.Lock(),
        check_fork_pressure=Mock(),
        template=Mock(fork=Mock(return_value=(1234, work, result))),
        module_code=SimpleNamespace(address=("/private/modules", 1)),
    )
    calls = SolutionCalls(launcher)
    calls.request = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(os, "pidfd_open", lambda pid: os.dup(read))
    kill = Mock()
    monkeypatch.setattr("signal.pidfd_send_signal", kill)
    reader = asyncio.StreamReader()
    work.put.side_effect = lambda _: loop.call_soon_threadsafe(reader.feed_eof)
    loop = asyncio.get_running_loop()
    try:
        with pytest.raises(ConnectionError):
            await calls.run(reader, "eid", {"engine_token": "opaque"}, [], {})
        assert not calls.children
        kill.assert_called_once()
        assert work.put.call_args.args[0][1]["module_code_socket"] == ("/private/modules", 1)
        assert calls.request.await_args.args == ("eid", "finish")
        assert calls.request.await_args.kwargs["outcome"] == "failure"
    finally:
        os.close(read)
        os.close(write)
