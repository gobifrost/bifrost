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
