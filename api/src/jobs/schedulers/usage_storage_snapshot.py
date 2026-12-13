"""Bounded daily logical-storage snapshots for Tables and managed Files."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import String, and_, case, delete, func, or_, select

from src.core.database import get_db_context
from src.models.orm.file_metadata import FileMetadata
from src.models.orm.solutions import Solution
from src.models.orm.tables import Document, Table
from src.models.orm.usage_metering import FileStorageDaily, TableStorageDaily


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
                    func.count(Document.id).label("document_count"),
                    func.coalesce(
                        func.sum(func.octet_length(func.cast(Document.data, String))), 0
                    ).label("logical_bytes"),
                )
                .outerjoin(Solution, Solution.id == Table.solution_id)
                .outerjoin(Document, Document.table_id == Table.id)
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
                .group_by(
                    Table.id,
                    Table.organization_id,
                    Table.solution_id,
                    Solution.organization_id,
                )
            )
        ).all()
        table_rows = [
            TableStorageDaily(
                snapshot_date=snapshot_date,
                table_id=row.id,
                organization_id=row.organization_id,
                solution_id=row.solution_id,
                document_count=row.document_count,
                logical_bytes=row.logical_bytes,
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
                    FileMetadata.organization_id,
                    FileMetadata.solution_id,
                    FileMetadata.location,
                    Solution.organization_id,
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
