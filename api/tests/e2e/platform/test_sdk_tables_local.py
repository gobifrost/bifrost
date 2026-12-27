"""Stage 3a E2E: ``tables.get/query/count`` via live worker and live service.

Exercises the full path — workflow code in a forked worker child calling
the table definitions and reads — against the same tables the external
HTTP endpoints serve, proving parity (filters, pagination, create/list/
delete, missing-entity results) end to end:

- the workflow confirms the default physical worker has no UDS, so the
  migrated calls use scoped shared API HTTP;
- the same values served over external HTTP match.

A second, service-context path registers a live ``@service`` doing the same
reads. It runs with its persisted run user and the service definition's
default organization, which is distinct from the org-scoped test table, so
the SDK maps that table to its documented empty/missing results.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid

import pytest

from tests.e2e.conftest import execute_workflow_sync, write_and_register

pytestmark = pytest.mark.e2e


def _uid() -> str:
    return uuid.uuid4().hex[:8]


@pytest.fixture(scope="module")
def live_table_keys():
    tag = _uid()
    return {
        "tag": tag,
        "table": f"slive_tbl_{tag}",
        "missing_table": f"slive_tbl_missing_{tag}",
        "missing_get_table": f"slive_tbl_missing_get_{tag}",
        "write_table": f"slive_wtbl_{tag}",
    }


@pytest.fixture(scope="module")
def live_table(e2e_client, platform_admin, org1, live_table_keys):
    """Seed one org-scoped table for the worker workflow's default scope."""
    name = live_table_keys["table"]
    create = e2e_client.post(
        "/api/tables",
        headers=platform_admin.headers,
        json={"name": name, "description": "stage 3a local tables E2E",
              "organization_id": org1["id"]},
    )
    assert create.status_code == 201, create.text
    table_id = create.json()["id"]
    rows = [
        ("row-a", {"status": "active", "n": 1}),
        ("row-b", {"status": "archived", "n": 2}),
        ("row-c", {"status": "active", "n": 3}),
    ]
    for doc_id, data in rows:
        insert = e2e_client.post(
            f"/api/tables/{table_id}/documents",
            headers=platform_admin.headers,
            json={"id": doc_id, "data": data},
        )
        assert insert.status_code == 201, insert.text
    yield {"table_id": table_id}
    e2e_client.delete(f"/api/tables/{table_id}", headers=platform_admin.headers)


@pytest.fixture(scope="module")
def live_write_table(e2e_client, platform_admin, org1, live_table_keys):
    """Seed one empty org-scoped table for the writer workflow to mutate.

    The workflow's default scope is its own organization, so the table must
    live in that org: the batch route enforces that an explicit scope names
    the table's own scope.
    """
    name = live_table_keys["write_table"]
    create = e2e_client.post(
        "/api/tables",
        headers=platform_admin.headers,
        json={"name": name, "description": "stage 3b local table writes E2E",
              "organization_id": org1["id"]},
    )
    assert create.status_code == 201, create.text
    table_id = create.json()["id"]
    yield {"table_id": table_id}
    e2e_client.delete(f"/api/tables/{table_id}", headers=platform_admin.headers)


@pytest.fixture(scope="module")
def live_tables_workflow(
    e2e_client, platform_admin, org1, live_table_keys, live_table
):
    name = f"e2e_sdk_local_tables_{live_table_keys['tag']}"
    path = f"{name}.py"
    table = live_table_keys["table"]
    missing = live_table_keys["missing_table"]
    missing_get = live_table_keys["missing_get_table"]
    created_name = f"slive_new_{live_table_keys['tag']}"
    content = f'''"""Stage 3a local table definitions/reads E2E workflow."""
from bifrost import workflow, tables
from bifrost.client import get_engine_socket_path

@workflow(name="{name}", description="Stage 3a local table reads E2E")
async def {name}():
    used_socket = get_engine_socket_path() is not None
    doc = await tables.get("{table}", "row-a")
    filtered = await tables.query(
        "{table}", where={{"status": "active"}},
        order_by="n", order_dir="desc", limit=1,
    )
    total = await tables.count("{table}")
    active_total = await tables.count("{table}", where={{"status": "active"}})
    grouped = await tables.count("{table}", group_by="status", where={{"n": {{"gte": 2}}}})
    missing_doc = await tables.get("{table}", "row-missing")
    missing_query = await tables.query("{missing}")
    missing_table_doc = await tables.get("{missing_get}", "row-a")
    missing_count = await tables.count("{missing}")
    created = await tables.create("{created_name}", description="stage 3a")
    listed_names = [t.name for t in await tables.list()]
    deleted = await tables.delete(created.id)
    return {{
        "used_socket": used_socket,
        "doc_id": doc.id,
        "doc_n": doc.data.get("n"),
        "filtered_ids": [d.id for d in filtered.documents],
        "filtered_total": filtered.total,
        "total": total,
        "active_total": active_total,
        "groups": {{g.value: g.count for g in grouped.groups}},
        "group_table_id": str(grouped.table_id),
        "missing_doc": missing_doc,
        "missing_docs": missing_query.documents,
        "missing_total": missing_query.total,
        "missing_table_doc": missing_table_doc,
        "missing_count": missing_count,
        "created_id": created.id,
        "created_listed": "{created_name}" in listed_names,
        "deleted": deleted,
    }}
'''
    registered = write_and_register(
        e2e_client,
        platform_admin.headers,
        path,
        content,
        name,
        organization_id=org1["id"],
    )
    resp = e2e_client.patch(
        f"/api/workflows/{registered['id']}",
        headers=platform_admin.headers,
        json={"organization_id": org1["id"], "access_level": "authenticated"},
    )
    assert resp.status_code == 200, f"workflow patch failed: {resp.text}"
    yield registered

    e2e_client.delete(
        f"/api/files/editor?path={path}",
        headers=platform_admin.headers,
    )


