"""Deadline diagnostics use synthetic credentials and an in-memory SDK transport."""

import asyncio
import multiprocessing
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import httpx

from bifrost import client
from src.core import module_cache_sync
from src.services.execution import worker
from src.services.execution.template_process import _SendQueue
from src.services.execution.worker_stage import MAX_MARKERS, Stage, report, start_reporting


def test_challenged_source_fetch_reports_blocked_sync_refresh(monkeypatch):
    api = "https://synthetic.invalid"
    coordinator = client._ConnectionRefreshCoordinator()
    waiting = threading.Event()
    requests = []

    def challenge(request):
        requests.append(request.url.path)
        return httpx.Response(401, headers={
            "WWW-Authenticate": 'Bearer error="invalid_token", error_description="refresh_required"',
        })

    def get_coordinator(url):
        assert url == api
        waiting.set()
        return coordinator

    def run_child():
        start_reporting(child.fileno())
        return asyncio.run(worker.run_execution(str(uuid4()), {
            "caller": {"user_id": str(uuid4()), "email": "test@example.com", "name": "Test"},
            "name": "test", "file_path": "workflows/test.py", "function_name": "run",
            "engine_token": "synthetic-access", "engine_refresh_token": "synthetic-refresh",
        }))

    monkeypatch.setenv("BIFROST_API_URL", api)
    monkeypatch.setenv("BIFROST_ACCESS_TOKEN", "synthetic-access")
    monkeypatch.setenv("BIFROST_REFRESH_TOKEN", "synthetic-refresh")
    monkeypatch.setattr(worker, "_clear_workspace_modules", lambda: None)
    monkeypatch.setattr(module_cache_sync, "_execution_child", True)
    monkeypatch.setattr(client, "_refresh_coordinator", get_coordinator)
    # Stop before the refresh network request once the synthetic lock is released.
    monkeypatch.setattr(client, "resolve_credentials", lambda _: None)
    sdk = client.BifrostClient(api, "synthetic-access")
    monkeypatch.setattr(client, "_injected_client", sdk)
    transport = client.RefreshingClient(
        base_url=api, transport=httpx.MockTransport(challenge), refresh=sdk._refresh_access_token_sync,
        headers={"Authorization": "Bearer synthetic-access"},
    )
    monkeypatch.setattr(sdk, "_sync_http_for", lambda **kwargs: transport)
    child, parent = multiprocessing.Pipe()
    work = _SendQueue(parent)
    with child, parent, sdk._sync_http, transport, ThreadPoolExecutor(max_workers=1) as pool:
        with coordinator.lock:
            run = pool.submit(run_child)
            assert waiting.wait(5)
            assert not run.done()
            assert requests == ["/api/sdk/modules/workflows/test.py"]
            assert work.deadline_stage() == "sync_token_refresh"
        result = run.result(timeout=5)
        assert result["logs"] == []
        assert result["error_type"] == "WorkflowLoadError"
        assert work.deadline_stage() == "reading_source"


def test_deadline_accepts_only_known_stage_codes():
    child, parent = multiprocessing.Pipe()
    with child, parent:
        work = _SendQueue(parent)
        assert work.deadline_stage() == "unreported"
        os.write(child.fileno(), bytes([Stage.READING_SOURCE, Stage.LOADING_MODULE]))
        assert work.deadline_stage() == "loading_module"
        os.write(child.fileno(), b"private text")
        assert work.deadline_stage() == "unknown"
        child.close()
        assert work.deadline_stage() == "unknown"


def test_stage_reporting_stops_at_the_snapshot_limit():
    def report_many():
        start_reporting(child.fileno())
        for _ in range(MAX_MARKERS * 2):
            report(Stage.SYNC_TOKEN_REFRESH)

    child, parent = multiprocessing.Pipe()
    with child, parent, ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(report_many).result(timeout=5)
        work = _SendQueue(parent)
        assert work.deadline_stage() == "unknown"
        assert work.deadline_stage() == "unreported"
