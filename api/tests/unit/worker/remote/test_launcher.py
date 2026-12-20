"""Physical launcher transport fencing contracts."""

from __future__ import annotations

import asyncio
import json
import pickle
import time
from dataclasses import asdict, dataclass
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.worker.remote.identity import LauncherIdentity
from src.worker.remote.launcher import Child, Launcher
from src.worker.remote.protocol import ControlEnvelope, STATIC_INCARNATION_LOST_CLOSE
from src.repositories.executions import _make_json_safe


@pytest.mark.asyncio
async def test_reconnect_blocks_events_until_welcome_fences_the_new_socket() -> None:
    identity = LauncherIdentity(
        launcher_id=uuid4(), incarnation_id=uuid4(), job_uid=None, pod_uid=None,
        hostname="runner", form="static",
    )
    old_socket = AsyncMock()
    new_socket = AsyncMock()
    welcome_pending = asyncio.Event()
    release_welcome = asyncio.Event()

    async def receive_welcome() -> str:
        welcome_pending.set()
        await release_welcome.wait()
        return json.dumps({"event": "welcome", "session_generation": 2})

    new_socket.recv.side_effect = receive_welcome
    launcher = Launcher(old_socket, identity=identity, secret="secret")
    launcher.session_generation = 1

    reconnect = asyncio.create_task(launcher.reconnect(new_socket, {}))
    await welcome_pending.wait()
    sample = asyncio.create_task(launcher.send({"event": "sample"}))
    await asyncio.sleep(0)

    assert new_socket.send.await_count == 1
    release_welcome.set()
    await asyncio.gather(reconnect, sample)

    assert old_socket.send.await_count == 0
    sample_frame = ControlEnvelope.from_json(new_socket.send.await_args_list[1].args[0])
    assert sample_frame.session_generation == 2
    assert sample_frame.sequence == 1
    assert sample_frame.kind == "event"
    assert sample_frame.payload == {"event": "sample"}


@pytest.mark.asyncio
@pytest.mark.parametrize("decode_error", [ModuleNotFoundError, AttributeError, pickle.UnpicklingError])
async def test_decode_error_completes_workflow_and_releases_child(monkeypatch, decode_error) -> None:
    identity = LauncherIdentity(
        launcher_id=uuid4(), incarnation_id=uuid4(), job_uid=None, pod_uid=None,
        hostname="runner", form="static",
    )
    socket = AsyncMock()
    launcher = Launcher(socket, identity=identity, secret="secret")
    launcher.session_generation = 1
    pipe = MagicMock()
    pipe.fileno.return_value = 42
    pipe.get_nowait.side_effect = decode_error("private exception detail")
    child = Child(
        "route", "execution", 123, MagicMock(), pipe, time.monotonic(), 0,
        memory_request_bytes=64 * 1024 * 1024,
    )
    launcher.children[child.route_id] = child
    monkeypatch.setattr(asyncio.get_running_loop(), "remove_reader", MagicMock())

    launcher.result_ready(child.route_id)
    await asyncio.gather(*launcher._tasks)

    socket.send.assert_awaited_once()
    frame = ControlEnvelope.from_json(socket.send.await_args.args[0])
    assert frame.payload["event"] == "result"
    assert frame.payload["route_id"] == child.route_id
    result = frame.payload["result"]
    assert result["execution_id"] == child.execution_id
    assert result["status"] == "Failed"
    assert result["error_type"] == "SerializationError"
    assert "private exception detail" not in result["error"]
    assert launcher.inventory()["routes"] == []
    pipe.close.assert_called_once()


@dataclass
class DisplayContainsNul:
    number: int

    def __repr__(self) -> str:
        return "a\x00b"


def _cycle():
    result = []
    result.append(result)
    return result


@pytest.mark.parametrize(
    ("value", "problem"),
    [(DisplayContainsNul(42), None), ({float("inf"): "private"}, "non-finite"), (_cycle(), "circular reference")],
    ids=["dataclass", "inf-key", "cycle"],
)
async def test_launcher_preserves_storable_results_and_reports_wire_rejections(monkeypatch, value, problem):
    identity = LauncherIdentity(
        launcher_id=uuid4(), incarnation_id=uuid4(), job_uid=None, pod_uid=None,
        hostname="runner", form="static",
    )
    socket = AsyncMock()
    launcher = Launcher(socket, identity=identity, secret="secret")
    launcher.session_generation = 1
    child = Child("route", "execution", 123, MagicMock(), MagicMock(), time.monotonic(), 0)
    launcher.children[child.route_id] = child
    monkeypatch.setattr(asyncio.get_running_loop(), "remove_reader", MagicMock())

    await launcher.finish(child, {"success": True, "status": "Success", "result": value})

    socket.send.assert_awaited_once()
    frame = ControlEnvelope.from_json(socket.send.await_args.args[0])
    result = frame.payload["result"]
    if problem is None:
        # Freeze main's remote transport and then its database normalization.
        envelope = ControlEnvelope(1, 1, "event", {"result": value})
        main_wire = json.loads(json.dumps(asdict(envelope), default=str, separators=(",", ":")))
        main_value = main_wire["payload"]["result"]
        main_storage = json.dumps(json.loads(json.dumps(main_value, default=str))).encode()
        assert result["status"] == "Success"
        assert json.dumps(_make_json_safe(result["result"])).encode() == main_storage
    else:
        assert result["status"] == "Failed"
        assert result["error_type"] == "SerializationError"
        assert problem in result["error"]
        assert "private" not in result["error"]


