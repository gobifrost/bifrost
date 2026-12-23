"""Two installs with identical Python and table names, one real worker execution."""

from __future__ import annotations

import io
import json
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from sqlalchemy import select

from src.models.orm.executions import Execution, ExecutionLog
from src.models.orm.audit import AuditLog
from src.services.solutions.deploy import solution_entity_id
from tests.e2e.conftest import execute_workflow_sync
from tests.e2e.platform.conftest import wait_for_deploy

pytestmark = pytest.mark.e2e

_EXPORT = """
from bifrost import config, context, export, tables
from modules.records import origin

@export
async def upsert(records):
    assert 1 <= len(records) <= 100
    written = await tables.upsert_batch("records", [
        {"id": row["source_id"], "data": {"origin": origin}} for row in records
    ])
    return {"processed": written.count, "origin": origin, "solution": context.solution_id,
            "execution": context.execution_id, "caller": context.original_user_id}

@export(sensitive=("password",))
async def escrow(password):
    print(password)
    key = "fixture_" + context.execution_id.replace("-", "")
    await config.set(key, password, is_secret=True)
    return {"stored": await config.get(key) == password}

@export(sensitive=("password",))
async def unsafe(password):
    return {"value": password}

async def private():
    return "private"
"""

_CALLER = """
from bifrost import context, workflow, tables, SecretString, solutions
from modules.records import origin
from solutions.TARGET import records

@workflow
async def sync_assets(batches: int):
    import time
    import secrets
    started = time.monotonic()
    total = 0
    for batch in range(batches):
        result = await records.upsert([{"source_id": str(100 * batch + i)} for i in range(100)])
        assert result["caller"] == context.original_user_id
        assert result["execution"] == context.execution_id
        assert result["origin"] == "docs"
        total += result["processed"]
    seconds = time.monotonic() - started
    docs = await solutions.bind("SLUG", installation_id="INSTALL")
    receipt = await docs.records.escrow(password=SecretString("canary-" + secrets.token_hex(18)))
    assert receipt["stored"]
    own = await tables.query("records", limit=1)
    return {"origin": origin, "target": result["solution"], "total": total,
            "own": len(own.documents), "seconds": seconds}
"""


def _deploy(client, headers, slug, files, *, workflow=None):
    response = client.post(
        "/api/solutions",
        headers=headers,
        json={
            "slug": slug,
            "name": slug,
            "allow_inbound_access": False,
            "allow_outbound_access": False,
        },
    )
    assert response.status_code in (200, 201), response.text
    sid = response.json()["id"]
    archive = io.BytesIO()
    table_id = str(uuid4())
    with ZipFile(archive, "w") as z:
        descriptor = {
            "slug": slug,
            "name": slug,
            "allow_inbound_access": False,
            "allow_outbound_access": False,
        }
        if workflow:
            z.writestr(
                ".bifrost/workflows.yaml",
                json.dumps(
                    {
                        "workflows": {
                            workflow: {
                                "id": workflow,
                                "name": "sync_assets",
                                "function_name": "sync_assets",
                                "path": "workflows/sync.py",
                                "type": "workflow",
                                "access_level": "authenticated",
                            }
                        }
                    }
                ),
            )
        else:
            descriptor["exports"] = {"records": "modules/api/records.py"}
        z.writestr("bifrost.solution.yaml", json.dumps(descriptor))
        z.writestr(
            ".bifrost/tables.yaml",
            json.dumps(
                {
                    "tables": {
                        table_id: {
                            "id": table_id,
                            "name": "records",
                            "schema": {"columns": [{"name": "origin"}]},
                        }
                    }
                }
            ),
        )
        for path, content in files.items():
            z.writestr(path, content)
    upload = client.post(
        f"/api/solutions/{sid}/deploy",
        headers={k: v for k, v in headers.items() if k.lower() != "content-type"},
        files={"file": ("sdk.zip", archive.getvalue(), "application/zip")},
    )
    deployed = wait_for_deploy(client, upload, headers)
    assert deployed.status_code == 200, deployed.text
    return sid