@pytest.fixture(scope="module")
def live_tables_write_workflow(
    e2e_client, platform_admin, org1, live_table_keys, live_write_table
):
    name = f"e2e_sdk_local_table_writes_{live_table_keys['tag']}"
    path = f"{name}.py"
    table = live_table_keys["write_table"]
    content = f'''"""Stage 3b local table writes E2E workflow."""
from bifrost import workflow, tables

@workflow(name="{name}", description="Stage 3b local table writes E2E")
async def {name}():
    inserted = await tables.insert("{table}", {{"status": "inserted", "n": 1}}, id="w-ins")
    upserted = await tables.upsert("{table}", "w-ups", {{"status": "upserted", "n": 2}})
    updated = await tables.update("{table}", "w-ups", {{"n": 3}})
    missing_update = await tables.update("{table}", "w-missing", {{"n": 0}})
    deleted_hit = await tables.delete_document("{table}", "w-ins")
    deleted_missing = await tables.delete_document("{table}", "w-missing")
    inserted_batch = await tables.insert_batch(
        "{table}", [{{"id": "w-batch", "data": {{"status": "batch", "n": 4}}}}]
    )
    upserted_batch = await tables.upsert_batch(
        "{table}", [{{"id": "w-batch", "data": {{"status": "batch", "n": 5}}}}]
    )
    bulk = await tables.bulk_upsert(
        "{table}",
        [{{"id": "w-bulk-a", "data": {{"status": "bulk", "n": 6}}}},
         {{"id": "w-bulk-b", "data": {{"status": "bulk", "n": 7}}}}],
    )
    deleted_batch = await tables.delete_batch("{table}", ["w-bulk-a", "ghost"])
    total = await tables.count("{table}")
    # ~24 MiB in one batch exercises realistic scoped shared API HTTP payloads.
    _blob = "y" * (1024 * 1024)
    large = await tables.bulk_upsert(
        "{table}",
        [{{"id": f"w-big-{{i}}", "data": {{"blob": _blob}}}} for i in range(24)],
    )
    total_with_large = await tables.count("{table}")
    return {{
        "inserted_id": inserted.id,
        "upserted_id": upserted.id,
        "updated_n": updated.data.get("n"),
        "missing_update": missing_update,
        "deleted_hit": deleted_hit,
        "deleted_missing": deleted_missing,
        "inserted_batch_count": inserted_batch.count,
        "upserted_batch_count": upserted_batch.count,
        "bulk_count": bulk.count,
        "deleted_batch_ids": deleted_batch.deleted_ids,
        "deleted_batch_count": deleted_batch.count,
        "total": total,
        "large_count": large.count,
        "total_with_large": total_with_large,
    }}
'''
    registered = write_and_register(
        e2e_client,
        platform_admin.headers,
        path,
        content,
        name,
        organization_id=org1["id"],
    )
    resp = e2e_client.patch(
        f"/api/workflows/{registered['id']}",
        headers=platform_admin.headers,
        json={"organization_id": org1["id"], "access_level": "authenticated"},
    )
    assert resp.status_code == 200, f"workflow patch failed: {resp.text}"
    yield registered

    e2e_client.delete(
        f"/api/files/editor?path={path}",
        headers=platform_admin.headers,
    )


