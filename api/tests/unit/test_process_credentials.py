"""Platform credentials never enter an exec-time environment untrusted code can read.

Linux publishes the environment a process received at exec in
``/proc/<pid>/environ``; deleting from ``os.environ`` does not erase it, forked
children inherit it, and same-UID processes can read a dumpable process's copy.
"""

from __future__ import annotations

import pytest

from shared.process_credentials import (
    is_platform_credential,
    split_platform_credentials,
)

_CREDENTIALS = {
    "BIFROST_PUBLIC_URL": "https://bifrost.example",
    "BIFROST_S3_BUCKET": "bucket",
    "BIFROST_AZURE_BLOB_AUTH": "managed_identity",
    "BIFROST_AZURE_BLOB_MANAGED_IDENTITY_CLIENT_ID": "synthetic-client",
    "BIFROST_SECRET_KEY": "k" * 40,
    "BIFROST_DATABASE_URL": "postgresql+asyncpg://bifrost:pw@db:5432/bifrost",
    "BIFROST_REDIS_URL": "redis://redis:6379/0",
    "BIFROST_S3_ACCESS_KEY": "ak",
    "BIFROST_S3_SECRET_KEY": "sk",
    "BIFROST_ACCESS_TOKEN": "token",
    "BIFROST_WORKER_CONTROL_HEADERS": '{"Authorization": "Bearer x"}',
    "BIFROST_WORKER_CAPACITY_TOKEN": "capacity",
    "BIFROST_AZURE_BLOB_ACCOUNT_KEY": "blob",
    "BIFROST_DEFAULT_USER_PASSWORD": "pw",
    "ANTHROPIC_API_KEY": "llm",
    "OPENAI_API_KEY": "llm",
    "AWS_SESSION_TOKEN": "aws",
    "OTEL_EXPORTER_OTLP_HEADERS": "api-key=otel",
    "PIP_INDEX_URL": "https://user:pw@index.example/simple",
}
_SETTINGS = {
    "PATH": "/usr/bin",
    "HOME": "/home/bifrost",
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://otel:4318",
    "HTTPS_PROXY": "http://user:pw@proxy.example:3128",
    "PIP_INDEX_URL_PUBLIC": "https://index.example/simple",
}


@pytest.mark.parametrize("name", sorted(_CREDENTIALS))
def test_credentials_are_classified(name: str) -> None:
    assert is_platform_credential(name, _CREDENTIALS[name])


@pytest.mark.parametrize("name", sorted(_SETTINGS))
def test_settings_and_egress_proxies_are_not_credentials(name: str) -> None:
    assert not is_platform_credential(name, _SETTINGS[name])


def test_split_partitions_the_environment() -> None:
    exec_env, credentials = split_platform_credentials({**_CREDENTIALS, **_SETTINGS})
    assert exec_env == _SETTINGS
    assert credentials == _CREDENTIALS


def test_agent_fork_restores_parent_oom_score(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.services.execution import oom_priority

    writes: list[bytes] = []
    monkeypatch.setattr(oom_priority.os, "open", lambda *args: 42)
    monkeypatch.setattr(oom_priority.os, "pread", lambda *args: b"0\n")
    monkeypatch.setattr(oom_priority.os, "pwrite", lambda fd, value, offset: writes.append(value))
    monkeypatch.setattr(oom_priority.os, "fork", lambda: 123)
    assert oom_priority.ForkOomScore().fork() == 123
    assert writes == [b"1000", b"0"]


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", [
    {"BIFROST_S3_ACCESS_KEY": "synthetic-access", "BIFROST_S3_SECRET_KEY": "synthetic-secret"},
    {"BIFROST_AZURE_BLOB_AUTH": "managed_identity", "BIFROST_AZURE_BLOB_ACCOUNT_KEY": "synthetic-key"},
])
async def test_build_runner_bootstrap_delivers_database_and_storage_configuration(monkeypatch, storage):
    import json
    from unittest.mock import AsyncMock, Mock

    from shared import process_credentials

    env = {"PATH": "/usr/bin", "BIFROST_DATABASE_URL": "synthetic-db", **storage,
           "BIFROST_WORKER_CONTROL_HEADERS": "synthetic-launcher-only"}
    monkeypatch.setattr(process_credentials.os, "environ", env)
    pipe = Mock()
    pipe.drain = AsyncMock()
    process = Mock(stdin=pipe)
    async def spawn_child(*args, **kwargs):
        import os
        import socket
        with socket.socket(fileno=os.dup(kwargs["pass_fds"][0])) as ready:
            ready.sendall(process_credentials.PROTECTION_READY)
        return process

    spawn = AsyncMock(side_effect=spawn_child)
    monkeypatch.setattr(process_credentials.asyncio, "create_subprocess_exec", spawn)

    await process_credentials.exec_with_credentials(
        "src.jobs.platform.runner", "job", "lease", volunteer_for_oom_kill=True,
        start_new_session=True,
    )

    args, kwargs = spawn.call_args
    assert args[1:4] == ("-m", "shared.process_credentials", "--volunteer-for-oom-kill")
    assert args[5:] == ("src.jobs.platform.runner", "job", "lease")
    assert kwargs["env"] == {"PATH": "/usr/bin"}
    assert kwargs["start_new_session"] is True
    assert json.loads(pipe.write.call_args.args[0]) == {
        "BIFROST_DATABASE_URL": "synthetic-db", **storage,
    }
    pipe.close.assert_called_once()


