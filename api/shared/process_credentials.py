"""Keep platform credentials out of process state that untrusted code can read.

Linux publishes the environment a process received at ``execve`` in
``/proc/<pid>/environ``. Deleting a variable from ``os.environ`` does not
erase that block, forked children inherit it, and any process with the same
UID can read the block (and ``/proc/<pid>/mem``) of a *dumpable* process.
Workflow code, package build scripts and App build configs run with the same
UID as the processes that hold platform credentials, so:

* A credential holder that shares its UID with untrusted code becomes
  non-dumpable (``make_non_dumpable``) before any untrusted code can run.
* A child that needs credentials is exec'd without them and receives them on
  a private pipe once it is non-dumpable (``exec_with_credentials`` and this
  module's ``__main__``), so they never enter a readable exec-time block.
* A child that must not hold credentials is exec'd without them
  (``split_platform_credentials``).

Standard library only: process entry points import it before application
code.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import runpy
import socket
import sys
from collections.abc import Mapping
from typing import Any

logger = logging.getLogger(__name__)

_PR_SET_DUMPABLE = 4
PROTECTION_READY = b"bifrost-protected-v1"
PROTECTION_READY_TIMEOUT = 30

# Connection strings whose credentials may not appear as URL userinfo.
_CREDENTIAL_NAMES = frozenset({
    "BIFROST_DATABASE_URL",
    "BIFROST_DATABASE_URL_SYNC",
    "BIFROST_RABBITMQ_URL",
    "BIFROST_REDIS_URL",
    "REDIS_URL",
    "CACHE_REDIS_URL",
})

# Secret-bearing name suffixes: signing keys, provider and storage keys,
# tokens, passwords, credential headers (worker control, OTLP exporters).
_CREDENTIAL_SUFFIX = re.compile(
    r"(SECRET|SECRET_KEY|TOKEN|AUTHTOKEN|PASSWORD|PASSWD|API_?KEY|ACCESS_KEY|"
    r"ACCOUNT_KEY|PRIVATE_KEY|CREDENTIALS?|HEADERS|DSN|_AUTH)$",
    re.IGNORECASE,
)

# Any URL carrying a password in its userinfo (``scheme://user:pass@host``).
_URL_WITH_PASSWORD = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://[^/@\s]*:[^/@\s]*@")

# Egress proxies are the deployment's network path for workflow code, which
# keeps receiving them as it does today, authenticated or not.
_EGRESS_PROXY_NAMES = frozenset({
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
})


def is_platform_credential(name: str, value: str) -> bool:
    """Whether an environment entry carries a credential untrusted code must not see."""
    if name in _EGRESS_PROXY_NAMES:
        return False
    return (
        name.startswith("BIFROST_")
        or name in _CREDENTIAL_NAMES
        or _CREDENTIAL_SUFFIX.search(name) is not None
        or _URL_WITH_PASSWORD.match(value) is not None
    )


def split_platform_credentials(
    env: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Return ``(exec_env, credentials)``: ``env`` without and with only its credentials."""
    exec_env: dict[str, str] = {}
    credentials: dict[str, str] = {}
    for name, value in env.items():
        (credentials if is_platform_credential(name, value) else exec_env)[name] = value
    return exec_env, credentials


def make_non_dumpable() -> None:
    """Deny same-UID processes this process's ``/proc/<pid>/{environ,mem,...}``.

    Inherited across ``fork``; ``execve`` resets it. The process can no longer
    open its own ``/proc/self`` files for writing either (``oom_score_adj``),
    so callers volunteer for the OOM killer first. Linux only: other
    development hosts have no ``/proc`` to protect.
    """
    if sys.platform != "linux":
        return
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        errno = ctypes.get_errno()
        raise OSError(errno, os.strerror(errno))


# The physical launcher's edge credential. No child of the launcher needs it.
LAUNCHER_ONLY_CREDENTIALS = frozenset({"BIFROST_WORKER_CONTROL_HEADERS"})


async def exec_with_credentials(
    module: str,
    *args: str,
    volunteer_for_oom_kill: bool = False,
    **kwargs: Any,
) -> asyncio.subprocess.Process:
    """Start ``python -m module *args`` with credentials on a private pipe.

    The child is exec'd without credentials, becomes non-dumpable, then
    reads them from stdin into ``os.environ`` before ``module`` imports any
    application code. ``kwargs`` go to ``asyncio.create_subprocess_exec``.
    """
    exec_env, credentials = split_platform_credentials(os.environ)
    for name in LAUNCHER_ONLY_CREDENTIALS:
        credentials.pop(name, None)
    argv = [sys.executable, "-m", "shared.process_credentials"]
    if volunteer_for_oom_kill:
        argv.append("--volunteer-for-oom-kill")
    parent_ready, child_ready = socket.socketpair()
    parent_ready.setblocking(False)
    process: asyncio.subprocess.Process | None = None
    try:
        process = await asyncio.create_subprocess_exec(
            *argv, str(child_ready.fileno()), module, *args,
            stdin=asyncio.subprocess.PIPE, env=exec_env,
            pass_fds=(child_ready.fileno(),), **kwargs,
        )
        child_ready.close()

        async def read_ready() -> bytes:
            data = b""
            while len(data) <= len(PROTECTION_READY):
                chunk = await asyncio.get_running_loop().sock_recv(
                    parent_ready, len(PROTECTION_READY) + 1 - len(data)
                )
                if not chunk:
                    break
                data += chunk
            return data

        ready = await asyncio.wait_for(read_ready(), timeout=PROTECTION_READY_TIMEOUT)
        if ready != PROTECTION_READY:
            raise RuntimeError("credential receiver did not confirm process protection")
        assert process.stdin is not None
        process.stdin.write(json.dumps(credentials).encode())
        await process.stdin.drain()
        process.stdin.close()
        return process
    except BaseException:
        if process is not None:
            if process.stdin is not None:
                process.stdin.close()
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    logger.debug("Credential receiver exited before it could be terminated")
            await process.wait()
        raise
    finally:
        parent_ready.close()
        child_ready.close()


def _run_with_credentials(argv: list[str]) -> None:
    if argv[:1] == ["--volunteer-for-oom-kill"]:
        argv = argv[1:]
        # Still dumpable and holding no credentials: the last point at which
        # this process can write its own /proc files.
        from src.services.execution.oom_priority import volunteer_for_oom_kill

        volunteer_for_oom_kill()
    if len(argv) < 2:
        raise SystemExit("usage: python -m shared.process_credentials [--volunteer-for-oom-kill] READY_FD MODULE [ARGS...]")
    ready_fd = int(argv.pop(0))
    with socket.socket(fileno=ready_fd) as ready:
        make_non_dumpable()
        ready.sendall(PROTECTION_READY)
    os.environ.update(json.loads(sys.stdin.buffer.read()))
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)
    os.close(devnull)
    sys.argv = list(argv)
    runpy.run_module(argv[0], run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    _run_with_credentials(sys.argv[1:])
