"""Replay real bound statements to verify selective JSONB plans and ordered pages."""

from uuid import uuid4

import pytest
from sqlalchemy import event, literal, text, true
from sqlalchemy.ext.asyncio import AsyncSession

from shared import table_documents
from shared.table_documents import DocumentRepository
from src.models.contracts.tables import DocumentQuery
from src.models.orm.tables import Document, Table
from tests.performance.test_table_document_id_pagination import _index_scan_nodes, _shared_blocks


@pytest.mark.asyncio
@pytest.mark.slow
async def test_string_equality_plan_depends_on_observed_value_frequency(
    db_session: AsyncSession, monkeypatch,
):
    table = Table(id=uuid4(), name=f"lookup-{uuid4()}", created_by="test@example.com")
    # Every table shares ``documents``. Other tables' rows make PostgreSQL
    # underestimate this table's ID range, whichever tests ran before this one.
    neighbor = Table(id=uuid4(), name=f"neighbor-{uuid4()}", created_by="test@example.com")
    db_session.add_all([table, neighbor])
    await db_session.flush()
    await db_session.execute(text("""
        INSERT INTO documents (table_id, id, data)
        SELECT :table_id, 'a-' || lpad(n::text, 6, '0'), '{}' FROM generate_series(1, 600000) AS n
    """), {"table_id": neighbor.id})
    common, rare = str(uuid4()), str(uuid4())
    await db_session.execute(text("""
        INSERT INTO documents (table_id, id, data)
        SELECT :table_id, 'doc-' || lpad(n::text, 6, '0'),
            jsonb_build_object('org', CASE
                WHEN n % 5000 = 0 THEN CAST(:rare AS text)
                WHEN n % 5 < 3 THEN CAST(:common AS text)
                ELSE md5(n::text) END,
                'visible', n % 10000 = 0)
        FROM generate_series(1, 150000) AS n ORDER BY md5(n::text)
    """), {"table_id": table.id, "rare": rare, "common": common})
    await db_session.execute(text("ANALYZE documents"))
    repo = DocumentRepository(db_session, table)
    connection = await db_session.connection()
    captured = []
    planner = "SET LOCAL enable_sort TO DEFAULT"
    # Model a slow scan and a fast indexed count independently of host speed.
    clock = 0.0
    monkeypatch.setattr(table_documents, "monotonic", lambda: clock)

    def capture(conn, cursor, statement, parameters, context, executemany):
        nonlocal clock, planner
        if statement.startswith("SET LOCAL enable_sort"):
            planner = statement
        if statement.startswith("SELECT"):
            captured.append((statement, parameters, planner))
            clock += 0.001 if "@>" in statement else 1.0

    async def explain(read):
        sql, params, setting = read
        await connection.exec_driver_sql(setting)
        result = await connection.exec_driver_sql(
            "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params,
        )
        plan = result.scalar_one()[0]["Plan"]
        await connection.exec_driver_sql("SET LOCAL enable_sort TO DEFAULT")
        return plan

    event.listen(connection.sync_connection, "before_cursor_execute", capture)
    try:
        # On a scattered heap, forcing ID order for a cold, rare value
        # can visit nearly one block per row. Keep the original plan.
        rare_page, total = await repo.query(DocumentQuery(
            where={"org": rare}, document_id_prefix="doc-", skip_count=True, limit=50,
        ))
        assert total == -1 and len(rare_page) == 30
        cold_page = captured.pop()
        assert cold_page[2] == "SET LOCAL enable_sort TO DEFAULT"
        assert "@>" not in cold_page[0]
        # Other tables can change the default plan. Compare against the
        # original query on this same heap and ANALYZE sample.
        baseline = await db_session.execute(text("""
            EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)
            SELECT documents.* FROM documents
            WHERE table_id = :table_id AND id COLLATE "C" >= 'doc-'
              AND id COLLATE "C" LIKE 'doc-%' ESCAPE '/'
              AND data ->> 'org' = :rare
            ORDER BY id COLLATE "C" LIMIT 50
        """), {"table_id": table.id, "rare": rare})
        original_plan = baseline.scalar_one()[0]["Plan"]
        rare_plan = await explain(cold_page)
        assert _shared_blocks(rare_plan) <= _shared_blocks(original_plan)

        query = DocumentQuery(where={"org": rare}, limit=50)
        first, total = await repo.query(query, extra_where=literal(True))
        assert total == len(first) == 30
        cold_count, first_page = captured
        assert "@>" not in cold_count[0]
        assert await repo.count(query.where, extra_where=true()) == total
        warm_count = captured[-1]
        cold_plan = await explain(cold_count)
        warm_page, total = await repo.query(DocumentQuery(
            where=query.where, document_id_prefix="doc-", skip_count=True, limit=50,
        ))
        assert total == -1 and warm_page == rare_page
        # The prefix can add a second bitmap index scan. Compare that
        # page with the same prefix before learning the selective hint.
        warm_page_plan = await explain(captured[-1])
        assert _index_scan_nodes(warm_page_plan, "ix_documents_data_gin")
        assert _shared_blocks(warm_page_plan) < _shared_blocks(rare_plan) / 2
        for statement in [first_page, warm_count]:
            plan = await explain(statement)
            assert _index_scan_nodes(plan, "ix_documents_data_gin")
            assert _shared_blocks(plan) < _shared_blocks(cold_plan) / 2

        visible = Document.data["visible"].astext == "true"
        assert await repo.count(query.where, extra_where=visible) == 15
        assert "@>" not in captured[-1][0]
        groups = await repo.count_by("visible", query.where, extra_where=true())
        assert {g.value: g.count for g in groups} == {"true": 15, "false": 15}
        assert "@>" in captured[-1][0]

        common_filter = {"org": {"eq": common}}
        assert await repo.count(common_filter) == 89_970
        page, total = await repo.query(DocumentQuery(
            where=common_filter, document_id_prefix="doc-", limit=50, skip_count=True,
        ))
        assert total == -1 and len(page) == 50
        assert "@>" not in captured[-1][0]
        # The planner setting must not outlive the page that needed it.
        assert await db_session.scalar(text("SHOW enable_sort")) == "on"
        plan = await explain(captured[-1])
        assert _index_scan_nodes(plan, "ix_documents_table_id_id_c")
        assert _shared_blocks(plan) < 100

        await db_session.execute(text("SET LOCAL enable_sort = off"))
        await repo.query(DocumentQuery(
            where=common_filter, document_id_prefix="doc-", limit=50, skip_count=True,
        ))
        assert await db_session.scalar(text("SHOW enable_sort")) == "off"
        await db_session.execute(text("SET LOCAL enable_sort TO DEFAULT"))

        # An old hint must neither cache results nor survive a high count.
        await db_session.execute(text("""
            UPDATE documents SET data = jsonb_build_object('org', CAST(:rare AS text))
            WHERE table_id = :table_id AND id <= 'doc-001000'
        """), {"rare": rare, "table_id": table.id})
        page, total = await repo.query(query)
        assert total == 1030 and len(page) == 50
        assert "@>" in captured[-2][0]
        assert "@>" not in captured[-1][0]
    finally:
        event.remove(connection.sync_connection, "before_cursor_execute", capture)
