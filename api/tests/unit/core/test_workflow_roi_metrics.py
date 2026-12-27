"""ROI bookkeeping must never fail the execution that triggered it."""

from unittest.mock import AsyncMock
from uuid import uuid4

from src.core.metrics import update_workflow_roi_daily
from src.models.enums import ExecutionStatus


async def _update(session: AsyncMock) -> None:
    await update_workflow_roi_daily(
        workflow_id=str(uuid4()),
        org_id=str(uuid4()),
        status=ExecutionStatus.SUCCESS.value,
        time_saved=5,
        value=1.5,
        db=session,
    )


async def test_existing_workflow_is_upserted_and_left_for_the_caller_to_commit() -> None:
    session = AsyncMock()
    session.scalar.return_value = True

    await _update(session)

    session.execute.assert_awaited_once()
    session.commit.assert_not_awaited()
    session.rollback.assert_not_awaited()


async def test_deleted_workflow_is_skipped() -> None:
    session = AsyncMock()
    session.scalar.return_value = False

    await _update(session)

    session.execute.assert_not_awaited()


async def test_failed_upsert_rolls_back_without_raising() -> None:
    session = AsyncMock()
    session.scalar.return_value = True
    session.execute.side_effect = RuntimeError("database unavailable")

    await _update(session)

    session.rollback.assert_awaited_once()
