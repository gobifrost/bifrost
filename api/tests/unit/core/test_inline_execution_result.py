"""The terminal execution frame carries small results inline."""

from datetime import datetime, timezone
from uuid import UUID

from src.core.pubsub import INLINE_EXECUTION_RESULT_MAX_BYTES, inline_execution_result
from src.core.workflow_result import encode_workflow_result
from src.repositories.executions import _make_json_safe


def test_small_result_matches_the_persisted_form() -> None:
    result = {
        "id": UUID("11111111-1111-4111-8111-111111111111"),
        "at": datetime(2026, 11, 30, tzinfo=timezone.utc),
        "rows": [1, 2],
    }

    assert inline_execution_result(encode_workflow_result(result)) == {"result": _make_json_safe(result)}


def test_none_result_is_still_inline() -> None:
    assert inline_execution_result(None) == {"result": None}


def test_result_over_the_cap_is_omitted() -> None:
    result = encode_workflow_result("x" * INLINE_EXECUTION_RESULT_MAX_BYTES)
    assert inline_execution_result(result) == {}
