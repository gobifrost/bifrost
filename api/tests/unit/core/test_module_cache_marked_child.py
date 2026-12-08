"""A marked execution child never reads parent Redis or S3 for source."""

from __future__ import annotations

import asyncio
import sys
from concurrent.futures import Future
from importlib import import_module
from threading import Thread
from unittest.mock import MagicMock

import httpx
import pytest

import src.core.module_cache_sync as module_cache_sync
from src.services.execution.virtual_import import VirtualModuleFinder


@pytest.mark.parametrize("thread_api", ["thread", "run_in_executor", "to_thread"])
async def test_child_import_in_workflow_thread_keeps_solution_scope(monkeypatch, thread_api) -> None:
    from bifrost import client as bifrost_client

    name = "threaded_solution_helper"
    path = f"{name}.py"
    storage_path = f"_solutions/sol-1/{path}"
    engine = MagicMock()
    engine.engine_request_sync.return_value = httpx.Response(
        200, json={"kind": "module", "path": path, "storage_path": storage_path, "content": "VALUE = 42"},
    )
    monkeypatch.setattr(module_cache_sync, "_execution_child", False)
    monkeypatch.setattr(bifrost_client, "get_engine_socket_path", lambda: None)
    monkeypatch.setattr(bifrost_client, "get_client", lambda: engine)
    monkeypatch.setattr(sys, "meta_path", [VirtualModuleFinder(), *sys.meta_path])
    module_cache_sync.mark_execution_child()

    def load():
        return import_module(name)

    module_cache_sync.set_solution_context("sol-1", global_repo_access=False)
    try:
        if thread_api == "thread":
            result = Future()

            def load_in_thread():
                try:
                    result.set_result(load())
                except Exception as exc:
                    result.set_exception(exc)

            thread = Thread(target=load_in_thread)
            thread.start()
            thread.join()
            module = result.result()
        elif thread_api == "run_in_executor":
            module = await asyncio.get_running_loop().run_in_executor(None, load)
        else:
            module = await asyncio.to_thread(load)
    finally:
        module_cache_sync.clear_solution_context()
        sys.modules.pop(name, None)

    assert module.VALUE == 42
    engine.engine_request_sync.assert_called_once_with(
        "GET", "/api/sdk/modules-resolve",
        params={"name": name, "solution_id": "sol-1", "global_repo_access": False},
    )


def test_marked_network_child_uses_scoped_engine_transport_without_redis_or_s3(monkeypatch) -> None:
    from bifrost import client as bifrost_client

    engine = MagicMock()
    engine.engine_request_sync.side_effect = [
        httpx.Response(
            200,
            json={
                "kind": "module",
                "path": "modules/tool.py",
                "storage_path": "_solutions/sol-1/modules/tool.py",
                "content": "VALUE = 1\n",
                "hash": "abc",
            },
        ),
        httpx.Response(
            200,
            json={"content": "VALUE = 1\n", "path": "modules/tool.py", "hash": "abc"},
        ),
    ]
    monkeypatch.setattr(module_cache_sync, "_execution_child", False)
    monkeypatch.setattr(bifrost_client, "get_engine_socket_path", lambda: None)
    monkeypatch.setattr(bifrost_client, "get_client", lambda: engine)
    monkeypatch.setattr(
        module_cache_sync,
        "_get_sync_redis",
        lambda: (_ for _ in ()).throw(AssertionError("child must not read Redis")),
    )
    monkeypatch.setattr(
        module_cache_sync,
        "_get_storage_module",
        lambda _: (_ for _ in ()).throw(AssertionError("child must not read S3")),
    )

    module_cache_sync.mark_execution_child()
    module_cache_sync.set_solution_context("sol-1", global_repo_access=False)
    try:
        resolution = module_cache_sync.resolve_module_sync("modules.tool")
        module = module_cache_sync.get_module_sync("modules/tool.py")
    finally:
        module_cache_sync.clear_solution_context()

    assert resolution.storage_path == "_solutions/sol-1/modules/tool.py"
    assert module is not None and module["content"] == "VALUE = 1\n"
    assert engine.engine_request_sync.call_args_list[0].args == (
        "GET",
        "/api/sdk/modules-resolve",
    )
    assert engine.engine_request_sync.call_args_list[0].kwargs == {
        "params": {
            "name": "modules.tool",
            "solution_id": "sol-1",
            "global_repo_access": False,
        }
    }
    assert engine.engine_request_sync.call_args_list[1].args == (
        "GET",
        "/api/sdk/modules/_solutions/sol-1/modules/tool.py",
    )