async def test_sealed_solution_sdk(e2e_client, platform_admin, db_session):
    module = await exercise_sdk(e2e_client, platform_admin, db_session, batches=1)
    # A workspace caller has no source Solution. Reuse the same installation
    # to prove concurrent isolation, private helper denial and output redaction.
    name = "workspace_" + uuid4().hex
    path = f"workflows/{name}.py"
    source = f"""
import asyncio
from bifrost import workflow, SecretString
from solutions.{module} import records

@workflow
async def {name}():
    import secrets
    secret = SecretString(secrets.token_hex(24))
    values = await asyncio.gather(
        records.escrow(secret), records.unsafe(secret), records.private(),
        return_exceptions=True,
    )
    return [values[0]["stored"], str(values[1]), str(values[2])]
"""
    headers = platform_admin.headers
    write = e2e_client.put(
        "/api/files/editor/content",
        headers=headers,
        json={"path": path, "content": source, "encoding": "utf-8"},
    )
    assert write.is_success, write.text
    register = e2e_client.post(
        "/api/workflows/register",
        headers=headers,
        json={"path": path, "function_name": name},
    )
    assert register.is_success, register.text
    run = execute_workflow_sync(
        e2e_client, headers, register.json()["id"], request_sync=True
    )
    assert run["status"] == "Success", run
    assert run["result"] == [
        True,
        "Solution function failed (invalid value or result)",
        "Solution export unavailable",
    ]


async def exercise_sdk(e2e_client, platform_admin, db_session, *, batches: int):
    headers = platform_admin.headers
    slug = "docs-" + uuid4().hex[:8]
    docs = _deploy(
        e2e_client,
        headers,
        slug,
        {
            "modules/records.py": 'origin = "docs"',
            "modules/api/records.py": _EXPORT,
        },
    )
    workflow = str(uuid4())
    caller = _deploy(
        e2e_client,
        headers,
        "halo-" + uuid4().hex[:8],
        {
            "modules/records.py": 'origin = "halo"',
            "workflows/sync.py": _CALLER.replace("TARGET", slug.replace("-", "_"))
            .replace("SLUG", slug)
            .replace("INSTALL", docs),
        },
        workflow=workflow,
    )
    denied = e2e_client.post(
        f"/api/tables/records/documents/query?solution={docs}",
        headers=headers,
        json={"limit": 1},
    )
    assert denied.status_code == 404
    response = execute_workflow_sync(
        e2e_client,
        headers,
        str(solution_entity_id(UUID(caller), UUID(workflow))),
        {"batches": batches},
        request_sync=True,
    )
    assert response["status"] == "Success", response
    result = response["result"]
    assert result["origin"] == "halo" and result["own"] == 0
    assert result["target"] == docs and result["total"] == batches * 100
    print(
        f"Solution SDK: {batches} calls, {result['total']} records in {result['seconds']:.3f}s"
    )
    runs = (
        await db_session.scalars(
            select(Execution).where(
                Execution.root_execution_id == UUID(response["execution_id"])
            )
        )
    ).all()
    assert len(runs) == 1
    assert "canary-" not in str((runs[0].parameters, runs[0].result, runs[0].variables))
    entries = (
        await db_session.scalars(
            select(AuditLog).where(
                AuditLog.execution_id == runs[0].id,
                AuditLog.action == "solution.invoke",
            )
        )
    ).all()
    assert len(entries) == batches + 1
    assert all(
        row.resource_id == UUID(docs) and row.outcome == "success" for row in entries
    )
    logs = (
        await db_session.scalars(
            select(ExecutionLog.message).where(ExecutionLog.execution_id == runs[0].id)
        )
    ).all()
    assert "canary-" not in str((logs, [row.details for row in entries]))
    return slug.replace("-", "_")
