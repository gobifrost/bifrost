"""Pure payload-archive format and hydration contracts."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from importlib import import_module
from uuid import UUID

import pytest

from src.services.run_retention.archive import (
    PayloadArchiveError,
    PayloadArchiveRow,
    PayloadUnavailable,
    build_segments,
    hydrate_payload,
    verify_segment,
)


ORG = UUID(int=100)


def _row(
    number: int,
    *,
    org: UUID | None = ORG,
    completed_at: datetime | None = None,
) -> PayloadArchiveRow:
    return PayloadArchiveRow(
        execution_id=UUID(int=number),
        organization_id=org,
        completed_at=completed_at or datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        parameters={"input": number},
        result={"output": number},
        variables={"variable": number},
        execution_context={"context": number},
    )


def test_segment_is_deterministic_and_verifies_payload_identity() -> None:
    first, second = build_segments([_row(2), _row(1)]), build_segments([_row(1), _row(2)])

    assert [segment.body for segment in first] == [segment.body for segment in second]
    segment = first[0]
    assert segment.key.startswith(f"_execution-payloads/v1/org={ORG}/day=2026-01-02/")
    assert segment.execution_ids == (UUID(int=1), UUID(int=2))
    assert verify_segment(
        segment.body,
        sha256=segment.sha256,
        execution_ids=segment.execution_ids,
    ) == list(segment.rows)


def test_segments_split_on_utc_day_and_payloads_round_trip_nulls() -> None:
    est = timezone(timedelta(hours=-5))
    full = _row(1, completed_at=datetime(2026, 1, 2, 23, 30, tzinfo=est))
    nulls = PayloadArchiveRow(
        execution_id=UUID(int=2),
        organization_id=None,
        completed_at=datetime(2026, 1, 3, 4, 30, tzinfo=UTC),
        parameters=None,
        result=None,
        variables=None,
        execution_context=None,
    )

    segments = build_segments([full, nulls])

    assert {(segment.organization_id, segment.day) for segment in segments} == {
        (ORG, date(2026, 1, 3)),
        (None, date(2026, 1, 3)),
    }
    restored = [
        row
        for segment in segments
        for row in verify_segment(segment.body, sha256=segment.sha256, execution_ids=segment.execution_ids)
    ]
    assert {row.execution_id for row in restored} == {full.execution_id, nulls.execution_id}
    assert next(row for row in restored if row.execution_id == nulls.execution_id) == nulls


def test_verify_rejects_tampered_payload_segment() -> None:
    segment = build_segments([_row(1)])[0]
    corrupted = bytearray(segment.body)
    corrupted[-1] ^= 0xFF

    with pytest.raises(PayloadArchiveError):
        verify_segment(
            bytes(corrupted),
            sha256=segment.sha256,
            execution_ids=segment.execution_ids,
        )


@pytest.mark.asyncio
async def test_hydration_translates_storage_provider_failure_to_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.models.orm import Execution, PayloadArchiveSegment

    archive_module = import_module("src.services.run_retention.archive")

    row = _row(1)
    segment = build_segments([row])[0]
    archive = PayloadArchiveSegment(
        id=UUID(int=200),
        organization_id=row.organization_id,
        day=segment.day,
        object_key=segment.key,
        schema_version=1,
        row_count=1,
        byte_size=len(segment.body),
        sha256=segment.sha256,
        first_completed_at=row.completed_at,
        last_completed_at=row.completed_at,
        first_execution_id=row.execution_id,
        last_execution_id=row.execution_id,
    )
    execution = Execution(
        id=row.execution_id,
        organization_id=row.organization_id,
        payload_archive_id=archive.id,
        workflow_name="archive-test",
        executed_by_name="Archive Test",
    )

    class UnavailableStore:
        async def get(self, key: str) -> bytes:
            raise RuntimeError(f"provider unavailable for {key}")

    async def load_segment(segment_id: UUID) -> PayloadArchiveSegment:
        assert segment_id == archive.id
        return archive

    monkeypatch.setattr(archive_module, "_load_segment", load_segment)
    monkeypatch.setattr(archive_module, "AuditArchiveStore", lambda settings: UnavailableStore())

    with pytest.raises(PayloadUnavailable):
        await hydrate_payload(execution)


@pytest.mark.asyncio
async def test_hydration_translates_disabled_archive_storage_to_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.models.orm import Execution, PayloadArchiveSegment
    from src.services.audit_retention.store import ArchiveStorageUnavailable

    archive_module = import_module("src.services.run_retention.archive")
    row = _row(2)
    segment = build_segments([row])[0]
    archive = PayloadArchiveSegment(
        id=UUID(int=201),
        organization_id=row.organization_id,
        day=segment.day,
        object_key=segment.key,
        schema_version=1,
        row_count=1,
        byte_size=len(segment.body),
        sha256=segment.sha256,
        first_completed_at=row.completed_at,
        last_completed_at=row.completed_at,
        first_execution_id=row.execution_id,
        last_execution_id=row.execution_id,
    )
    execution = Execution(
        id=row.execution_id,
        organization_id=row.organization_id,
        payload_archive_id=archive.id,
        workflow_name="archive-test",
        executed_by_name="Archive Test",
    )

    async def load_segment(segment_id: UUID) -> PayloadArchiveSegment:
        assert segment_id == archive.id
        return archive

    def unavailable_store(settings):
        raise ArchiveStorageUnavailable("object storage is not configured")

    monkeypatch.setattr(archive_module, "_load_segment", load_segment)
    monkeypatch.setattr(archive_module, "AuditArchiveStore", unavailable_store)

    with pytest.raises(PayloadUnavailable):
        await hydrate_payload(execution)
