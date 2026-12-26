"""One export per clean template fork. No workflow history or variable capture."""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import logging
import os
from datetime import datetime
from typing import Any


def run_export(execution_id: str, data: dict[str, Any]) -> dict[str, Any]:
    # This one-shot process never forwards user stdout, tracebacks or logs to
    # the parent's execution. Only the explicit JSON return crosses the pipe.
    logging.disable(logging.CRITICAL)
    with open(os.devnull, "w") as sink:
        os.dup2(sink.fileno(), 1)
        os.dup2(sink.fileno(), 2)
    try:
        return asyncio.run(_invoke(execution_id, data))
    except Exception as exc:
        # Fixed error vocabulary only. Messages and tracebacks may contain inputs.
        category = {
            ModuleNotFoundError: "missing dependency",
            ImportError: "source unavailable",
            TypeError: "invalid arguments or result",
            PermissionError: "access denied",
            ValueError: "invalid value or result",
            AttributeError: "invalid export",
        }.get(type(exc), "execution failed")
        return {"success": False, "category": category}


async def _invoke(execution_id: str, data: dict[str, Any]) -> dict[str, Any]:
    from bifrost._context import set_execution_context
    from bifrost._execution_context import ExecutionContext, Organization
    from src.core.module_cache_sync import set_solution_context
    from src.services.execution.worker import _set_process_engine_credentials

    if not _set_process_engine_credentials(data):
        raise RuntimeError("Missing SDK invocation authority")
    install = data["solution_id"]
    set_solution_context(install, data["outbound"], source_hashes=data["source_hashes"])
    identity = data["identity"]
    if identity["workflow_deadline"]:
        identity["workflow_deadline"] = datetime.fromisoformat(
            identity["workflow_deadline"]
        )
    if identity["organization"]:
        identity["organization"] = Organization(**identity["organization"])
    context = ExecutionContext(
        execution_id=execution_id, solution_id=install, **identity
    )
    context._register_dynamic_secret(data["engine_token"])
    set_execution_context(context)
    name = data["path"].removesuffix(".py").removesuffix("/__init__").replace("/", ".")
    module = importlib.import_module(name)
    if (
        getattr(module, "__storage_path__", None)
        != f"_solutions/{install}/{data['path']}"
    ):
        raise ImportError("Export did not resolve inside its installation")
    function = vars(module)[data["function"]]
    metadata = function.__bifrost_export__
    if function.__module__ != name or not inspect.iscoroutinefunction(function):
        raise TypeError("Invalid Solution export")
    arguments = inspect.signature(function).bind(*data["args"], **data["kwargs"])
    sensitive = set()
    for key in metadata.sensitive:
        value = arguments.arguments.get(key)
        if value is not None:
            if not isinstance(value, str):
                raise TypeError("Sensitive arguments must be strings")
            context._register_dynamic_secret(value)
            sensitive.add(value)
    result = await function(*arguments.args, **arguments.kwargs)
    # Normalize once, before any custom return object can reach the result pipe.
    result = json.loads(json.dumps(result, allow_nan=False))
    secrets = sensitive | context._collect_secret_values()

    def check(value):
        if isinstance(value, str) and any(
            secret and secret in value for secret in secrets
        ):
            raise ValueError("Secret in SDK output")
        if isinstance(value, dict):
            for key, item in value.items():
                check(key)
                check(item)
        elif isinstance(value, list):
            for item in value:
                check(item)

    check(result)
    return {"success": True, "result": result}