async def test_launcher_preserves_result_with_non_finite_captured_key(monkeypatch):
    identity = LauncherIdentity(
        launcher_id=uuid4(), incarnation_id=uuid4(), job_uid=None, pod_uid=None,
        hostname="runner", form="static",
    )
    socket = AsyncMock()
    launcher = Launcher(socket, identity=identity, secret="secret")
    launcher.session_generation = 1
    child = Child("route", "execution", 123, MagicMock(), MagicMock(), time.monotonic(), 0)
    launcher.children[child.route_id] = child
    monkeypatch.setattr(asyncio.get_running_loop(), "remove_reader", MagicMock())

    await launcher.finish(child, {
        "success": True, "status": "Success", "result": "ok",
        "variables": {"bands": {float("inf"): "unbounded"}},
    })

    socket.send.assert_awaited_once()
    frame = ControlEnvelope.from_json(socket.send.await_args.args[0])
    assert frame.payload["result"]["status"] == "Success"
    assert frame.payload["result"]["result"] == "ok"
    assert frame.payload["result"]["variables"] == {"bands": {"Infinity": "unbounded"}}



@pytest.mark.asyncio
async def test_lost_static_incarnation_is_replaced_after_stopping_old_launcher(monkeypatch) -> None:
    from contextlib import asynccontextmanager

    from websockets.exceptions import ConnectionClosedError
    from websockets.frames import Close

    from src.worker.remote import launcher as remote_launcher

    monkeypatch.setenv("HOSTNAME", "runner")
    monkeypatch.setenv("BIFROST_SECRET_KEY", "synthetic-test-key")
    identity = LauncherIdentity.from_environment({"HOSTNAME": "runner"})
    monkeypatch.setattr(remote_launcher, "load_launcher_identity", lambda: identity)

    sockets = [AsyncMock() for _ in range(4)]
    connections = iter(sockets)
    welcome = json.dumps({"event": "welcome", "session_generation": 1})
    sockets[0].recv.return_value = welcome
    sockets[1].recv.side_effect = ConnectionClosedError(Close(1008, ""), None)
    sockets[2].recv.side_effect = ConnectionClosedError(Close(STATIC_INCARNATION_LOST_CLOSE, ""), None)
    sockets[3].recv.return_value = welcome

    @asynccontextmanager
    async def connect(*_args):
        socket = next(connections, None)
        if socket is None:
            raise asyncio.CancelledError("unexpected extra reconnect")
        yield socket

    monkeypatch.setattr(remote_launcher, "connect_control", connect)
    monkeypatch.setattr(remote_launcher, "load_control_headers", lambda _url: {})
    monkeypatch.setattr(asyncio.get_running_loop(), "add_signal_handler", MagicMock())
    monkeypatch.setattr(remote_launcher.asyncio, "sleep", AsyncMock())
    stopped = []
    started = []

    async def start(launcher):
        started.append(launcher.identity)
        if len(started) == 2:
            assert stopped == [identity]

    async def stop(launcher):
        stopped.append(launcher.identity)

    async def receive(launcher, *_args):
        if len(started) == 1:
            raise ConnectionError("transport disconnected")
        launcher.retired.set()

    monkeypatch.setattr(Launcher, "start", start)
    monkeypatch.setattr(Launcher, "stop", stop)
    monkeypatch.setattr(remote_launcher, "_receive_control_commands", receive)

    assert await remote_launcher._run_launcher() == 0
    assert len(started) == 2
    assert started[1].incarnation_id != identity.incarnation_id
    assert started[1].launcher_id != identity.launcher_id
    assert stopped == started
    hellos = [json.loads(socket.send.await_args_list[0].args[0])["hello"] for socket in sockets]
    assert [hello["hello_sequence"] for hello in hellos] == [1, 2, 3, 1]
    assert [hello["incarnation_id"] for hello in hellos] == [
        str(identity.incarnation_id),
        str(identity.incarnation_id),
        str(identity.incarnation_id),
        str(started[1].incarnation_id),
    ]
