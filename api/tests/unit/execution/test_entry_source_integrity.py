"""Entry source is verified before either worker can execute module code."""

import base64
import hashlib
import logging
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.services.execution import worker


@pytest.mark.parametrize("service", [False, True])
@pytest.mark.parametrize("digest", [None, "0" * 64])
async def test_unverified_source_never_reaches_the_loader(monkeypatch, service, digest):
    code = "raise AssertionError('unverified module executed')\n"
    loader = MagicMock(side_effect=AssertionError("loader must not be called"))
    execute = AsyncMock()
    monkeypatch.setattr(worker, "_clear_workspace_modules", lambda: None)
    monkeypatch.setattr(worker, "_set_process_engine_credentials", lambda _: True)
    monkeypatch.setattr("bifrost._service_runtime.install_legacy_service_token", lambda _: None)
    monkeypatch.setattr("src.core.module_cache_sync.get_module_sync", lambda _: {"content": code})
    monkeypatch.setattr("src.services.execution.module_loader.load_workflow_from_db", loader)
    monkeypatch.setattr("src.services.execution.engine.execute", execute)
    context = {
        "caller": {"user_id": str(uuid4()), "email": "test@example.com", "name": "Test"},
        "name": "test", "function_name": "run", "file_path": "workflows/test.py",
        "content_hash": digest,
    }
    if service:
        context["service"] = {"attempt_id": str(uuid4()), "token": "test-token"}

    result = await worker.run_execution(str(uuid4()), context)

    assert result["status"] == "Failed"
    assert "source" in result["error_message"].lower()
    loader.assert_not_called()
    execute.assert_not_awaited()


@pytest.mark.parametrize("source_available", [False, True])
async def test_workflow_startup_logs_identify_source_read_and_module_load(
    monkeypatch, caplog, source_available,
):
    execution_id = str(uuid4())
    code = "synthetic module source"

    def read_source(path):
        assert caplog.records[-1].message == "Execution startup: reading workflow source"
        return {"content": code} if source_available else None

    def load_module(**kwargs):
        assert caplog.records[-1].message == "Execution startup: loading workflow module"
        return None, None, "Synthetic load error"

    monkeypatch.setattr(worker, "_clear_workspace_modules", lambda: None)
    monkeypatch.setattr(worker, "_set_process_engine_credentials", lambda _: True)
    monkeypatch.setattr("src.core.module_cache_sync.get_module_sync", read_source)
    monkeypatch.setattr("src.services.execution.module_loader.load_workflow_from_db", load_module)

    with caplog.at_level(logging.INFO, logger=worker.__name__):
        result = await worker.run_execution(execution_id, {
            "caller": {"user_id": str(uuid4()), "email": "test@example.com", "name": "Test"},
            "name": "synthetic-name",
            "file_path": "workflows/synthetic.py",
            "function_name": "run",
            "content_hash": hashlib.sha256(code.encode()).hexdigest(),
        })

    stages = ["preparing workspace modules", "reading workflow source"]
    if source_available:
        stages.append("loading workflow module")
    assert [
        (record.getMessage(), record.__dict__["execution_id"])
        for record in caplog.records
        if record.getMessage().startswith("Execution startup:")
    ] == [(f"Execution startup: {stage}", execution_id) for stage in stages]
    assert result["error_type"] == ("WorkflowLoadError" if source_available else "ExecutableNotFound")
    assert result["logs"] == []


async def test_a_failed_source_read_is_reported_as_a_load_error(monkeypatch):
    monkeypatch.setattr(worker, "_clear_workspace_modules", lambda: None)
    monkeypatch.setattr(worker, "_set_process_engine_credentials", lambda _: True)
    monkeypatch.setattr(
        "src.core.module_cache_sync.get_module_sync",
        MagicMock(side_effect=ConnectionError("Redis connection refused")),
    )

    result = await worker.run_execution(str(uuid4()), {
        "caller": {"user_id": str(uuid4()), "email": "test@example.com", "name": "Test"},
        "name": "test", "function_name": "run", "file_path": "workflows/test.py",
    })

    assert result["status"] == "Failed"
    assert result["error_type"] == "WorkflowLoadError"
    assert "Redis connection refused" in result["error_message"]


@pytest.mark.parametrize("missing", ["function_name", "file_path"])
async def test_a_workflow_without_an_entry_point_is_reported_as_not_found(monkeypatch, missing):
    read_source = MagicMock()
    monkeypatch.setattr(worker, "_clear_workspace_modules", lambda: None)
    monkeypatch.setattr(worker, "_set_process_engine_credentials", lambda _: True)
    monkeypatch.setattr("src.core.module_cache_sync.get_module_sync", read_source)
    context = {
        "caller": {"user_id": str(uuid4()), "email": "test@example.com", "name": "Test"},
        "name": "test", "function_name": "run", "file_path": "workflows/test.py",
    }
    context[missing] = None

    result = await worker.run_execution(str(uuid4()), context)

    assert result["status"] == "Failed"
    assert result["error_type"] == "ExecutableNotFound"
    read_source.assert_not_called()


async def test_worker_reconstructs_thread_trigger_for_the_sdk(monkeypatch):
    monkeypatch.setattr(worker, "_set_process_engine_credentials", lambda _: True)
    trigger = {
        "address": {
            "subject": "teams.chat",
            "tenant_id": "tenant-1",
            "external_conversation_id": "conversation-1",
        },
        "external_message_id": "message-1",
        "organization_id": "org-1",
    }
    code = (
        "from bifrost._context import get_execution_context\n"
        "result = get_execution_context().thread_trigger.model_dump()\n"
    )

    result = await worker.run_execution(
        str(uuid4()),
        {
            "caller": {
                "user_id": str(uuid4()),
                "email": "test@example.com",
                "name": "Test",
            },
            "name": "thread_trigger_script",
            "code": base64.b64encode(code.encode()).decode(),
            "thread_trigger": trigger,
        },
    )

    assert result["status"] == "Success"
    assert result["result"] == {
        "address": {**trigger["address"], "root_message_id": None},
        "external_message_id": "message-1",
        "organization_id": "org-1",
    }


def test_matching_source_is_accepted():
    code = "VALUE = 'accepted'\n"
    digest = hashlib.sha256(code.encode()).hexdigest()
    assert worker._verify_entry_source(code, {
        "content_hash": digest, "file_path": "workflows/test.py",
    }) == digest


def test_module_startup_streams_are_scrubbed_after_secret_registration(capsys):
    from bifrost._context import capture_worker_secrets
    from src.services.execution.module_loader import exec_from_db

    path = f"workflows/test_{uuid4().hex}.py"
    code = (
        "from bifrost._context import register_secret\n"
        "import sys\n"
        "label = 'first-fixture-line\\nsecond-fixture-line'\n"
        "register_secret(label)\n"
        "print(label)\n"
        "print({'label': label}, file=sys.stderr)\n"
    )
    with capture_worker_secrets():
        exec_from_db(code, path=path, function_name="run")

    captured = capsys.readouterr()
    assert captured.out == "[REDACTED]\n"
    assert captured.err == "{'label': '[REDACTED]'}\n"


def test_solution_without_entry_pin_retains_existing_install_behavior():
    code = "VALUE = 'solution'\n"
    assert worker._verify_entry_source(code, {
        "solution_id": str(uuid4()), "file_path": "workflows/test.py",
    }) == hashlib.sha256(code.encode()).hexdigest()
