"""Keep compiled workspace code in the launcher for the runs it forks.

``shared.module_code`` describes the exchange and what keeps runs apart.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile
from collections import OrderedDict, deque
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from shared.module_code import (
    GET,
    HIT,
    KEY_BYTES,
    MAX_FILENAME_BYTES,
    MIN_SOURCE_BYTES,
    MAX_SOURCE_BYTES,
    MISS,
    PUT,
    REPLY_TIMEOUT_SECONDS,
    WANTED,
    code_key,
    peer_pid,
    put_frame,
)
from shared.process_credentials import PROTECTION_READY, split_platform_credentials

if TYPE_CHECKING:
    from src.worker.remote.launcher import Launcher

logger = logging.getLogger(__name__)

STORED_BYTES = 64 * 1024 * 1024
# Source waiting to be compiled, and the most one run may offer.
OFFERED_BYTES = 16 * 1024 * 1024
# No run can start while the launcher waits for the compiler.
COMPILER_START_SECONDS = 10
COMPILER_REPLY_SECONDS = 75
# Isolated: it runs the image's own code, whatever the environment says.
_COMPILER = (
    sys.executable, "-I", "-c",
    "import sys; sys.path.insert(0, sys.argv[1]); from shared.module_code import main; main()",
    str(Path(__file__).parents[3]),
)


class ModuleCode:
    def __init__(self, launcher: Launcher) -> None:
        self.launcher = launcher
        # What a run passes to ``install_module_code_socket``.
        self.address: tuple[str, int] | None = None
        self._directory: tempfile.TemporaryDirectory[str] | None = None
        self._server: asyncio.Server | None = None
        self._connections: dict[int, asyncio.Task[None]] = {}
        self._stored: OrderedDict[bytes, bytes] = OrderedDict()
        self._stored_bytes = 0
        # Keys a run was asked to offer, or whose source waits to be compiled.
        self._expected: set[bytes] = set()
        self._offered: deque[tuple[bytes, bytes]] = deque()
        self._offered_bytes = 0
        self._compiler: asyncio.subprocess.Process | None = None
        self._compiling: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Call before the first run: the compiler is not yet protected as it starts.

        Without a compiler there is no ``address``, and runs compile their own code.
        """
        try:
            await self._start()
        except (OSError, RuntimeError, asyncio.IncompleteReadError) as exc:
            logger.warning("Runs on this worker compile their own workspace code: %r", exc)
            await self.stop()

    async def _start(self) -> None:
        self._compiler = await asyncio.create_subprocess_exec(
            *_COMPILER, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            env=split_platform_credentials(os.environ)[0],
        )
        assert self._compiler.stdout is not None
        async with asyncio.timeout(COMPILER_START_SECONDS):
            if await self._compiler.stdout.readexactly(len(PROTECTION_READY)) != PROTECTION_READY:
                raise RuntimeError("module compiler did not confirm process protection")
        self._directory = tempfile.TemporaryDirectory(prefix="bf-code-")
        path = os.path.join(self._directory.name, "modules")
        self._server = await asyncio.start_unix_server(self._accept, path)
        os.chmod(path, 0o600)
        self.address = (path, os.getpid())

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
        compiler = self._compiler
        tasks = [*self._connections.values(), *([self._compiling] if self._compiling else [])]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if compiler is not None:
            with suppress(ProcessLookupError):
                compiler.kill()
            await compiler.wait()
        if self._directory is not None:
            self._directory.cleanup()

    def _is_run(self, pid: int) -> bool:
        return pid in self.launcher.solution_calls.children or any(
            child.pid == pid and not child.agent_run for child in self.launcher.children.values()
        )

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        pid = peer_pid(writer.get_extra_info("socket"))
        if pid in self._connections or not self._is_run(pid):
            writer.close()
            return
        task = asyncio.create_task(self._serve(reader, writer))
        self._connections[pid] = task
        task.add_done_callback(lambda _: self._connections.pop(pid, None))

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        wanted: bytes | None = None
        allowance = OFFERED_BYTES
        try:
            while operation := await reader.read(1):
                if operation == GET:
                    self._expected.discard(wanted or b"")
                    wanted = None
                    key = await reader.readexactly(KEY_BYTES)
                    code = self._stored.get(key)
                    if code is not None:
                        self._stored.move_to_end(key)
                        writer.write(HIT + key + len(code).to_bytes(4, "big") + code)
                    elif key in self._expected or allowance <= 0 or not self._can_compile():
                        writer.write(MISS + key)
                    else:
                        wanted = key
                        self._expected.add(key)
                        writer.write(WANTED + key)
                    async with asyncio.timeout(REPLY_TIMEOUT_SECONDS):
                        await writer.drain()
                elif operation == PUT and wanted is not None:
                    sizes = await reader.readexactly(8)
                    name_bytes, source_bytes = (int.from_bytes(part, "big") for part in (sizes[:4], sizes[4:]))
                    if (
                        name_bytes > MAX_FILENAME_BYTES
                        or not MIN_SOURCE_BYTES <= source_bytes <= MAX_SOURCE_BYTES
                    ):
                        return
                    filename = await reader.readexactly(name_bytes)
                    source = await reader.readexactly(source_bytes)
                    allowance -= len(sizes) + name_bytes + source_bytes
                    if code_key(filename, source) != wanted:
                        return
                    if self._offer(wanted, put_frame(filename, source)):
                        wanted = None
                else:
                    return
        except (ConnectionError, asyncio.IncompleteReadError):
            # The run ended, or was stopped, while asking.
            pass
        except TimeoutError:
            # Closing would keep the reply for a run that does not read it.
            writer.transport.abort()
        finally:
            self._expected.discard(wanted or b"")
            writer.close()

    def _can_compile(self) -> bool:
        return self._compiler is not None and self._compiler.returncode is None

    def _offer(self, key: bytes, frame: bytes) -> bool:
        """Queue one module for compiling. False leaves it to a later run."""
        if self._offered_bytes + len(frame) > OFFERED_BYTES:
            return False
        self._offered.append((key, frame))
        self._offered_bytes += len(frame)
        if self._compiling is None:
            self._compiling = asyncio.create_task(self._compile_offered())
        return True

    async def _compile_offered(self) -> None:
        try:
            while self._offered:
                key, frame = self._offered.popleft()
                self._offered_bytes -= len(frame)
                try:
                    if self._can_compile():
                        self.launcher.check_fork_pressure()
                        async with asyncio.timeout(COMPILER_REPLY_SECONDS):
                            self._store(key, await self._compile(key, frame))
                except (MemoryError, OSError, RuntimeError, asyncio.IncompleteReadError) as exc:
                    logger.warning("Could not compile a workspace module for later runs: %r", exc)
                finally:
                    self._expected.discard(key)
        finally:
            self._compiling = None

    async def _compile(self, key: bytes, frame: bytes) -> bytes:
        compiler = self._compiler
        assert compiler is not None and compiler.stdin is not None and compiler.stdout is not None
        try:
            compiler.stdin.write(frame)
            await compiler.stdin.drain()
            if await compiler.stdout.readexactly(len(key)) != key:
                raise RuntimeError("module compiler answered for another module")
            size = int.from_bytes(await compiler.stdout.readexactly(4), "big")
            return await compiler.stdout.readexactly(size)
        except BaseException:
            # The rest of this answer would be read as the next module's code.
            self._compiler = None
            with suppress(ProcessLookupError):
                compiler.kill()
            raise

    def release_cache(self) -> None:
        """Yield cached code and pending work to running workflows under pressure."""
        self._stored.clear()
        self._stored_bytes = 0
        for key, _ in self._offered:
            self._expected.discard(key)
        self._offered.clear()
        self._offered_bytes = 0

    def _store(self, key: bytes, code: bytes) -> None:
        if not code:
            return
        self._stored[key] = code
        self._stored_bytes += len(code)
        while self._stored_bytes > STORED_BYTES:
            _, evicted = self._stored.popitem(last=False)
            self._stored_bytes -= len(evicted)
