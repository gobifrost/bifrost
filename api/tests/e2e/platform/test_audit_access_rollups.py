"""The optimization must read exactly the currently retained audit evidence."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, text

from src.models.orm.audit import AuditLog
from src.services.audit_access_rollups import _BUILD_HOUR, build_hour, missing_hours, prune_expired_hours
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


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_a_batch_delete_invalidates_each_summarized_hour_it_touches(db_session):
    workflow_id = str(uuid4())
    first = datetime(2025, 8, 11, 8, tzinfo=UTC)
    hours = [first + timedelta(hours=offset) for offset in range(3)]
    records = [
        AuditLog(
            action="access.check",
            created_at=hour + timedelta(minutes=minute),
            details={"workflow_id": workflow_id},
            resource_type="policy",
            execution_id=uuid4(),
        )
        for hour in hours
        for minute in (5, 35)
    ]
    db_session.add_all(records)
    await db_session.commit()
    try:
        for hour in hours:
            assert await build_hour(db_session, hour)
        await db_session.commit()
        assert await missing_hours(db_session, first, hours[-1], limit=3) == []

        # One statement removes an entry from each of the first two hours.
        await db_session.execute(delete(AuditLog).where(AuditLog.id.in_([records[0].id, records[2].id])))
        await db_session.commit()
        assert await missing_hours(db_session, first, hours[-1], limit=3) == [hours[1], hours[0]]
    finally:
        await db_session.execute(delete(AuditLog).where(AuditLog.id.in_([record.id for record in records])))
        await db_session.commit()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_the_builder_waits_for_an_uncommitted_delete(async_session_factory):
    hour = datetime(2025, 8, 12, 8, tzinfo=UTC)
    record = AuditLog(
        action="access.check",
        created_at=hour + timedelta(minutes=3),
        details={"workflow_id": str(uuid4())},
        resource_type="policy",
        execution_id=uuid4(),
    )
    async with async_session_factory() as writer, async_session_factory() as builder:
        writer.add(record)
        await writer.commit()
        try:
            await writer.execute(delete(AuditLog).where(AuditLog.id == record.id))
            assert not await build_hour(builder, hour)
            await builder.rollback()
            await writer.commit()

            assert await build_hour(builder, hour)
            await builder.commit()
        finally:
            await builder.rollback()
            await writer.execute(delete(AuditLog).where(AuditLog.id == record.id))
            await writer.commit()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_building_an_hour_scans_the_log_by_time_not_by_workflow(db_session):
    # The index by workflow holds no range for one hour, so every hour built
    # through it reads entries for the whole retention period.
    await db_session.execute(text("SET LOCAL enable_seqscan = off"))
    await db_session.execute(text("SET LOCAL enable_bitmapscan = off"))
    plan = "\n".join(
        await db_session.scalars(
            text(f"EXPLAIN {_BUILD_HOUR.text}"), {"hour_start": datetime(2025, 8, 13, 8, tzinfo=UTC)}
        )
    )
    await db_session.rollback()
    assert "ix_audit_logs_workflow_timeline" not in plan
    assert "created_at >=" in plan


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_permission_evidence_survives_rebuild_and_outcome_changes(db_session):
    from shared.workflow_conversion_access import recorded_permission_requirements
    from src.models.orm.audit import AuditAccessRollup, AuditAccessRollupHour
    from src.services.audit_access_rollups import recorded_permission_evidence

    workflow_id = uuid4()
    hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=2)
    later_hour = hour + timedelta(hours=1)

    def event(when, permission):
        return AuditLog(
            action="access.check",
            created_at=when,
            details={
                "workflow_id": str(workflow_id),
                "enforced": True,
                "inputs": {"permission": permission},
                "trace": {"steps": [
                    {"key": "permission", "status": "passed", "facts": {}},
                    {
                        "key": "privileged_target", "status": "passed",
                        "facts": {"permission": "privilegedaccess.readwrite"},
                    },
                ]},
            },
        )

    expired = event(hour, "users.impersonate")
    retained = event(later_hour, "executions.read.all")
    db_session.add_all([expired, retained])
    await db_session.flush()
    assert await build_hour(db_session, hour)
    db_session.add(AuditAccessRollupHour(hour_start=later_hour))
    await db_session.flush()
    db_session.add(AuditAccessRollup(
        hour_start=later_hour,
        workflow_id=str(workflow_id),
        actions=[],
        execution_ids=[],
    ))
    await db_session.flush()

    cutoff = hour + timedelta(minutes=1)
    expected = {"executions.read.all", "privilegedaccess.readwrite"}
    assert await missing_hours(db_session, hour, later_hour, limit=1) == [later_hour]
    assert set(await recorded_permission_evidence(db_session, workflow_id, cutoff)) == expected

    assert await build_hour(db_session, later_hour)
    assert set(await recorded_permission_evidence(db_session, workflow_id, cutoff)) == expected
    assert await recorded_permission_requirements(db_session, workflow_id, window_days=30) == [
        "executions.read.all", "privilegedaccess.readwrite", "users.impersonate",
    ]

    retained.outcome = "failure"
    await db_session.flush()
    assert await recorded_permission_evidence(db_session, workflow_id, cutoff) == []
