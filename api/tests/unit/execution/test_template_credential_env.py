"""Templates are exec'd without platform credentials (``/proc/<pid>/environ``).

Workflow children inherit their template's exec-time environment block and can
read it, whatever the template later deletes from ``os.environ``. The agent
profile receives its credentials on the private control Connection instead.
"""

from __future__ import annotations

import json
import os
import threading
from multiprocessing.connection import Connection
from typing import Any

import pytest

from shared.process_credentials import is_platform_credential
from src.services.execution import template_process
from src.services.execution.template_process import TemplateProcess

_ENV = {
    "BIFROST_SECRET_KEY": "k" * 40,
    "BIFROST_DATABASE_URL": "postgresql+asyncpg://bifrost:pw@db:5432/bifrost",
    "BIFROST_S3_SECRET_KEY": "sk",
    "BIFROST_S3_BUCKET": "bucket",
    "ANTHROPIC_API_KEY": "llm",
    "BIFROST_WORKER_CONTROL_HEADERS": "{}",
    "BIFROST_PUBLIC_URL": "https://bifrost.example",
}


def _start_capturing(monkeypatch: pytest.MonkeyPatch, profile: str) -> dict[str, Any]:
    """Run ``start()`` against a fake template that records what it receives."""
    for name, value in _ENV.items():
        monkeypatch.setenv(name, value)
    captured: dict[str, Any] = {}

    class FakeTemplate:
        pid = 4242

        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            captured["env"] = kwargs["env"]
            conn = Connection(os.dup(int(argv[3])))

            def serve() -> None:
                if profile == "agent":
                    conn.send_bytes(template_process.PROTECTION_READY)
                captured["authkey"] = conn.recv_bytes()
                captured["credentials"] = json.loads(conn.recv_bytes())
                conn.send({"status": "error", "error": "fake template stops here"})
                conn.close()

            threading.Thread(target=serve, daemon=True).start()

        def poll(self) -> int:
            return 0

        def kill(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr(template_process.subprocess, "Popen", FakeTemplate)
    with pytest.raises(RuntimeError, match="fake template stops here"):
        TemplateProcess(profile=profile).start()  # type: ignore[arg-type]
    return captured


@pytest.mark.parametrize("profile", ["workflow", "agent"])
def test_exec_env_holds_no_credentials(monkeypatch: pytest.MonkeyPatch, profile: str) -> None:
    captured = _start_capturing(monkeypatch, profile)
    leaked = [name for name, value in captured["env"].items() if is_platform_credential(name, value)]
    assert leaked == []
    assert "BIFROST_PUBLIC_URL" not in captured["env"]
    assert captured["authkey"]


def test_workflow_template_receives_no_credentials_or_storage_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _start_capturing(monkeypatch, "workflow")
    assert captured["credentials"] == {}
    assert "BIFROST_S3_BUCKET" not in captured["env"]


def test_agent_template_receives_credentials_on_its_control_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _start_capturing(monkeypatch, "agent")
    assert captured["credentials"]["BIFROST_SECRET_KEY"] == _ENV["BIFROST_SECRET_KEY"]
    assert captured["credentials"]["BIFROST_DATABASE_URL"] == _ENV["BIFROST_DATABASE_URL"]
    assert captured["credentials"]["ANTHROPIC_API_KEY"] == _ENV["ANTHROPIC_API_KEY"]
    assert "BIFROST_WORKER_CONTROL_HEADERS" not in captured["credentials"]
    assert captured["credentials"]["BIFROST_S3_BUCKET"] == "bucket"




@pytest.mark.parametrize("storage", [
    {"BIFROST_OBJECT_STORAGE_PROVIDER": "s3", "BIFROST_S3_BUCKET": "bucket",
     "BIFROST_S3_ACCESS_KEY": "synthetic-access", "BIFROST_S3_SECRET_KEY": "synthetic-secret"},
    {"BIFROST_OBJECT_STORAGE_PROVIDER": "azure_blob", "BIFROST_AZURE_BLOB_AUTH": "account_key",
     "BIFROST_AZURE_BLOB_ACCOUNT_NAME": "synthetic-account", "BIFROST_AZURE_BLOB_ACCOUNT_KEY": "synthetic-key"},
    {"BIFROST_OBJECT_STORAGE_PROVIDER": "azure_blob", "BIFROST_AZURE_BLOB_AUTH": "managed_identity",
     "BIFROST_AZURE_BLOB_MANAGED_IDENTITY_CLIENT_ID": "synthetic-client"},
])
def test_agent_receives_storage_configuration_privately(
    monkeypatch: pytest.MonkeyPatch, storage: dict[str, str],
) -> None:
    for name, value in storage.items():
        monkeypatch.setenv(name, value)
    captured = _start_capturing(monkeypatch, "agent")
    assert all(name not in captured["env"] for name in storage)
    assert all(captured["credentials"][name] == value for name, value in storage.items()
               if name not in _ENV)


@pytest.mark.parametrize("storage", [
    {"BIFROST_OBJECT_STORAGE_PROVIDER": "s3", "BIFROST_S3_BUCKET": "synthetic-bucket",
     "BIFROST_S3_ACCESS_KEY": "synthetic-access", "BIFROST_S3_SECRET_KEY": "synthetic-secret"},
    {"BIFROST_OBJECT_STORAGE_PROVIDER": "azure_blob", "BIFROST_AZURE_BLOB_ACCOUNT_URL": "https://synthetic.blob.core.windows.net",
     "BIFROST_AZURE_BLOB_CONTAINER": "synthetic", "BIFROST_AZURE_BLOB_AUTH": "account_key",
     "BIFROST_AZURE_BLOB_ACCOUNT_NAME": "synthetic", "BIFROST_AZURE_BLOB_ACCOUNT_KEY": "synthetic-key"},
    {"BIFROST_OBJECT_STORAGE_PROVIDER": "azure_blob", "BIFROST_AZURE_BLOB_ACCOUNT_URL": "https://synthetic.blob.core.windows.net",
     "BIFROST_AZURE_BLOB_CONTAINER": "synthetic", "BIFROST_AZURE_BLOB_AUTH": "managed_identity",
     "BIFROST_AZURE_BLOB_MANAGED_IDENTITY_CLIENT_ID": "synthetic-client"},
])
def test_agent_profile_starts_with_synthetic_storage_settings(
    monkeypatch: pytest.MonkeyPatch, storage: dict[str, str],
) -> None:
    monkeypatch.setenv("BIFROST_SECRET_KEY", "k" * 40)
    for name, value in storage.items():
        monkeypatch.setenv(name, value)
    template = TemplateProcess(profile="agent")
    try:
        template.start()
        assert template.is_alive()
    finally:
        template.shutdown()
