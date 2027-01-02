"""Real-Postgres checks for bounded logical storage snapshots."""

from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from src.models.orm.file_metadata import FileMetadata
from src.models.orm.organizations import Organization
from src.models.orm.solutions import Solution
from src.models.orm.tables import Document, Table
from src.models.orm.usage_metering import FileStorageDaily, TableStorageDaily


class _DbContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return False


@pytest.mark.asyncio
async def test_snapshot_keeps_table_and_file_scopes_separate(db_session):
    from src.jobs.schedulers.usage_storage_snapshot import refresh_usage_storage_daily

    org_one, org_two = uuid4(), uuid4()
    solution_id = uuid4()
    table_one = Table(id=uuid4(), name="same-name", organization_id=org_one)
    table_two = Table(id=uuid4(), name="same-name-other-org", organization_id=org_two)
    solution_table = Table(
        id=uuid4(), name="solution-table", organization_id=None, solution_id=solution_id
    )
    db_session.add_all(
        [
            Organization(id=org_one, name="Org one", created_by="test"),
            Organization(id=org_two, name="Org two", created_by="test"),
            Solution(
                id=solution_id,
                slug="solution-one",
                name="Solution one",
                organization_id=org_one,
            ),
        ]
    )
    await db_session.flush()
    db_session.add_all(
        [
            table_one,
            table_two,
            solution_table,
            Document(table_id=table_one.id, id="one", data={"body": "abc"}),
            Document(table_id=table_two.id, id="one", data={"body": "defgh"}),
            Document(table_id=solution_table.id, id="one", data={"body": "solution"}),
            FileMetadata(
                organization_id=org_one,
                location="uploads",
                path="one.txt",
                s3_key="one",
                size_bytes=3,
            ),
            FileMetadata(
                organization_id=org_two,
                location="uploads",
                path="one.txt",
                s3_key="two",
                size_bytes=5,
            ),
            FileMetadata(
                organization_id=None,
                solution_id=solution_id,
                location="uploads",
                path="solution.txt",
                s3_key="solution",
                size_bytes=7,
            ),
            FileMetadata(
                organization_id=org_one,
                solution_id=solution_id,
                location="uploads",
                path="second.txt",
                s3_key="second",
                size_bytes=4,
            ),
        ]
    )
    await db_session.commit()

    with patch(
        "src.jobs.schedulers.usage_storage_snapshot.get_db_context",
        return_value=_DbContext(db_session),
    ):
        result = await refresh_usage_storage_daily()

    assert result["tables"] == 3
    assert result["files"] == 3
    tables = (await db_session.execute(select(TableStorageDaily))).scalars().all()
    assert {row.organization_id for row in tables} == {org_one, org_two}
    assert all(row.document_count == 1 and row.logical_bytes > 0 for row in tables)
    assert (
        next(row for row in tables if row.solution_id == solution_id).organization_id
        == org_one
    )
    files = (await db_session.execute(select(FileStorageDaily))).scalars().all()
    assert {(row.organization_id, row.logical_bytes) for row in files} == {
        (org_one, 3),
        (org_two, 5),
        (org_one, 11),
    }
    assert (
        next(row for row in files if row.solution_id == solution_id).organization_id
        == org_one
    )


@pytest.mark.asyncio
async def test_snapshot_measures_documents_across_pages(db_session, monkeypatch):
    from src.jobs.schedulers import usage_storage_snapshot

    org_id = uuid4()
    db_session.add(Organization(id=org_id, name="Paged org", created_by="test"))
    await db_session.flush()
    first, second, empty = (
        Table(id=uuid4(), name=name, organization_id=org_id) for name in ("first", "second", "empty")
    )
    # Ids whose order depends on the collation, and the same ids in both tables,
    # so a page can end inside a table or exactly at its last document.
    documents = {
        first.id: ["a", "B", "_c", "10", "9"],
        second.id: ["a", "B", "z"],
    }
    db_session.add_all([first, second, empty])
    db_session.add_all(
        Document(table_id=table_id, id=doc_id, data={"body": "x" * index})
        for table_id, ids in documents.items()
        for index, doc_id in enumerate(ids)
    )
    await db_session.commit()

    async def snapshot(per_page: int) -> dict:
        monkeypatch.setattr(usage_storage_snapshot, "_DOCUMENTS_PER_PAGE", per_page)
        with patch.object(
            usage_storage_snapshot, "get_db_context", return_value=_DbContext(db_session)
        ):
            await usage_storage_snapshot.refresh_usage_storage_daily()
        await db_session.commit()
        mine = select(TableStorageDaily).where(TableStorageDaily.organization_id == org_id)
        rows = (await db_session.execute(mine)).scalars().all()
        values = {row.table_id: (row.document_count, row.logical_bytes) for row in rows}
        await db_session.commit()
        return values

    whole = await snapshot(1_000)
    assert {table_id: count for table_id, (count, _) in whole.items()} == {
        first.id: 5,
        second.id: 3,
        empty.id: 0,
    }
    # {"body": ""} is 12 bytes as text, plus one for each character of the body.
    assert whole[first.id][1] == 5 * 12 + 10
    assert whole[second.id][1] == 3 * 12 + 3
    for per_page in (1, 2, 3, 8):
        assert await snapshot(per_page) == whole


@pytest.mark.asyncio
async def test_snapshot_keeps_measured_scope_if_table_moves(
    db_session, async_session_factory, monkeypatch
):
    from src.jobs.schedulers import usage_storage_snapshot

    source_id, destination_id = uuid4(), uuid4()
    db_session.add_all(
        [
            Organization(id=source_id, name="Source organization", created_by="test"),
            Organization(id=destination_id, name="Destination organization", created_by="test"),
        ]
    )
    await db_session.flush()
    table = Table(id=uuid4(), name="Moving table", organization_id=source_id)
    db_session.add_all(
        [
            table,
            Document(table_id=table.id, id="document", data={"body": "abc"}),
        ]
    )
    await db_session.commit()

    measure_documents = usage_storage_snapshot._measure_documents

    async def measure_then_move(db):
        totals = await measure_documents(db)
        async with async_session_factory.begin() as mover:
            await mover.execute(
                update(Table).where(Table.id == table.id).values(organization_id=destination_id)
            )
        return totals

    monkeypatch.setattr(usage_storage_snapshot, "_measure_documents", measure_then_move)
    await usage_storage_snapshot.refresh_usage_storage_daily()

    snapshot = select(TableStorageDaily).where(TableStorageDaily.table_id == table.id)
    row = (await db_session.execute(snapshot)).scalar_one()
    assert (row.organization_id, row.document_count, row.logical_bytes) == (source_id, 1, 15)