class TestSdkTablesLocalLiveE2E:
    def test_workflow_reads_match_http(
        self, e2e_client, org1_user, platform_admin, live_tables_workflow, live_table_keys,
        live_table
    ):
        result = execute_workflow_sync(
            e2e_client,
            org1_user.headers,
            live_tables_workflow["id"],
            max_wait=120.0,
        )
        assert result["status"] == "Success", result
        out = result["result"]
        # The default physical worker uses scoped shared API HTTP, without a UDS.
        assert out["used_socket"] is False
        assert out["doc_id"] == "row-a"
        assert out["doc_n"] == 1
        assert out["filtered_ids"] == ["row-c"]
        assert out["filtered_total"] == 2
        assert out["total"] == 3
        assert out["active_total"] == 2
        assert out["groups"] == {"active": 1, "archived": 1}
        assert out["group_table_id"] == live_table["table_id"]
        assert out["missing_doc"] is None
        assert out["missing_docs"] == []
        assert out["missing_total"] == 0
        assert out["missing_table_doc"] is None
        assert out["missing_count"] == 0
        # Reads of an unresolved table say so in the run's log; a missing
        # row in a table that resolves does not.
        logs = e2e_client.get(
            f"/api/executions/{result['execution_id']}/logs",
            headers=platform_admin.headers,
        )
        assert logs.status_code == 200, logs.text
        unresolved = sorted(
            log["message"] for log in logs.json()
            if log["level"] == "WARNING" and log["message"].startswith("tables.")
        )
        assert [message.split(":")[0] for message in unresolved] == ["tables.get", "tables.query"]
        assert live_table_keys["missing_get_table"] in unresolved[0]
        assert f"'{live_table_keys['missing_table']}'" in unresolved[1]
        # Definitions: create/list/delete round-trip through the live worker.
        assert out["created_id"]
        assert out["created_listed"] is True
        assert out["deleted"] is True

        # The delete committed: the created table is gone over external HTTP.
        gone = e2e_client.get(
            f"/api/tables/{out['created_id']}",
            headers=platform_admin.headers,
        )
        assert gone.status_code == 404, gone.text

        # Committed state verified over external HTTP (parity).
        table_id = live_table["table_id"]
        get = e2e_client.get(
            f"/api/tables/{table_id}/documents/row-a",
            headers=platform_admin.headers,
        )
        assert get.status_code == 200, get.text
        assert get.json()["data"] == {"status": "active", "n": 1}

        queried = e2e_client.post(
            f"/api/tables/{table_id}/documents/query",
            headers=platform_admin.headers,
            json={"where": {"status": "active"}, "order_by": "n",
                  "order_dir": "desc", "limit": 1},
        )
        assert queried.status_code == 200, queried.text
        assert [d["id"] for d in queried.json()["documents"]] == ["row-c"]
        assert queried.json()["total"] == 2

        counted = e2e_client.get(
            f"/api/tables/{table_id}/documents/count",
            headers=platform_admin.headers,
        )
        assert counted.status_code == 200, counted.text
        assert counted.json() == {"count": 3}


class TestSdkTablesWritesLocalLiveE2E:
    def test_workflow_writes_match_http(
        self, e2e_client, org1_user, platform_admin, live_tables_write_workflow,
        live_write_table,
    ):
        result = execute_workflow_sync(
            e2e_client,
            org1_user.headers,
            live_tables_write_workflow["id"],
            max_wait=120.0,
        )
        assert result["status"] == "Success", result
        out = result["result"]
        # Single-document writes: the same results as the HTTP routes, with a
        # missing row mapping to update→None / delete→False.
        assert out["inserted_id"] == "w-ins"
        assert out["upserted_id"] == "w-ups"
        assert out["updated_n"] == 3
        assert out["missing_update"] is None
        assert out["deleted_hit"] is True
        assert out["deleted_missing"] is False
        # Batch writes: counts, generated ids, and missing-id skipping.
        assert out["inserted_batch_count"] == 1
        assert out["upserted_batch_count"] == 1
        assert out["bulk_count"] == 2
        assert out["deleted_batch_ids"] == ["w-bulk-a"]
        assert out["deleted_batch_count"] == 1
        assert out["total"] == 3
        # ~24 MiB batch through scoped shared API HTTP.
        assert out["large_count"] == 24
        assert out["total_with_large"] == 27

        # Committed state verified over external HTTP (parity).
        table_id = live_write_table["table_id"]

        upserted = e2e_client.get(
            f"/api/tables/{table_id}/documents/w-ups",
            headers=platform_admin.headers,
        )
        assert upserted.status_code == 200, upserted.text
        assert upserted.json()["data"] == {"status": "upserted", "n": 3}

        batched = e2e_client.get(
            f"/api/tables/{table_id}/documents/w-batch",
            headers=platform_admin.headers,
        )
        assert batched.status_code == 200, batched.text
        assert batched.json()["data"] == {"status": "batch", "n": 5}

        bulk = e2e_client.get(
            f"/api/tables/{table_id}/documents/w-bulk-b",
            headers=platform_admin.headers,
        )
        assert bulk.status_code == 200, bulk.text
        assert bulk.json()["data"] == {"status": "bulk", "n": 7}

        # Deleted rows are gone.
        for gone_id in ("w-ins", "w-bulk-a"):
            gone = e2e_client.get(
                f"/api/tables/{table_id}/documents/{gone_id}",
                headers=platform_admin.headers,
            )
            assert gone.status_code == 404, (gone_id, gone.text)

        counted = e2e_client.get(
            f"/api/tables/{table_id}/documents/count",
            headers=platform_admin.headers,
        )
        assert counted.status_code == 200, counted.text
        assert counted.json() == {"count": 27}

        # One large row commits with its full ~1 MiB payload.
        large_doc = e2e_client.get(
            f"/api/tables/{table_id}/documents/w-big-0",
            headers=platform_admin.headers,
        )
        assert large_doc.status_code == 200, large_doc.text
        assert len(large_doc.json()["data"]["blob"]) == 1024 * 1024


