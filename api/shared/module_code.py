"""Compiled workspace code that the launcher keeps for later runs.

Every run is a new process that imports its workspace modules from source, so
each one would compile them all again. The launcher keeps the compiled code
(``src.worker.remote.module_code``) and runs ask it over a private socket.

Runs of different organizations share a launcher, so:

* A run asks with a hash of the file name and the whole source. It gets code
  only for source it already holds.
* A run can offer source, never code. The launcher has it compiled in separate
  processes (``main``) and stores it under the hash it computes itself.
* A run takes code from the launcher's own process only, whatever is
  listening at the socket's path.

Standard library only: the compiling process imports nothing else.
"""

from __future__ import annotations

import hashlib
import logging
import marshal
import os
import socket
import struct
import sys
import threading
from types import CodeType
from typing import BinaryIO

from shared.process_credentials import PROTECTION_READY, make_non_dumpable

logger = logging.getLogger(__name__)

KEY_BYTES = 32
# Compiling less than this costs about as much as asking.
MIN_SOURCE_BYTES = 2 * 1024
MAX_SOURCE_BYTES = 4 * 1024 * 1024
# A little source can compile to hundreds of MiB of folded constants.
MAX_CODE_BYTES = 8 * 1024 * 1024
MAX_FILENAME_BYTES = 4096

GET = b"G"
PUT = b"P"
HIT = b"H"
MISS = b"M"
# Not stored either, and the launcher asks this run for the source.
WANTED = b"W"

REPLY_TIMEOUT_SECONDS = 5
# For one module.
_COMPILE_MEMORY_BYTES = 1024 * 1024 * 1024
_COMPILE_CPU_SECONDS = 60


def code_key(filename: bytes, source: bytes) -> bytes:
    """Identify one compile by a process at this one's optimization level.

    Not the source hash that module metadata carries.
    """
    digest = hashlib.sha256(b"bifrost-module-code\0%d\0" % sys.flags.optimize)
    digest.update(len(filename).to_bytes(4, "big") + filename)
    digest.update(source)
    return digest.digest()


def peer_pid(connection: socket.socket) -> int:
    """The process that connected, or for the connecting side the one that listens."""
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    return struct.unpack("3i", credentials)[0]


def put_frame(filename: bytes, source: bytes) -> bytes:
    return b"".join((
        len(filename).to_bytes(4, "big"), len(source).to_bytes(4, "big"), filename, source,
    ))


def _compile(source: str, filename: str) -> CodeType:
    return compile(source, filename, "exec", dont_inherit=True)


class _Client:
    """This run's connection to the launcher. Any failure ends its use."""

    def __init__(self, path: str, launcher_pid: int) -> None:
        self._path = path
        self._launcher_pid = launcher_pid
        self._pid = os.getpid()
        self._lock = threading.Lock()
        self._socket: socket.socket | None = None
        self._failed = False

    def _receive(self, size: int) -> bytes:
        assert self._socket is not None
        data = bytearray()
        while len(data) < size:
            chunk = self._socket.recv(min(size - len(data), 1024 * 1024))
            if not chunk:
                raise ConnectionError("module code socket closed")
            data += chunk
        return bytes(data)

    def _ask(self, filename: bytes, source: bytes) -> tuple[bytes, bytes]:
        if self._socket is None:
            self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self._socket.settimeout(REPLY_TIMEOUT_SECONDS)
            self._socket.connect(self._path)
            if peer_pid(self._socket) != self._launcher_pid:
                raise ConnectionError("module code socket is not the launcher's")
        key = code_key(filename, source)
        self._socket.sendall(GET + key)
        status = self._receive(1)
        if self._receive(KEY_BYTES) != key:
            raise ConnectionError("module code reply is for another module")
        code = self._receive(int.from_bytes(self._receive(4), "big")) if status == HIT else b""
        return status, code

    def compile(self, source: str, filename: str) -> CodeType:
        name, encoded = filename.encode(), source.encode()
        # A process that workflow code forked would share this connection.
        if (
            not MIN_SOURCE_BYTES <= len(encoded) <= MAX_SOURCE_BYTES
            or len(name) > MAX_FILENAME_BYTES
            or os.getpid() != self._pid
        ):
            return _compile(source, filename)
        with self._lock:
            status = MISS
            if not self._failed:
                try:
                    status, code = self._ask(name, encoded)
                    if status == HIT:
                        return marshal.loads(code)
                except (OSError, EOFError, ValueError, TypeError) as exc:
                    self._fail(exc)
                    status = MISS
            compiled = _compile(source, filename)
            if status == WANTED:
                assert self._socket is not None
                try:
                    self._socket.sendall(PUT + put_frame(name, encoded))
                except OSError as exc:
                    self._fail(exc)
            return compiled

    def _fail(self, exc: Exception) -> None:
        logger.warning("Compiled module code is unavailable, this run compiles its own: %s", exc)
        self._failed = True
        if self._socket is not None:
            self._socket.close()


_client: _Client | None = None


def install_module_code_socket(path: str, launcher_pid: int) -> None:
    """Use the launcher's compiled code for the rest of this process."""
    global _client
    _client = _Client(path, launcher_pid)


def compile_module(source: str, filename: str) -> CodeType:
    """Compile workspace source, or load what the launcher compiled earlier."""
    if _client is None:
        return _compile(source, filename)
    return _client.compile(source, filename)


def _compile_for_later(filename: bytes, source: bytes, output: BinaryIO) -> None:
    import resource
    import warnings

    resource.setrlimit(resource.RLIMIT_AS, (_COMPILE_MEMORY_BYTES,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (_COMPILE_CPU_SECONDS,) * 2)
    # The run that offered the source has already shown its warnings.
    warnings.simplefilter("ignore")
    code = marshal.dumps(_compile(source.decode(), filename.decode()))
    if len(code) > MAX_CODE_BYTES:
        raise ValueError("compiled module is too large to keep")
    with output:
        output.write(code)


def main() -> None:
    """Answer each ``put_frame`` on stdin with its key and length-prefixed code, or length 0.

    The launcher starts this once, isolated (``-I``) and before any run. Each
    module compiles in its own fork, so one that exhausts its limits or
    crashes the compiler costs only itself.
    """
    from src.services.execution.oom_priority import ForkOomScore

    frames, results = sys.stdin.buffer, sys.stdout.buffer
    oom_score = ForkOomScore()
    # See shared.process_credentials.
    make_non_dumpable()
    results.write(PROTECTION_READY)
    results.flush()
    while header := frames.read(8):
        filename = frames.read(int.from_bytes(header[:4], "big"))
        source = frames.read(int.from_bytes(header[4:], "big"))
        receive, send = os.pipe()
        pid = oom_score.fork()
        if pid == 0:
            status = 1
            try:
                _compile_for_later(filename, source, os.fdopen(send, "wb"))
                status = 0
            finally:
                os._exit(status)
        os.close(send)
        with os.fdopen(receive, "rb") as compiled:
            code = compiled.read()
        if os.waitpid(pid, 0)[1] != 0:
            code = b""
        results.write(code_key(filename, source) + len(code).to_bytes(4, "big") + code)
        results.flush()
