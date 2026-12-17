"""The optimization must read exactly the currently retained audit evidence."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete

from src.models.orm.audit import AuditLog
from src.services.audit_access_rollups import build_hour, missing_hours, prune_expired_hours
from src.services.recommended_access import CheckedAction, _recorded_actions


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_rollups_preserve_cutoff_decisions_and_distinct_run_counts(db_session):
    workflow_id = uuid4()
    first_run, second_run = uuid4(), uuid4()
    hour = datetime(2025, 8, 7, 8, tzinfo=UTC)
    cutoff = hour + timedelta(minutes=10)

    def event(minutes, kind, run_id):
        return AuditLog(
            action="access.check",
            created_at=hour + timedelta(minutes=minutes),
            details={"workflow_id": str(workflow_id), "inputs": {"missing": ["role:reader"]}},
            resource_type=kind,
            execution_id=run_id,
        )

    expired = event(9, "expired", uuid4())
    boundary = event(10, "policy", first_run)
    duplicate = event(60, "policy", first_run)
    independent = event(61, "file", second_run)
    unbound = event(62, "unbound", None)
    events = [expired, boundary, duplicate, independent, unbound]
    db_session.add_all(events)
    await db_session.commit()

    try:
        expected = {
            CheckedAction("policy", None, ("role:reader",)),
            CheckedAction("file", None, ("role:reader",)),
            CheckedAction("unbound", None, ("role:reader",)),
        }
        before, total = await _recorded_actions(db_session, workflow_id, cutoff)
        assert set(before) == expected
        assert total == 2
        next_hour = hour + timedelta(hours=1)
        assert await missing_hours(db_session, hour, next_hour, limit=1) == [next_hour]
        assert await build_hour(db_session, hour)
        assert await build_hour(db_session, next_hour)
        await db_session.commit()

        assert await missing_hours(db_session, hour, next_hour, limit=2) == []
        summarized, total = await _recorded_actions(db_session, workflow_id, cutoff)
        assert set(summarized) == expected
        assert total == 2

        await db_session.delete(independent)
        await db_session.commit()
        assert await missing_hours(db_session, hour, next_hour, limit=2) == [next_hour]
        remaining, total = await _recorded_actions(db_session, workflow_id, cutoff)
        assert set(remaining) == expected - {CheckedAction("file", None, ("role:reader",))}
        assert total == 1

        await prune_expired_hours(db_session, next_hour, limit=2)
        await db_session.commit()
        assert await missing_hours(db_session, hour, next_hour, limit=2) == [next_hour, hour]
        pruned, pruned_total = await _recorded_actions(db_session, workflow_id, cutoff)
        assert set(pruned) == set(remaining)
        assert pruned_total == total
    finally:
        await db_session.execute(delete(AuditLog).where(AuditLog.id.in_([event.id for event in events])))
        await db_session.commit()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_rollup_builder_does_not_publish_over_a_concurrent_late_write(async_session_factory):
    workflow_id = uuid4()
    hour = datetime(2025, 8, 9, 8, tzinfo=UTC)
    record = AuditLog(
        action="access.check",
        created_at=hour + timedelta(minutes=3),
        details={"workflow_id": str(workflow_id)},
        resource_type="policy",
        execution_id=uuid4(),
    )
    async with async_session_factory() as writer, async_session_factory() as builder:
        writer.add(record)
        await writer.flush()
        try:
            assert not await build_hour(builder, hour)
            await builder.rollback()
            await writer.commit()

            assert await build_hour(builder, hour)
            await builder.commit()
            assert await _recorded_actions(builder, workflow_id, hour) == (
                [CheckedAction("policy", None, ())], 1
            )
        finally:
            await builder.rollback()
            await writer.execute(delete(AuditLog).where(AuditLog.id == record.id))
            await writer.commit()
