"""Route SDK calls from live workflow peers without sending arguments over control."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import struct
import tempfile
import time
from contextlib import suppress
from uuid import uuid4

_LIMIT = 16 * 1024 * 1024
_FAILURE = {"success": False, "error": "Solution call interrupted"}


class SolutionCalls:
    def __init__(self, launcher):
        self.launcher = launcher
        self.path: str | None = None
        self.directory = None
        self.server = None
        self.pending: dict[str, asyncio.Future] = {}
        self.children: dict[int, tuple[str, str]] = {}
        self.active: set[asyncio.Task] = set()

    async def start(self):
        self.directory = tempfile.TemporaryDirectory(prefix="bf-sdk-")
        self.path = os.path.join(self.directory.name, "calls")
        self.server = await asyncio.start_unix_server(self.accept, self.path)
        os.chmod(self.path, 0o600)

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        for task in list(self.active):
            task.cancel()
        await asyncio.gather(*self.active, return_exceptions=True)
        if self.directory:
            self.directory.cleanup()

    def accept(self, reader, writer):
        task = asyncio.create_task(self.handle(reader, writer))
        self.active.add(task)
        task.add_done_callback(self.active.discard)

    def deliver(self, payload):
        future = self.pending.get(payload["request_id"])
        if future and not future.done():
            future.set_result(payload["result"])

    async def request(self, eid, action, **fields):
        key = str(uuid4())
        future = asyncio.get_running_loop().create_future()
        self.pending[key] = future
        try:
            async with asyncio.timeout(15):
                await self.launcher.send(
                    {
                        "event": "solution_call",
                        "request_id": key,
                        "execution_id": eid,
                        "action": action,
                        **fields,
                    }
                )
                return await future
        finally:
            self.pending.pop(key, None)

    def peer(self, writer):
        sock = writer.get_extra_info("socket")
        pid, _, _ = struct.unpack(
            "3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        )
        if pid in self.children:
            return self.children[pid]
        for child in self.launcher.children.values():
            if child.pid == pid and not (
                child.agent_run
                or child.service
                or child.stopping
                or child.terminal_reason
            ):
                return child.execution_id, None
        raise PermissionError

    async def handle(self, reader, writer):
        try:
            try:
                eid, parent = self.peer(writer)
                async with asyncio.timeout(15):
                    size = int.from_bytes(await reader.readexactly(4), "big")
                    if size > _LIMIT:
                        raise ValueError
                    call = json.loads(await reader.readexactly(size))
                args, kwargs = call.pop("args"), call.pop("kwargs")
                if not isinstance(args, list) or not isinstance(kwargs, dict):
                    raise ValueError
                if call.keys() - {
                    "slug",
                    "installation_id",
                    "module_name",
                    "module",
                    "function",
                } or not all(
                    isinstance(v, str) and len(v) <= 256 for v in call.values()
                ):
                    raise ValueError
                if len(self.children) >= 32:
                    raise RuntimeError
                reply = await self.request(
                    eid, "authorize", selector=call, parent_grant=parent
                )
                if reply["success"]:
                    reply = await self.run(reader, eid, reply["context"], args, kwargs)
                body = json.dumps(reply, allow_nan=False).encode()
                if len(body) > _LIMIT:
                    raise ValueError
            except Exception:
                body = json.dumps(_FAILURE).encode()
            # A cancelled caller can close its socket before the reply is sent.
            with suppress(ConnectionError):
                writer.write(len(body).to_bytes(4, "big") + body)
                await writer.drain()
        finally:
            writer.close()

    async def run(self, reader, eid, context, args, kwargs):
        started = time.monotonic()
        token = context["engine_token"]
        outcome = "failure"
        try:
            context.update(
                args=args,
                kwargs=kwargs,
                sdk_invocation_socket=self.path,
                module_code_socket=self.launcher.module_code.address,
            )
            async with self.launcher._template_lock:
                self.launcher.check_fork_pressure()
                if reader.at_eof() or len(self.children) >= 32:
                    raise RuntimeError
                pid, work, result = await asyncio.to_thread(
                    self.launcher.template.fork,
                    worker_id="solution-export",
                    sdk_socket_path=None,
                )
                self.children[pid] = (eid, token)
            loop = asyncio.get_running_loop()
            ready = asyncio.Event()
            disconnect = asyncio.create_task(reader.read(1))
            received = asyncio.create_task(ready.wait())
            child_fd = None
            try:
                child_fd = os.pidfd_open(pid)
                loop.add_reader(result.fileno(), ready.set)
                await asyncio.to_thread(work.put, (eid, context))
                done, _ = await asyncio.wait(
                    (received, disconnect), return_when=asyncio.FIRST_COMPLETED
                )
                if disconnect in done:
                    raise ConnectionError
                response = await asyncio.to_thread(result.get)
                if not response["success"]:
                    return {
                        "success": False,
                        "error": "Solution function failed ("
                        + response.get("category", "invalid response")
                        + ")",
                    }
                outcome = "success"
                return {"success": True, "result": response["result"]}
            finally:
                self.children.pop(pid, None)
                loop.remove_reader(result.fileno())
                disconnect.cancel()
                received.cancel()
                if child_fd is not None:
                    with suppress(ProcessLookupError):
                        signal.pidfd_send_signal(child_fd, signal.SIGKILL)
                    os.close(child_fd)
                work.close()
                result.close()
        finally:
            finished = await self.request(
                eid,
                "finish",
                token=token,
                outcome=outcome,
                duration_ms=round(1000 * (time.monotonic() - started)),
            )
            if not finished["success"]:
                raise RuntimeError