_SERVICE_SOURCE = '''"""Stage 3a local table reads E2E service (service token identity)."""

import json
import logging

from bifrost import service, tables


@service
async def {function_name}() -> None:
    """Read the seeded table through scoped shared API HTTP, log the outcome, park."""
    await service.ready()
    from bifrost.client import get_engine_socket_path
    used_socket = get_engine_socket_path() is not None

    queried = await tables.query("{table}")
    doc = await tables.get("{table}", "row-a")
    counted = await tables.count("{table}")
    logging.getLogger(__name__).info(
        "TABLES_LOCAL %s",
        json.dumps({{
            "used_socket": used_socket,
            "query_total": queried.total,
            "query_docs": len(queried.documents),
            "doc_id": doc.id if doc is not None else None,
            "count": counted,
        }}),
    )
    await service.wait_until_stopping()
'''


def _service_definition(e2e_client, headers, workflow_id: str) -> dict:
    resp = e2e_client.get("/api/services", headers=headers)
    assert resp.status_code == 200, resp.text
    for item in resp.json()["items"]:
        if item["workflow_id"] == workflow_id:
            return item
    raise AssertionError(f"no service definition for workflow {workflow_id}")


async def _wait_for_state(e2e_client, headers, definition_id: str, state: str,
                          timeout=180.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        resp = e2e_client.get(f"/api/services/{definition_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["observed_state"] == state:
            return last
        await asyncio.sleep(1.0)
    raise AssertionError(f"service {definition_id} never reached {state}: {last}")


@pytest.fixture(scope="module")
def live_tables_service(
    e2e_client, platform_admin, org1, live_table_keys, live_table
):
    suffix = live_table_keys["tag"]
    function_name = f"e2e_svc_tables_{suffix}"
    path = f"workflows/e2e_svc_tables_{suffix}.py"
    registered = write_and_register(
        e2e_client,
        platform_admin.headers,
        path,
        _SERVICE_SOURCE.format(
            function_name=function_name,
            table=live_table_keys["table"],
        ),
        function_name,
    )
    assert registered["type"] == "service", registered
    definition = _service_definition(
        e2e_client, platform_admin.headers, registered["id"]
    )
    assert definition["organization_id"] != org1["id"]
    yield definition
    e2e_client.post(
        f"/api/services/{definition['id']}/stop", headers=platform_admin.headers
    )
    e2e_client.post(
        f"/api/services/{definition['id']}/disable", headers=platform_admin.headers
    )
    e2e_client.delete(
        f"/api/files/editor?path={path}", headers=platform_admin.headers
    )


class TestSdkTablesLocalLiveService:
    async def test_service_reads_use_service_token_identity(
        self, e2e_client, platform_admin, live_tables_service
    ):
        """The service child rides local transport under its persisted run context.

        The service definition's current default organization differs from
        org1, where the test table lives. The local table helpers therefore
        return their documented hidden-table results: an empty query, no
        document, and zero count.
        """
        definition_id = live_tables_service["id"]
        await _wait_for_state(
            e2e_client, platform_admin.headers, definition_id, "running"
        )
        deadline = time.monotonic() + 120.0
        payload = None
        while time.monotonic() < deadline:
            resp = e2e_client.get(
                f"/api/services/{definition_id}/logs",
                headers=platform_admin.headers,
                params={"limit": 200},
            )
            assert resp.status_code == 200, resp.text
            for item in resp.json()["items"]:
                message = item.get("message", "")
                if "TABLES_LOCAL" in message:
                    payload = json.loads(message.split("TABLES_LOCAL", 1)[1])
                    break
            if payload is not None:
                break
            await asyncio.sleep(2.0)
        assert payload is not None, "service never logged its table outcome"
        assert payload["used_socket"] is False
        assert payload["query_total"] == 0
        assert payload["query_docs"] == 0
        assert payload["doc_id"] is None
        assert payload["count"] == 0