def test_bootstrap_restores_configuration_before_importing_runner(monkeypatch):
    import io
    import json
    from types import SimpleNamespace
    from unittest.mock import Mock

    from shared import process_credentials
    from src.services.execution import oom_priority

    events = []
    env = {}
    monkeypatch.setattr(process_credentials.os, "environ", env)
    monkeypatch.setattr(process_credentials.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(
        json.dumps({"BIFROST_DATABASE_URL": "synthetic-db", "BIFROST_S3_BUCKET": "synthetic"}).encode()
    )))
    monkeypatch.setattr(process_credentials.os, "open", lambda *args: 10)
    monkeypatch.setattr(process_credentials.os, "dup2", Mock())
    monkeypatch.setattr(process_credentials.os, "close", Mock())
    monkeypatch.setattr(oom_priority, "volunteer_for_oom_kill", lambda: events.append("oom"))
    monkeypatch.setattr(process_credentials, "make_non_dumpable", lambda: events.append("protect"))

    def run(module, **kwargs):
        assert module == "src.jobs.platform.runner"
        assert env == {"BIFROST_DATABASE_URL": "synthetic-db", "BIFROST_S3_BUCKET": "synthetic"}
        events.append("run")

    monkeypatch.setattr(process_credentials.runpy, "run_module", run)
    monkeypatch.setattr(process_credentials.sys, "argv", [])
    import socket
    parent, child = socket.socketpair()
    process_credentials._run_with_credentials([
        "--volunteer-for-oom-kill", str(child.detach()), "src.jobs.platform.runner"
    ])
    assert parent.recv(100) == process_credentials.PROTECTION_READY
    parent.close()
    assert events == ["oom", "protect", "run"]


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [b"invalid", b""])
async def test_invalid_or_missing_protection_confirmation_sends_no_credentials(monkeypatch, reply):
    import os
    import socket
    from unittest.mock import AsyncMock, Mock
    from shared import process_credentials

    pipe = Mock()
    process = Mock(stdin=pipe, returncode=None)
    process.wait = AsyncMock()

    async def spawn(*args, **kwargs):
        with socket.socket(fileno=os.dup(kwargs["pass_fds"][0])) as ready:
            ready.sendall(reply)
        return process

    monkeypatch.setattr(process_credentials.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(RuntimeError, match="confirm process protection"):
        await process_credentials.exec_with_credentials("synthetic")
    pipe.write.assert_not_called()
    pipe.close.assert_called_once()
    process.kill.assert_called_once()
    process.wait.assert_awaited_once()


@pytest.mark.asyncio
async def test_protection_confirmation_timeout_sends_no_credentials(monkeypatch):
    import os
    import socket
    from unittest.mock import AsyncMock, Mock
    from shared import process_credentials

    pipe = Mock()
    process = Mock(stdin=pipe, returncode=None)
    process.wait = AsyncMock()
    peers = []

    async def spawn(*args, **kwargs):
        peers.append(socket.socket(fileno=os.dup(kwargs["pass_fds"][0])))
        return process

    monkeypatch.setattr(process_credentials.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(process_credentials, "PROTECTION_READY_TIMEOUT", 0.01)
    try:
        with pytest.raises(TimeoutError):
            await process_credentials.exec_with_credentials("synthetic")
        pipe.write.assert_not_called()
        process.kill.assert_called_once()
        process.wait.assert_awaited_once()
    finally:
        for peer in peers:
            peer.close()


def test_agent_template_confirms_only_after_protection(monkeypatch):
    from unittest.mock import Mock
    from src.services.execution import template_process

    events = []
    pipe = Mock()
    pipe.recv_bytes.side_effect = [b"auth", b"{}"]
    pipe.send_bytes.side_effect = lambda frame: events.append(("ready", frame))
    monkeypatch.setattr(template_process, "Connection", lambda fd: pipe)
    monkeypatch.setattr(template_process, "make_non_dumpable", lambda: events.append("protect"))
    monkeypatch.setattr(template_process, "ForkOomScore", lambda: events.append("oom"))
    monkeypatch.setattr(template_process, "_template_main", lambda *args: events.append("main"))
    monkeypatch.setattr(template_process.multiprocessing, "set_start_method", lambda *a, **k: None)
    monkeypatch.setattr(template_process.multiprocessing, "current_process", lambda: Mock())
    template_process._template_subprocess_entry(1, "agent")
    assert events == ["oom", "protect", ("ready", template_process.PROTECTION_READY), "main"]


@pytest.mark.parametrize("condition", ["invalid", "missing", "timeout"])
def test_agent_template_failure_sends_no_credentials_and_reaps(monkeypatch, condition):
    from unittest.mock import Mock
    from src.services.execution import template_process

    parent, child = Mock(), Mock()
    parent.poll.return_value = condition != "timeout"
    parent.recv_bytes.side_effect = EOFError() if condition == "missing" else None
    parent.recv_bytes.return_value = b"invalid"
    process = Mock(pid=123)
    process.poll.return_value = None
    monkeypatch.setattr(template_process.multiprocessing, "Pipe", lambda: (parent, child))
    monkeypatch.setattr(template_process.subprocess, "Popen", lambda *a, **kw: process)
    with pytest.raises((RuntimeError, EOFError)):
        template_process.TemplateProcess("agent").start()
    parent.send_bytes.assert_not_called()
    parent.close.assert_called_once()
    process.kill.assert_called_once()
    process.wait.assert_called_once()


def test_agent_template_protection_failure_never_confirms(monkeypatch):
    from unittest.mock import Mock
    from src.services.execution import template_process

    pipe = Mock()
    monkeypatch.setattr(template_process, "Connection", lambda fd: pipe)
    monkeypatch.setattr(template_process, "ForkOomScore", Mock())
    monkeypatch.setattr(template_process, "make_non_dumpable", Mock(side_effect=OSError("failed")))
    with pytest.raises(OSError, match="failed"):
        template_process._template_subprocess_entry(1, "agent")
    pipe.send_bytes.assert_not_called()


def test_workflow_template_sends_no_platform_credentials(monkeypatch):
    import json
    from unittest.mock import Mock
    from src.services.execution import template_process

    parent, child = Mock(), Mock()
    parent.poll.return_value = True
    parent.recv.return_value = {"status": "ready", "pid": 123}
    process = Mock(pid=123)
    process.poll.return_value = None
    monkeypatch.setattr(template_process.os, "environ", {"BIFROST_SECRET_KEY": "synthetic"})
    monkeypatch.setattr(template_process.multiprocessing, "Pipe", lambda: (parent, child))
    monkeypatch.setattr(template_process.subprocess, "Popen", lambda *a, **kw: process)
    template_process.TemplateProcess("workflow").start()
    assert json.loads(parent.send_bytes.call_args_list[1].args[0]) == {}


@pytest.mark.asyncio
async def test_bootstrap_delivers_synthetic_configuration_to_real_child(monkeypatch, tmp_path):
    import sys
    from shared import process_credentials

    (tmp_path / "synthetic_receiver.py").write_text(
        "import os, pathlib, sys\n"
        "pathlib.Path(sys.argv[1]).write_text(os.environ['BIFROST_TEST_SECRET'])\n"
    )
    destination = tmp_path / "result"
    monkeypatch.setenv("PYTHONPATH", str(tmp_path) + ":" + ":".join(sys.path))
    monkeypatch.setenv("BIFROST_TEST_SECRET", "synthetic-value")
    process = await process_credentials.exec_with_credentials("synthetic_receiver", str(destination))
    assert await process.wait() == 0
    assert destination.read_text() == "synthetic-value"


def test_agent_template_waits_for_confirmation_before_sending(monkeypatch):
    import json
    from unittest.mock import Mock
    from src.services.execution import template_process

    parent, child = Mock(), Mock()
    parent.poll.return_value = True
    events = []
    parent.recv_bytes.side_effect = lambda **kw: events.append("ready") or template_process.PROTECTION_READY
    parent.send_bytes.side_effect = lambda data: events.append(data)
    parent.recv.return_value = {"status": "ready", "pid": 123}
    process = Mock(pid=123)
    process.poll.return_value = None
    monkeypatch.setattr(template_process.os, "environ", {"BIFROST_SECRET_KEY": "synthetic"})
    monkeypatch.setattr(template_process.multiprocessing, "Pipe", lambda: (parent, child))
    monkeypatch.setattr(template_process.subprocess, "Popen", lambda *a, **kw: process)
    template_process.TemplateProcess("agent").start()
    assert events[0] == "ready"
    assert json.loads(events[2]) == {"BIFROST_SECRET_KEY": "synthetic"}
