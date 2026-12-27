"""Result, logs and variables report a failed execution read the same way."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from src.routers import executions

HIDDEN = "You do not have permission to view this execution"
NO_DIAGNOSTICS = "You do not have permission to view execution diagnostics"


@pytest.mark.parametrize(
    ("endpoint", "forbidden_detail"),
    [
        ("get_execution_result", HIDDEN),
        ("get_execution_logs", HIDDEN),
        ("get_execution_variables", NO_DIAGNOSTICS),
    ],
)
@pytest.mark.parametrize("error", ["NotFound", "Forbidden"])
async def test_read_error_status_and_detail(monkeypatch, endpoint, forbidden_detail, error):
    execution_id = uuid4()
    monkeypatch.setattr(
        executions.ExecutionReadAdapter, endpoint, AsyncMock(return_value=(None, error))
    )
    monkeypatch.setattr(
        executions, "run_not_found_suffix", AsyncMock(return_value=" It may have expired.")
    )

    with pytest.raises(HTTPException) as raised:
        await getattr(executions, endpoint)(execution_id, SimpleNamespace(db=object(), user=object()))

    expected = (
        (404, f"Execution {execution_id} not found. It may have expired.")
        if error == "NotFound"
        else (403, forbidden_detail)
    )
    assert (raised.value.status_code, raised.value.detail) == expected
