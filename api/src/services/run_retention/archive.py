"""Verified, lease-fenced archival for finished workflow execution payloads.

Execution rows remain the authoritative metadata and authorization record.  A
payload archive only moves the potentially large JSON values from an eligible
finished row into a deterministic, organization/day scoped gzip JSONL segment.
The row is cleared only after the object was read back and verified, then the
catalog entry, locator, and clear occur in one lease-holding transaction.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, exists, func, null, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from src.config import get_settings
from src.core.database import get_db_context
from src.models.contracts.run_retention import RunRetentionSettings
from src.models.orm import Execution, PayloadArchiveSegment
from src.services.audit_retention.store import AuditArchiveStore
from src.services.platform_job_lease import hold_lease
from src.services.run_retention.deleter import FINISHED_WORKFLOW_STATUSES

SCHEMA = "workflow-payload.v1"
SCHEMA_VERSION = 1
PREFIX = "_execution-payloads/v1/"
BATCH_ROWS = 5_000
BATCH_BYTES = 64 * 1024 * 1024
EXPIRY_BATCH_SEGMENTS = 100


class PayloadArchiveError(Exception):
    """A payload archive object or catalog entry is invalid."""


class PayloadUnavailable(PayloadArchiveError):
    """A payload was archived but is not safely readable now."""


class PayloadChanged(PayloadArchiveError):
    """A selected payload changed before the archive transaction fenced it."""


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _uuid(value: UUID | None) -> str | None:
    return str(value) if value is not None else None


def _parse_uuid(value: str | None) -> UUID | None:
    return UUID(value) if value is not None else None


@dataclass(frozen=True)
class PayloadArchiveRow:
    """The four fields moved from one execution, plus its durable locator."""

    execution_id: UUID
    organization_id: UUID | None
    completed_at: datetime
    parameters: Any
    result: Any
    variables: Any
    execution_context: Any

    def to_line(self) -> dict[str, Any]:
        line = asdict(self)
        line["schema"] = SCHEMA
        line["execution_id"] = str(self.execution_id)
        line["organization_id"] = _uuid(self.organization_id)
        line["completed_at"] = _iso(self.completed_at)
        return line

    @classmethod
    def from_line(cls, line: dict[str, Any]) -> "PayloadArchiveRow":
        if not isinstance(line, dict):
            raise ValueError("payload archive line is not an object")
        if line.get("schema") != SCHEMA:
            raise ValueError(f"unsupported payload archive schema: {line.get('schema')!r}")
        return cls(
            execution_id=UUID(line["execution_id"]),
            organization_id=_parse_uuid(line["organization_id"]),
            completed_at=datetime.fromisoformat(line["completed_at"]),
            parameters=line["parameters"],
            result=line["result"],
            variables=line["variables"],
            execution_context=line["execution_context"],
        )


@dataclass(frozen=True)
class PayloadSegment:
    organization_id: UUID | None
    day: date
    rows: tuple[PayloadArchiveRow, ...]
    body: bytes
    sha256: str

    @property
    def key(self) -> str:
        return segment_key(self.organization_id, self.day, self.sha256)

    @property
    def execution_ids(self) -> tuple[UUID, ...]:
        return tuple(row.execution_id for row in self.rows)


def segment_key(organization_id: UUID | None, day: date, sha256: str) -> str:
    org = str(organization_id) if organization_id is not None else "global"
    return f"{PREFIX}org={org}/day={day.isoformat()}/{sha256}.jsonl.gz"


def encode_line(row: PayloadArchiveRow) -> bytes:
    return (json.dumps(row.to_line(), sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def line_size(row: PayloadArchiveRow) -> int:
    return len(encode_line(row))


def encode_rows(rows: Sequence[PayloadArchiveRow]) -> bytes:
    ordered = sorted(rows, key=lambda row: (row.completed_at, row.execution_id))
    return gzip.compress(b"".join(encode_line(row) for row in ordered), compresslevel=6, mtime=0)


def build_segments(rows: Sequence[PayloadArchiveRow]) -> list[PayloadSegment]:
    """Build deterministic organization/UTC-day segments from snapshot rows."""
    groups: dict[tuple[UUID | None, date], list[PayloadArchiveRow]] = {}
    for row in rows:
        groups.setdefault((row.organization_id, row.completed_at.astimezone(UTC).date()), []).append(row)
    segments: list[PayloadSegment] = []
    for (organization_id, day), members in sorted(groups.items(), key=lambda item: (item[0][1], str(item[0][0]))):
        ordered = tuple(sorted(members, key=lambda row: (row.completed_at, row.execution_id)))
        body = encode_rows(ordered)
        segments.append(
            PayloadSegment(
                organization_id=organization_id,
                day=day,
                rows=ordered,
                body=body,
                sha256=hashlib.sha256(body).hexdigest(),
            )
        )
    return segments


def verify_checksum(blob: bytes, sha256: str) -> None:
    if hashlib.sha256(blob).hexdigest() != sha256:
        raise PayloadArchiveError("stored object checksum does not match")


def decode_segment(blob: bytes) -> list[PayloadArchiveRow]:
    try:
        text = gzip.decompress(blob).decode()
        lines = text.split("\n")
        if not lines[-1]:
            lines.pop()
        if not lines:
            raise ValueError("payload archive segment is empty")
        return [PayloadArchiveRow.from_line(json.loads(line)) for line in lines]
    except (OSError, EOFError, UnicodeDecodeError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PayloadArchiveError(f"stored object is unreadable: {exc}") from exc


def verify_segment(
    blob: bytes,
    *,
    sha256: str,
    execution_ids: Sequence[UUID],
) -> list[PayloadArchiveRow]:
    verify_checksum(blob, sha256)
    rows = decode_segment(blob)
    if [row.execution_id for row in rows] != list(execution_ids):
        raise PayloadArchiveError("stored object execution ids do not match the expected segment")
    return rows


def _verify_catalog_segment(blob: bytes, segment: PayloadArchiveSegment) -> list[PayloadArchiveRow]:
    verify_checksum(blob, segment.sha256)
    rows = decode_segment(blob)
    if (
        len(rows) != segment.row_count
        or rows[0].execution_id != segment.first_execution_id
        or rows[-1].execution_id != segment.last_execution_id
        or rows[0].completed_at != segment.first_completed_at
        or rows[-1].completed_at != segment.last_completed_at
    ):
        raise PayloadArchiveError("stored object does not match its payload archive catalog entry")
    return rows


def _archive_eligible(
    *,
    cutoff: datetime,
    run_cutoff: datetime | None,
):
    predicates = (
        Execution.payload_archive_id.is_(None),
        Execution.completed_at.is_not(None),
        Execution.completed_at < cutoff,
        Execution.status.in_(FINISHED_WORKFLOW_STATUSES),
    )
    return (*predicates, *((Execution.completed_at >= run_cutoff,) if run_cutoff is not None else ()))


def _snapshot(execution: Execution) -> PayloadArchiveRow:
    if execution.completed_at is None:
        raise PayloadChanged(f"execution {execution.id} has no completion time")
    return PayloadArchiveRow(
        execution_id=execution.id,
        organization_id=execution.organization_id,
        completed_at=execution.completed_at,
        parameters=execution.parameters,
        result=execution.result,
        variables=execution.variables,
        execution_context=execution.execution_context,
    )


async def select_payload_batch(
    db: AsyncSession,
    *,
    cutoff: datetime,
    run_cutoff: datetime | None,
    limit: int = BATCH_ROWS,
    max_bytes: int = BATCH_BYTES,
) -> list[PayloadArchiveRow]:
    """Select one bounded organization/day segment, including one oversized row."""
    eligible = _archive_eligible(cutoff=cutoff, run_cutoff=run_cutoff)
    oldest = (
        await db.execute(
            select(Execution.organization_id, Execution.completed_at)
            .where(*eligible)
            .order_by(Execution.completed_at, Execution.id)
            .limit(1)
        )
    ).first()
    if oldest is None:
        return []

    organization_id, completed_at = oldest
    assert completed_at is not None
    start = completed_at.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    org_predicate = (
        Execution.organization_id.is_(None)
        if organization_id is None
        else Execution.organization_id == organization_id
    )
    statement = (
        select(Execution)
        .where(
            *eligible,
            org_predicate,
            Execution.completed_at >= start,
            Execution.completed_at < min(cutoff, start + timedelta(days=1)),
        )
        .order_by(Execution.completed_at, Execution.id)
        # Fetch one row at a time: a day can contain thousands of multi-MiB
        # JSON payloads, and the segment cap must protect process memory too.
        .execution_options(yield_per=1)
    )
    executions = await db.stream_scalars(statement)
    rows: list[PayloadArchiveRow] = []
    total = 0
    try:
        async for execution in executions:
            row = _snapshot(execution)
            size = line_size(row)
            if rows and total + size > max_bytes:
                break
            rows.append(row)
            total += size
            if len(rows) == limit:
                break
    finally:
        await executions.close()
    return rows


async def commit_segment(
    db: AsyncSession,
    segment: PayloadSegment,
    *,
    cutoff: datetime,
    run_cutoff: datetime | None,
    job_id: UUID,
    lease_token: UUID,
) -> None:
    """Fence, revalidate, catalog, point and clear one previously verified segment."""
    await hold_lease(db, job_id, lease_token)
    eligible = _archive_eligible(cutoff=cutoff, run_cutoff=run_cutoff)
    current = (
        await db.scalars(
            select(Execution)
            .where(Execution.id.in_(segment.execution_ids), *eligible)
            .order_by(Execution.completed_at, Execution.id)
            .with_for_update()
        )
    ).all()
    if len(current) != len(segment.rows) or [_snapshot(execution) for execution in current] != list(segment.rows):
        raise PayloadChanged(f"{segment.key}: selected workflow payloads changed before they could be cleared")

    segment_id = uuid4()
    first, last = segment.rows[0], segment.rows[-1]
    db.add(
        PayloadArchiveSegment(
            id=segment_id,
            organization_id=segment.organization_id,
            day=segment.day,
            object_key=segment.key,
            schema_version=SCHEMA_VERSION,
            row_count=len(segment.rows),
            byte_size=len(segment.body),
            sha256=segment.sha256,
            first_completed_at=first.completed_at,
            last_completed_at=last.completed_at,
            first_execution_id=first.execution_id,
            last_execution_id=last.execution_id,
            platform_job_id=job_id,
        )
    )
    cleared = await db.execute(
        update(Execution)
        .where(Execution.id.in_(segment.execution_ids), Execution.payload_archive_id.is_(None))
        .values(
            payload_archive_id=segment_id,
            parameters=null(),
            result=null(),
            variables=null(),
            execution_context=null(),
        )
    )
    if cleared.rowcount != len(segment.rows):
        raise PayloadChanged(f"{segment.key}: failed to clear every revalidated workflow payload")


async def archive_segment(
    store: AuditArchiveStore,
    segment: PayloadSegment,
    *,
    cutoff: datetime,
    run_cutoff: datetime | None,
    job_id: UUID,
    lease_token: UUID,
) -> None:
    """Upload/read-back verify then atomically catalog and clear one segment."""
    await store.put(segment.key, segment.body)
    verify_segment(await store.get(segment.key), sha256=segment.sha256, execution_ids=segment.execution_ids)
    async with get_db_context() as db:
        await commit_segment(
            db,
            segment,
            cutoff=cutoff,
            run_cutoff=run_cutoff,
            job_id=job_id,
            lease_token=lease_token,
        )


def _expiry_cutoff(settings: RunRetentionSettings, now: datetime) -> datetime | None:
    days = settings.days if settings.archive_follow_retention else settings.archive_days
    return now - timedelta(days=days) if days is not None else None


def _expired_segment_predicates(expiry: datetime):
    """Segments are removable only after every retained execution let go."""
    return (
        PayloadArchiveSegment.last_completed_at < expiry,
        ~exists(select(1).where(Execution.payload_archive_id == PayloadArchiveSegment.id)),
    )


async def expire_payload_segments(
    store: AuditArchiveStore,
    *,
    expiry: datetime,
    job_id: UUID,
    lease_token: UUID,
    limit: int = EXPIRY_BATCH_SEGMENTS,
) -> int:
    """Remove fully expired segment objects and catalog entries under the current lease."""
    expired = 0
    while True:
        async with get_db_context() as db:
            await hold_lease(db, job_id, lease_token)
            ids = (
                await db.scalars(
                    select(PayloadArchiveSegment.id)
                    .where(*_expired_segment_predicates(expiry))
                    .order_by(PayloadArchiveSegment.last_completed_at, PayloadArchiveSegment.id)
                    .limit(limit)
                )
            ).all()
            if not ids:
                return expired
            removed = (
                await db.execute(
                    delete(PayloadArchiveSegment)
                    # Recheck the no-live-pointer predicate in the deleting
                    # statement.  A page selection is only a candidate list;
                    # under READ COMMITTED another transaction could otherwise
                    # attach a retained execution before this destructive step.
                    .where(PayloadArchiveSegment.id.in_(ids), *_expired_segment_predicates(expiry))
                    .returning(PayloadArchiveSegment.object_key, PayloadArchiveSegment.row_count)
                )
            ).all()
            for key, _ in removed:
                await store.delete(key)
        expired += sum(row_count for _, row_count in removed)


async def plan_payload_archive(db: AsyncSession, settings: RunRetentionSettings) -> dict[str, int]:
    """Return the payload archive preview used by maintenance and dry runs."""
    now = datetime.now(UTC)
    payloads_to_archive = payload_bytes = archived_payloads_to_expire = 0
    if settings.payload_days is not None:
        cutoff = now - timedelta(days=settings.payload_days)
        run_cutoff = now - timedelta(days=settings.days) if settings.days is not None else None
        bytes_expression = (
            func.coalesce(func.pg_column_size(Execution.parameters), 0)
            + func.coalesce(func.pg_column_size(Execution.result), 0)
            + func.coalesce(func.pg_column_size(Execution.variables), 0)
            + func.coalesce(func.pg_column_size(Execution.execution_context), 0)
        )
        payloads_to_archive, payload_bytes = (
            await db.execute(select(func.count(), func.coalesce(func.sum(bytes_expression), 0)).where(
                *_archive_eligible(cutoff=cutoff, run_cutoff=run_cutoff)
            ))
        ).one()

    expiry = _expiry_cutoff(settings, now)
    if expiry is not None:
        archived_payloads_to_expire = int(
            await db.scalar(
                select(func.coalesce(func.sum(PayloadArchiveSegment.row_count), 0)).where(
                    *_expired_segment_predicates(expiry)
                )
            )
            or 0
        )
    return {
        "payloads_to_archive": int(payloads_to_archive),
        "payload_bytes": int(payload_bytes),
        "archived_payloads_to_expire": archived_payloads_to_expire,
    }


async def archive_payloads(
    context: Any,
    settings: RunRetentionSettings,
    *,
    dry_run: bool,
) -> dict[str, int | bool]:
    """Move eligible workflow payloads and expire old archived segments.

    A disabled move policy (``payload_days is None``) deliberately does not
    disable archive expiry.  That makes turning off new moves safe without
    silently retaining customer payloads longer than their configured window.
    """
    if dry_run:
        async with get_db_context() as db:
            return {"dry_run": True, **await plan_payload_archive(db, settings)}

    now = datetime.now(UTC)
    cutoff = now - timedelta(days=settings.payload_days) if settings.payload_days is not None else None
    run_cutoff = now - timedelta(days=settings.days) if settings.days is not None else None
    expiry = _expiry_cutoff(settings, now)
    if cutoff is None and expiry is None:
        return {"payloads_archived": 0, "payload_segments_archived": 0, "archived_payloads_expired": 0}

    async with get_db_context() as db:
        plan = await plan_payload_archive(db, settings)
    if plan["payloads_to_archive"] == 0 and plan["archived_payloads_to_expire"] == 0:
        return {"payloads_archived": 0, "payload_segments_archived": 0, "archived_payloads_expired": 0}

    store = AuditArchiveStore(get_settings())
    archived = segments = 0
    if cutoff is not None:
        while True:
            async with get_db_context() as db:
                rows = await select_payload_batch(db, cutoff=cutoff, run_cutoff=run_cutoff)
            if not rows:
                break
            # ``select_payload_batch`` yields one group, but this stays robust
            # for direct callers and preserves the format helper's contract.
            for segment in build_segments(rows):
                await archive_segment(
                    store,
                    segment,
                    cutoff=cutoff,
                    run_cutoff=run_cutoff,
                    job_id=context.job_id,
                    lease_token=context.lease_token,
                )
                archived += len(segment.rows)
                segments += 1
                await context.report("Archived workflow payloads", current=archived)

    expired = 0
    if expiry is not None:
        expired = await expire_payload_segments(
            store,
            expiry=expiry,
            job_id=context.job_id,
            lease_token=context.lease_token,
        )
    return {
        "payloads_archived": archived,
        "payload_segments_archived": segments,
        "archived_payloads_expired": expired,
    }


async def _load_segment(segment_id: UUID) -> PayloadArchiveSegment:
    async with get_db_context() as db:
        segment = await db.get(PayloadArchiveSegment, segment_id)
    if segment is None:
        raise PayloadUnavailable("payload archive catalog entry no longer exists")
    return segment


async def hydrate_payload(execution: Execution) -> None:
    """Restore one archived execution's payload onto an ORM instance without flushing it."""
    if execution.payload_archive_id is None:
        return
    segment = await _load_segment(execution.payload_archive_id)
    if segment.organization_id != execution.organization_id:
        raise PayloadUnavailable("payload archive organization does not match its execution")
    try:
        rows = _verify_catalog_segment(
            await AuditArchiveStore(get_settings()).get(segment.object_key), segment
        )
    except Exception as exc:
        raise PayloadUnavailable("payload archive object is unavailable or corrupted") from exc
    row = next((candidate for candidate in rows if candidate.execution_id == execution.id), None)
    if row is None or row.organization_id != execution.organization_id:
        raise PayloadUnavailable("payload archive does not contain this execution")
    # This is a read-through cache only.  ``set_committed_value`` restores the
    # mapped values for serialization while ensuring a later session flush can
    # never write the archived payload back into Postgres.
    set_committed_value(execution, "parameters", row.parameters)
    set_committed_value(execution, "result", row.result)
    set_committed_value(execution, "variables", row.variables)
    set_committed_value(execution, "execution_context", row.execution_context)


