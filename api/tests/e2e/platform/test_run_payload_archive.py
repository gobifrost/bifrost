"""Verified workflow-payload archive safeguards against real Postgres and storage."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_settings
from src.models.contracts.run_retention import RunRetentionSettings
from src.models.enums import ExecutionStatus
from src.models.orm import Execution, Organization, PayloadArchiveSegment, PlatformJob
from src.services.audit_retention.store import AuditArchiveStore
from src.services.platform_job_lease import LeaseLost
from src.services.run_retention.archive import (
    PayloadUnavailable,
    archive_payloads,
    archive_segment,
    build_segments,
    expire_payload_segments,
    hydrate_payload,
    iter_archived_payloads,
    select_payload_batch,
)
from src.services.run_retention.settings import RunRetentionSettingsService

pytestmark = pytest.mark.e2e

CUTOFF = datetime(2002, 1, 1, tzinfo=UTC)


@dataclass
class SeededPayload:
    organization_id: UUID
    execution_id: UUID


@pytest_asyncio.fixture
async def store() -> AuditArchiveStore:
    return AuditArchiveStore(get_settings())


@pytest_asyncio.fixture
async def payload(db_session: AsyncSession, store: AuditArchiveStore):
    org = Organization(id=uuid4(), name=f"Payload Archive {uuid4().hex[:8]}", created_by="test")
    execution = Execution(
        id=uuid4(),
        organization_id=org.id,
        workflow_name="payload-archive-test",
        executed_by_name="Payload Archive Test",
        status=ExecutionStatus.SUCCESS,
        completed_at=datetime(2001, 1, 1, 12, tzinfo=UTC),
        parameters={"input": "keep"},
        result={"output": "keep"},
        variables={"variable": "keep"},
        execution_context={"context": "keep"},
    )
    db_session.add_all([org, execution])
    await db_session.commit()
    seeded = SeededPayload(org.id, execution.id)
    db_session.expunge_all()
    yield seeded

    await db_session.rollback()
    segments = list(
        (await db_session.scalars(
            select(PayloadArchiveSegment).where(PayloadArchiveSegment.organization_id == seeded.organization_id)
        )).all()
    )
    await db_session.execute(delete(Execution).where(Execution.id == seeded.execution_id))
    await db_session.execute(delete(PayloadArchiveSegment).where(PayloadArchiveSegment.id.in_([s.id for s in segments])))
    await db_session.execute(delete(Organization).where(Organization.id == seeded.organization_id))
    await db_session.commit()
    for segment in segments:
        await store.delete(segment.object_key)


@pytest_asyncio.fixture
async def lease(db_session: AsyncSession):
    now = datetime.now(UTC)
    job = PlatformJob(
        id=uuid4(), job_type="run.retention", payload_version=1, payload={}, priority=100,
        requested_by_user_id=str(uuid4()), requested_by_email="archive@example.com",
        requested_by_name="Archive Test", title="Archive payloads", status="running", phase="Archiving",
        progress_percent=0, max_attempts=3, timeout_seconds=3600, execution_backend="local",
        memory_required_bytes=256 * 1024 * 1024, retry_on_runner_loss=True, attempt=1,
        lease_owner="test-payload-archive", lease_token=uuid4(), heartbeat_at=now,
        lease_expires_at=now + timedelta(hours=1),
    )
    db_session.add(job)
    await db_session.commit()
    job_id = job.id
    yield SimpleNamespace(job_id=job_id, lease_token=job.lease_token)
    await db_session.rollback()
    await db_session.execute(delete(PlatformJob).where(PlatformJob.id == job_id))
    await db_session.commit()


async def _archive_one(db: AsyncSession, store: AuditArchiveStore, lease):
    rows = await select_payload_batch(db, cutoff=CUTOFF, run_cutoff=None)
    assert len(rows) == 1
    segment = build_segments(rows)[0]
    await db.commit()
    await archive_segment(
        store, segment, cutoff=CUTOFF, run_cutoff=None, job_id=lease.job_id, lease_token=lease.lease_token
    )
    return rows[0], segment


@pytest.mark.asyncio
async def test_tampered_archive_hydration_is_explicitly_unavailable(db_session, payload, store, lease):
    row, segment = await _archive_one(db_session, store, lease)
    await store.put(segment.key, b"tampered")
    execution = await db_session.get(Execution, row.execution_id)
    assert execution is not None

    with pytest.raises(PayloadUnavailable):
        await hydrate_payload(execution)


@pytest.mark.asyncio
async def test_stale_lease_cannot_clear_payload_or_catalog(db_session, payload, store, lease):
    rows = await select_payload_batch(db_session, cutoff=CUTOFF, run_cutoff=None)
    segment = build_segments(rows)[0]
    await db_session.execute(update(PlatformJob).where(PlatformJob.id == lease.job_id).values(lease_token=uuid4()))
    await db_session.commit()

    with pytest.raises(LeaseLost):
        await archive_segment(
            store, segment, cutoff=CUTOFF, run_cutoff=None, job_id=lease.job_id, lease_token=lease.lease_token
        )

    execution = await db_session.get(Execution, payload.execution_id)
    assert execution is not None and execution.parameters == {"input": "keep"}
    assert await db_session.scalar(select(PayloadArchiveSegment.id).where(PayloadArchiveSegment.object_key == segment.key)) is None
    # A stale runner can have completed the idempotent upload before its lease
    # fence rejects the catalog mutation.  Clean up that intentionally
    # uncatalogued test object explicitly.
    await store.delete(segment.key)


@pytest.mark.asyncio
async def test_expiry_keeps_live_pointer_then_removes_orphan(db_session, payload, store, lease):
    row, segment = await _archive_one(db_session, store, lease)

    assert await expire_payload_segments(
        store, expiry=CUTOFF, job_id=lease.job_id, lease_token=lease.lease_token
    ) == 0
    assert await db_session.scalar(select(PayloadArchiveSegment.id).where(PayloadArchiveSegment.object_key == segment.key))

    await db_session.execute(delete(Execution).where(Execution.id == row.execution_id))
    await db_session.commit()
    assert await expire_payload_segments(
        store, expiry=CUTOFF, job_id=lease.job_id, lease_token=lease.lease_token
    ) == 1
    assert await db_session.scalar(select(PayloadArchiveSegment.id).where(PayloadArchiveSegment.object_key == segment.key)) is None
    with pytest.raises(FileNotFoundError):
        await store.get(segment.key)


@pytest.mark.asyncio
async def test_disabled_moves_still_expire_orphans_and_deleted_run_exports(db_session, payload, store, lease):
    row, segment = await _archive_one(db_session, store, lease)
    await db_session.execute(delete(Execution).where(Execution.id == row.execution_id))
    await db_session.commit()

    service = RunRetentionSettingsService(db_session)
    original = await service.get_settings()
    try:
        await service.update_settings(
            RunRetentionSettings(days=30, payload_days=None, archive_follow_retention=False, archive_days=None),
            updated_by="archive-test",
        )
        await db_session.commit()
        exported = [entry async for entry in iter_archived_payloads(segment.day, segment.day)]
        assert [entry["execution_id"] for entry in exported] == [str(row.execution_id)]

        result = await archive_payloads(
            lease,
            RunRetentionSettings(days=30, payload_days=None, archive_follow_retention=True, archive_days=None),
            dry_run=False,
        )
        assert result["payloads_archived"] == 0
        assert result["archived_payloads_expired"] == 1
        assert await db_session.scalar(select(PayloadArchiveSegment.id).where(PayloadArchiveSegment.object_key == segment.key)) is None
    finally:
        await service.update_settings(original, updated_by="archive-test")
        await db_session.commit()
