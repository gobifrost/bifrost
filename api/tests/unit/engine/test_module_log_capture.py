"""Execution logs include workspace modules and the engine's own error rows."""

import asyncio
import logging
from importlib.machinery import ModuleSpec
from importlib.util import module_from_spec
from uuid import uuid4

import pytest

from src.sdk.context import ExecutionContext
from src.sdk.errors import UserError, WorkflowExecutionException
from src.services.execution import engine
from src.services.execution.module_loader import exec_from_db
from src.services.execution.virtual_import import VirtualModuleLoader

HELPER = """
import logging

logger = logging.getLogger({logger_name})


def sync():
    logger.debug("helper debug")
    logger.info("helper info")
    logger.error("helper error")


def call_vendor():
    logger.info("Authorization: Bearer module-secret")
"""


@pytest.fixture
def context() -> ExecutionContext:
    return ExecutionContext(
        user_id=str(uuid4()), email="actor@example.test", name="Contoso Actor",
        scope="GLOBAL", organization=None, is_platform_admin=False,
        is_function_key=False, execution_id=str(uuid4()),
    )


@pytest.fixture(autouse=True)
def restore_root_level():
    root_logger = logging.getLogger()
    level = root_logger.level
    yield
    root_logger.setLevel(level)


def _import_helper(logger_name: str = "__name__"):
    """Load a helper the way a worker does: compiled under its relative path."""
    path = "modules/contoso_sync.py"
    loader = VirtualModuleLoader(path, HELPER.format(logger_name=logger_name))
    module = module_from_spec(ModuleSpec("modules.contoso_sync", loader, origin=path))
    loader.exec_module(module)
    return module


def _workflow(source: str, **names):
    run = exec_from_db(source, "features/contoso/workflows/run.py", "run").run
    run.__globals__.update(names)
    return run


async def _run(kind: str, func, context: ExecutionContext) -> list[str]:
    if kind == "service":
        config = engine.ServiceRunConfig(
            service_id=str(uuid4()), attempt_id=str(uuid4()), lease_token="test-lease",
            revision="review", token="test-attempt",
            token_expires_at="2026-10-17T00:00:00Z",
        )
        _, rows, _ = await engine._execute_service_with_trace(
            func, context, {}, config, asyncio.Event()
        )
        return [f"[{row['level']}] {row['message']}" for row in rows]
    _, _, logs = await engine._execute_workflow_with_trace(func, context, {})
    return logs


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["workflow", "service"])
@pytest.mark.parametrize("logger_name", ["__name__", "'contoso'"])
async def test_logs_from_an_imported_workspace_module_are_captured(
    kind, logger_name, context
):
    run = _workflow(
        "async def run():\n    helper.sync()\n", helper=_import_helper(logger_name)
    )

    logs = await _run(kind, run, context)

    assert [row for row in logs if "helper" in row] == [
        "[DEBUG] helper debug",
        "[INFO] helper info",
        "[ERROR] helper error",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["workflow", "service"])
@pytest.mark.parametrize(
    "pathname",
    [
        "/usr/local/lib/python3.14/site-packages/contoso/client.py",
        "/app/src/services/execution/worker.py",
        "modules/never_loaded.py",
    ],
)
async def test_logs_from_outside_the_workspace_stay_out(kind, pathname, context):
    def emit():
        logging.getLogger("contoso.client").handle(
            logging.LogRecord(
                "contoso.client", logging.INFO, pathname, 1, "not ours", (), None
            )
        )

    run = _workflow("async def run():\n    emit()\n", emit=emit)

    assert not [row for row in await _run(kind, run, context) if "not ours" in row]


@pytest.mark.asyncio
async def test_a_module_log_is_redacted_like_a_workflow_log(context):
    run = _workflow(
        "async def run():\n    helper.call_vendor()\n", helper=_import_helper()
    )

    logs = await _run("workflow", run, context)

    assert logs == ["[INFO] Authorization: [REDACTED]"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (UserError("Pick a Contoso site first."), "[ERROR] Pick a Contoso site first."),
        (RuntimeError("boom"), "[ERROR] An error occurred during execution"),
    ],
)
async def test_a_failed_workflow_logs_the_engine_error_row(error, expected, context):
    def fail():
        raise error

    run = _workflow("async def run():\n    fail()\n", fail=fail)

    with pytest.raises(WorkflowExecutionException) as raised:
        await engine._execute_workflow_with_trace(run, context, {})

    assert raised.value.logs[0] == expected
