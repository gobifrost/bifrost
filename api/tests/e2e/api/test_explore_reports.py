"""Reporting surfaces share authorized facts and never count a display page as a total."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from src.models.enums import ExecutionStatus
from src.models.orm import AIUsage, Execution, KnowledgeStorageDaily, PayloadArchiveSegment, WorkflowRunDaily
from src.models.orm.usage_metering import ResourceActivityDaily, TableStorageDaily

pytestmark = pytest.mark.e2e
BASE = "/api/reports/explore/"


def test_invalid_periods_and_reconciliation_boundaries(e2e_client, org1_user, org2):
    for params in ({"start_date": "2025-01-01"}, {"start_date": "2025-01-01", "end_date": "2024-12-31"},
                   {"page_size": 101}, {"group_by": "raw_prompt"}):
        assert e2e_client.get(BASE + "ai", headers=org1_user.headers, params=params).status_code == 422
    for report in ("ai", "storage", "activity", "overview", "workflows"):
        response = e2e_client.get(BASE + report, headers=org1_user.headers, params={"org_id": org2["id"]})
        assert response.status_code == 403, response.text
    assert e2e_client.get(BASE + "reconciliation", headers=org1_user.headers).status_code == 403
    assert e2e_client.get(BASE + "storage", headers=org1_user.headers, params={"kind": "database"}).status_code == 403


@pytest.mark.asyncio
async def test_totals_ranking_and_access_are_consistent(e2e_client, db_session, org1_user, org1, org2, platform_admin):
    today = datetime(2013, 6, 18, 12, tzinfo=UTC)
    day = today.date()
    prior = day - timedelta(days=1)
    org = UUID(org1["id"])
    table = uuid4()
    wf = f"meter-{uuid4()}"
    runs = [Execution(id=uuid4(), organization_id=owner, workflow_name=wf, executed_by_name="Test",
                      started_at=today, completed_at=today+timedelta(seconds=3), status=ExecutionStatus.SUCCESS,
                      cpu_total_seconds=cpu, duration_ms=3000, peak_memory_bytes=mem)
            for owner, cpu, mem in ((org, 0, 40), (org, 2, 70), (UUID(org2["id"]), 999, 999))]
    run_ids = [row.id for row in runs]
    rollup_id = uuid4()
    rollup = WorkflowRunDaily(
        id=rollup_id, day=prior, organization_id=org, workflow_name=f"{wf}-retired",
        status=ExecutionStatus.FAILED, run_count=3, total_duration_ms=3000, total_cpu_seconds=0,
    )
    usage = [AIUsage(organization_id=runs[i].organization_id, execution_id=run_ids[i],
                     provider="test", model=model, timestamp=today, input_tokens=101, output_tokens=23,
                     cost=price, provider_cost=price if i == 0 else None)
             for i, model, price in [(0, "small", Decimal("0.25")), (1, "large", Decimal("3.15")),
                                      (2, "private", Decimal("500")), (0, "missing", None)]]
    namespace = str(uuid4())
    snapshots = [TableStorageDaily(snapshot_date=d, organization_id=org, table_id=table,
                                   logical_bytes=size, document_count=4) for d, size in ((prior, 50), (day, 100))]
    knowledge = KnowledgeStorageDaily(snapshot_date=day, namespace=namespace, organization_id=org,
                                     document_count=7, size_bytes=80)
    signal = ResourceActivityDaily(day=day, organization_id=org, resource_id=namespace,
                                   scope_key=f"organization:{org}", resource_type="knowledge_namespace",
                                   query_count=5, matched_count=3, last_read_at=today)
    archive_ids = [uuid4() for _ in range(3)]
    archives = [
        PayloadArchiveSegment(
            id=ident, organization_id=owner, day=day, archived_at=archived_at, object_key=f"private/{ident}",
            schema_version=1, row_count=1, byte_size=size, sha256="a" * 64, first_completed_at=today,
            last_completed_at=today, first_execution_id=uuid4(), last_execution_id=uuid4(),
        )
        for ident, owner, archived_at, size in (
            (archive_ids[0], org, today, 42),
            (archive_ids[1], UUID(org2["id"]), today, 999),
            (archive_ids[2], org, today + timedelta(days=1), 500),
        )
    ]
    db_session.add_all([*runs, rollup, *usage, *snapshots, knowledge, signal, *archives])
    await db_session.commit()

    def query(report, **params):
        response = e2e_client.get(BASE + report, headers=org1_user.headers, params={
            "start_date": prior.isoformat(), "end_date": day.isoformat(), **params})
        assert response.status_code == 200, response.text
        return response.json()

    try:
        overview = query("overview")
        assert Decimal(overview["ai_cost"]) == Decimal("3.40")
        assert overview["size_bytes"] == 222 and overview["cpu_seconds"] == 2
        storage = query("storage", kind="archives")
        archive, = storage["rows"]
        assert archive["resource_id"] == "workflow_payloads"
        assert storage["size_bytes"] == archive["size_bytes"] == 42
        assert archive["items"] == 1 and "private/" not in str(storage)
        assert query("storage", kind="archives", resource_id="audit")["rows"] == []
        ai = query("ai", group_by="model", page_size=1)
        assert ai["total_rows"] == 3 and ai["rows"][0]["model"] == "large"
        assert Decimal(ai["ai_cost"]) == Decimal("3.40")
        assert Decimal(ai["rows"][0]["calculated_cost"]) == Decimal("3.15")
        assert query("ai", group_by="model", page_size=1, page=2)["rows"][0]["model"] == "small"
        assert query("ai", model="missing")["rows"][0]["unpriced_calls"] == 1
        assert query("ai", group_by="agent")["total_rows"] == 0
        assert query("ai", group_by="organization")["rows"][0]["name"] == org1["name"]
        assert query("ai", group_by="initiator")["rows"][0]["execution_identity"] == "Restricted"
        operator = e2e_client.get(BASE + "ai", headers=platform_admin.headers, params={
            "org_id": str(org), "group_by": "initiator", "start_date": day.isoformat(), "end_date": day.isoformat(),
        }).json()
        assert operator["rows"][0]["execution_identity"] == "Test"
        assert all(row["organization_id"] == str(org) for row in operator["rows"])
        assert query("activity", resource_type="table")["report"] == "activity"
        workflows = query("workflows", workflow=wf, page_size=1)
        workflow, = workflows["rows"]
        assert (workflow["min_cpu_seconds"], workflow["max_cpu_seconds"], workflow["measured_cpu"]) == (0, 2, 2)
        assert (workflow["min_peak_memory_bytes"], workflow["max_peak_memory_bytes"]) == (40, 70)
        second = query("workflows", workflow=wf, page_size=1, page=2)
        retired, = second["rows"]
        assert (retired["name"], retired["uses"], retired["failures"]) == (f"{wf}-retired", 3, 3)
        empty = query("workflows", workflow=wf, page_size=1, page=3)
        assert empty["rows"] == []
        for page in (workflows, second, empty):
            assert page["total_rows"] == 2 and page["cpu_seconds"] == 2
            assert page["trends"] == [
                {"day": prior.isoformat(), "value": 0.0},
                {"day": day.isoformat(), "value": 2.0},
            ]
            assert "Ranges cover measured executions only. Older rollups may lack minimums." in page["coverage"]
        table_row = query("storage", kind="tables")["rows"][0]
        assert table_row["average_bytes"] == 75 and table_row["growth_bytes"] == 50
        assert table_row["last_used"] is None
        namespace_row = query("storage", kind="knowledge")["rows"][0]
        assert namespace_row["searches"] == 5 and namespace_row["matched"] == 3
        assert query("activity", resource_type="knowledge_namespace")["rows"][0]["resource_id"] == namespace
        assert e2e_client.get(BASE + "reconciliation", headers=platform_admin.headers).status_code == 200
        physical = e2e_client.get(BASE + "storage", headers=platform_admin.headers,
                                  params={"kind": "database", "resource_id": "executions"}).json()
        assert physical["rows"][0]["size_bytes"] >= physical["rows"][0]["index_bytes"]
    finally:
        await db_session.rollback()
        for model, predicate in (
            (PayloadArchiveSegment, PayloadArchiveSegment.id.in_(archive_ids)),
            (WorkflowRunDaily, WorkflowRunDaily.id == rollup_id),
            (AIUsage, AIUsage.execution_id.in_(run_ids)), (Execution, Execution.id.in_(run_ids)),
            (ResourceActivityDaily, ResourceActivityDaily.resource_id == namespace),
            (KnowledgeStorageDaily, KnowledgeStorageDaily.namespace == namespace),
            (TableStorageDaily, TableStorageDaily.table_id == table),
        ):
            await db_session.execute(delete(model).where(predicate))
        await db_session.commit()


@pytest.mark.asyncio
async def test_published_app_launch_is_recorded_once_per_tab(e2e_client, db_session, platform_admin, org1):
    from src.jobs.schedulers.usage_metering_flush import flush_usage_metering_activity
    from src.models.orm.applications import Application
    from src.models.orm.usage_metering import ResourceActivityActorDaily

    app_id = uuid4()
    slug = f"meter-{app_id}"
    db_session.add(Application(id=app_id, name="Metered app", slug=slug, organization_id=UUID(org1["id"]),
                               published_snapshot={"version": 1}))
    await db_session.commit()
    try:
        url = f"/api/applications/{slug}"
        headers = {**platform_admin.headers, "X-Bifrost-App-Session": str(uuid4())}
        assert e2e_client.get(url, headers=headers).status_code == 200
        for _ in range(2):
            launched = e2e_client.get(url, params={"launch": "true"}, headers=headers)
            assert launched.status_code == 200, launched.text
        await flush_usage_metering_activity()
        report = e2e_client.get(BASE + "activity", headers=platform_admin.headers, params={
            "resource_type": "app", "resource_id": str(app_id), "org_id": org1["id"],
        })
        assert report.status_code == 200, report.text
        row, = report.json()["rows"]
        assert row["uses"] == row["users"] == 1
        assert row["last_used"] is not None
    finally:
        await db_session.rollback()
        for model in (ResourceActivityActorDaily, ResourceActivityDaily):
            await db_session.execute(delete(model).where(model.resource_id == str(app_id)))
        await db_session.execute(delete(Application).where(Application.id == app_id))
        await db_session.commit()
