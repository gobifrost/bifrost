"""Bounded daily logical-storage snapshots for Tables and managed Files."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import String, and_, case, delete, func, or_, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db_context
from src.models.orm.file_metadata import FileMetadata
from src.models.orm.solutions import Solution
from src.models.orm.tables import Document, Table
from src.models.orm.usage_metering import FileStorageDaily, TableStorageDaily

# Measuring a document reads all of its content, so one statement over every
# document outlasts any statement timeout once an instance holds a few gigabytes.
_DOCUMENTS_PER_PAGE = 10_000


async def _measure_documents(db: AsyncSession) -> tuple[Counter[UUID], Counter[UUID]]:
    """Count documents and logical bytes per table, one primary-key page at a time.

    The caller's transaction keeps the pages and their table scopes consistent.
    """
    counts: Counter[UUID] = Counter()
    sizes: Counter[UUID] = Counter()
    last: tuple[UUID, str] | None = None
    while True:
        page = select(
            Document.table_id,
            Document.id,
            func.octet_length(func.cast(Document.data, String)).label("bytes"),
        )
        if last is not None:
            page = page.where(tuple_(Document.table_id, Document.id) > last)
        rows = page.order_by(Document.table_id, Document.id).limit(_DOCUMENTS_PER_PAGE).subquery()
        measured = (
            await db.execute(
                select(
                    rows.c.table_id,
                    func.count().label("document_count"),
                    func.coalesce(func.sum(rows.c.bytes), 0).label("logical_bytes"),
                    func.max(rows.c.id).label("last_id"),
                )
                .group_by(rows.c.table_id)
                .order_by(rows.c.table_id)
            )
        ).all()
        for row in measured:
            counts[row.table_id] += row.document_count
            sizes[row.table_id] += int(row.logical_bytes)
        if sum(row.document_count for row in measured) < _DOCUMENTS_PER_PAGE:
            return counts, sizes
        last = (measured[-1].table_id, measured[-1].last_id)


async def refresh_usage_storage_daily() -> dict[str, int | str]:
    """Replace today's per-resource logical capacity snapshots in bounded SQL."""
    snapshot_date = datetime.now(timezone.utc).date()
    observed_at = datetime.now(timezone.utc)
    table_organization_id = case(
        (Table.solution_id.is_not(None), Solution.organization_id),
        else_=Table.organization_id,
    ).label("organization_id")
    file_organization_id = case(
        (FileMetadata.solution_id.is_not(None), Solution.organization_id),
        else_=FileMetadata.organization_id,
    ).label("organization_id")
    async with get_db_context() as db:
        # Keep totals and ownership from the same database snapshot across pages.
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        document_counts, document_bytes = await _measure_documents(db)
        await db.execute(
            delete(TableStorageDaily).where(
                TableStorageDaily.snapshot_date == snapshot_date
            )
        )
        await db.execute(
            delete(FileStorageDaily).where(
                FileStorageDaily.snapshot_date == snapshot_date
            )
        )
        tables = (
            await db.execute(
                select(
                    Table.id,
                    table_organization_id,
                    Table.solution_id,
                )
                .outerjoin(Solution, Solution.id == Table.solution_id)
                .where(
                    or_(
                        Table.solution_id.is_(None),
                        and_(
                            Solution.id.is_not(None),
                            or_(
                                Table.organization_id.is_(None),
                                Table.organization_id == Solution.organization_id,
                            ),
                        ),
                    )
                )
            )
        ).all()
        table_rows = [
            TableStorageDaily(
                snapshot_date=snapshot_date,
                table_id=row.id,
                organization_id=row.organization_id,
                solution_id=row.solution_id,
                document_count=document_counts[row.id],
                logical_bytes=document_bytes[row.id],
                observed_at=observed_at,
            )
            for row in tables
        ]
        if table_rows:
            db.add_all(table_rows)

        files = (
            await db.execute(
                select(
                    file_organization_id,
                    FileMetadata.solution_id,
                    FileMetadata.location,
                    func.count(FileMetadata.id).label("file_count"),
                    func.coalesce(func.sum(FileMetadata.size_bytes), 0).label(
                        "logical_bytes"
                    ),
                )
                .outerjoin(Solution, Solution.id == FileMetadata.solution_id)
                .where(
                    or_(
                        FileMetadata.solution_id.is_(None),
                        and_(
                            Solution.id.is_not(None),
                            or_(
                                FileMetadata.organization_id.is_(None),
                                FileMetadata.organization_id
                                == Solution.organization_id,
                            ),
                        ),
                    )
                )
                .group_by(
                    file_organization_id,
                    FileMetadata.solution_id,
                    FileMetadata.location,
                )
            )
        ).all()
        file_rows = [
            FileStorageDaily(
                snapshot_date=snapshot_date,
                organization_id=row.organization_id,
                solution_id=row.solution_id,
                location=row.location,
                file_count=row.file_count,
                logical_bytes=row.logical_bytes,
                observed_at=observed_at,
            )
            for row in files
        ]
        if file_rows:
            db.add_all(file_rows)
    return {
        "date": snapshot_date.isoformat(),
        "tables": len(table_rows),
        "files": len(file_rows),
    }