async def iter_archived_payloads(start: date, end: date) -> AsyncIterator[dict[str, Any]]:
    """Yield verified archived payload rows in inclusive UTC completion-date order."""
    if end < start:
        raise ValueError("end date must not precede start date")
    async with get_db_context() as db:
        from src.services.run_retention.settings import RunRetentionSettingsService

        settings = await RunRetentionSettingsService(db).get_settings()
        expiry = _expiry_cutoff(settings, datetime.now(UTC))
        segments = (
            await db.scalars(
                select(PayloadArchiveSegment)
                .where(PayloadArchiveSegment.day >= start, PayloadArchiveSegment.day <= end)
                .order_by(
                    PayloadArchiveSegment.day,
                    PayloadArchiveSegment.organization_id,
                    PayloadArchiveSegment.first_completed_at,
                )
            )
        ).all()
    # An empty export remains valid when storage is deliberately disabled.
    # Do not initialize the provider unless there is an object to read.
    if not segments:
        return
    try:
        store = AuditArchiveStore(get_settings())
    except Exception as exc:
        raise PayloadUnavailable("payload archive storage is unavailable") from exc
    for segment in segments:
        try:
            rows = _verify_catalog_segment(await store.get(segment.object_key), segment)
        except Exception as exc:
            raise PayloadUnavailable(f"payload archive {segment.id} is unavailable or corrupted") from exc
        for row in rows:
            if (
                start <= row.completed_at.astimezone(UTC).date() <= end
                and (expiry is None or row.completed_at >= expiry)
            ):
                yield row.to_line()
