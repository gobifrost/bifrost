"""Regression tests for low-contention execution metric aggregation."""

from datetime import date
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from src.core.metrics import _upsert_daily_metrics, _upsert_workflow_roi
from src.models.enums import ExecutionStatus


@pytest.mark.asyncio
async def test_daily_metrics_update_uses_one_database_statement() -> None:
    """Do not hold the shared daily row across a select/update round trip."""
    session = AsyncMock()

    await _upsert_daily_metrics(
        db=session,
        today=date.today(),
        org_id=None,
        status=ExecutionStatus.SUCCESS.value,
        duration_ms=123,
        peak_memory_bytes=456,
        cpu_total_seconds=0.25,
        time_saved=7,
        value=8.0,
    )

    session.execute.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("org_id", [None, uuid4()])
async def test_runs_with_different_samples_send_the_same_prebuilt_statements(org_id) -> None:
    """Every completed run sends these; building one costs more than sending it."""
    session = AsyncMock()

    for duration in (1, 2):
        await _upsert_daily_metrics(
            db=session, today=date.today(), org_id=org_id, status=ExecutionStatus.SUCCESS.value,
            duration_ms=duration, peak_memory_bytes=duration, cpu_total_seconds=0.5, time_saved=0, value=0.0,
        )
        await _upsert_workflow_roi(
            db=session, today=date.today(), workflow_id=uuid4(), org_id=org_id,
            is_success=True, time_saved=duration, value=1.0,
        )

    daily, roi, next_daily, next_roi = (call.args for call in session.execute.await_args_list)
    assert daily[0] is next_daily[0]
    assert roi[0] is next_roi[0]
    assert (daily[1]["run_total_duration_ms"], next_daily[1]["run_total_duration_ms"]) == (1, 2)
    assert (roi[1]["run_total_time_saved"], next_roi[1]["run_total_time_saved"]) == (1, 2)
