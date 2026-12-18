from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import delete

from src.models.orm.execution_workers import ExecutionWorker


async def test_worker_inventory_pages_terminal_instances(
    db_session, e2e_client, platform_admin
):
    now = datetime.now(timezone.utc)
    workers = [
        ExecutionWorker(id=uuid4(), form="external", state="ready", created_at=now),
        ExecutionWorker(
            id=uuid4(), form="external", state="lost", created_at=now,
            ended_at=now + timedelta(seconds=1), end_reason="heartbeat_lost",
            capacity_scope="test-scope", capacity_resource_uid="test-resource",
            version="v2.0.1",
        ),
        ExecutionWorker(id=uuid4(), form="static", state="ready", created_at=now),
    ]
    db_session.add_all(workers)
    await db_session.commit()
    ids = [worker.id for worker in workers]
    path = "/api/platform/workers/instances"
    try:
        first = e2e_client.get(
            path, params={"form": "external", "limit": 1}, headers=platform_admin.headers
        )
        assert first.status_code == 200, first.text
        second = e2e_client.get(
            path,
            params={"form": "external", "limit": 1, **first.json()["next_cursor"]},
            headers=platform_admin.headers,
        )
        assert second.status_code == 200, second.text
        items = first.json()["items"] + second.json()["items"]
        assert [item["id"] for item in items] == [
            str(worker_id) for worker_id in sorted(ids[:2], reverse=True)
        ]
        assert next(item for item in items if item["state"] == "lost") == {
            "id": str(ids[1]),
            "form": "external",
            "state": "lost",
            "capacity_scope": "test-scope",
            "capacity_resource_uid": "test-resource",
            "version": "v2.0.1",
            "created_at": now.isoformat().replace("+00:00", "Z"),
            "drain_acknowledged_at": None,
            "ended_at": (now + timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
            "end_reason": "heartbeat_lost",
        }
        assert second.json()["next_cursor"] is None
        exact = e2e_client.get(
            path, params={"worker_id": str(ids[1])}, headers=platform_admin.headers
        )
        assert exact.status_code == 200, exact.text
        assert [row["id"] for row in exact.json()["items"]] == [str(ids[1])]
    finally:
        await db_session.execute(delete(ExecutionWorker).where(ExecutionWorker.id.in_(ids)))
        await db_session.commit()


async def test_static_worker_drain_only_retries_the_same_planned_normal_lane_handoff(
    db_session, e2e_client, platform_admin,
):
    now = datetime.now(timezone.utc)
    remote_owner_id = uuid4()
    workers = [
        ExecutionWorker(
            id=uuid4(),
            form="static",
            state="retired",
            execution_lane="normal",
            remote_owner_id=remote_owner_id,
            remote_launcher_id=uuid4(),
            remote_session_generation=1,
            end_reason="planned_upgrade",
            created_at=now,
        ),
        ExecutionWorker(
            id=uuid4(),
            form="static",
            state="draining",
            execution_lane="normal",
            remote_owner_id=remote_owner_id,
            remote_launcher_id=uuid4(),
            remote_session_generation=1,
            end_reason="stopped",
            created_at=now,
        ),
        ExecutionWorker(
            id=uuid4(),
            form="static",
            state="ready",
            execution_lane="fast_path",
            remote_owner_id=remote_owner_id,
            remote_launcher_id=uuid4(),
            remote_session_generation=1,
            remote_owner_lease_expires_at=now + timedelta(minutes=1),
            created_at=now,
        ),
        ExecutionWorker(
            id=uuid4(), form="static", state="ready", execution_lane="normal",
            remote_owner_id=remote_owner_id, remote_launcher_id=uuid4(),
            remote_session_generation=1, remote_owner_lease_expires_at=now - timedelta(seconds=1),
            created_at=now,
        ),
        ExecutionWorker(id=uuid4(), form="job", state="ready", created_at=now),
    ]
    db_session.add_all(workers)
    await db_session.commit()
    try:
        planned = e2e_client.post(
            f"/api/platform/workers/{workers[0].id}/drain", headers=platform_admin.headers,
        )
        assert planned.status_code == 200, planned.text
        assert planned.json()["state"] == "retired"
        assert planned.json()["end_reason"] == "planned_upgrade"

        shutdown = e2e_client.post(
            f"/api/platform/workers/{workers[1].id}/drain", headers=platform_admin.headers,
        )
        assert shutdown.status_code == 409, shutdown.text

        fast_path = e2e_client.post(
            f"/api/platform/workers/{workers[2].id}/drain", headers=platform_admin.headers,
        )
        assert fast_path.status_code == 409, fast_path.text

        expired = e2e_client.post(
            f"/api/platform/workers/{workers[3].id}/drain", headers=platform_admin.headers,
        )
        assert expired.status_code == 409, expired.text
        managed = e2e_client.post(
            f"/api/platform/workers/{workers[4].id}/drain", headers=platform_admin.headers,
        )
        assert managed.status_code == 404, managed.text
    finally:
        await db_session.execute(
            delete(ExecutionWorker).where(ExecutionWorker.id.in_([worker.id for worker in workers]))
        )
        await db_session.commit()


def test_worker_inventory_requires_global_platform_read(e2e_client, org1_user):
    response = e2e_client.get("/api/platform/workers/instances", headers=org1_user.headers)
    assert response.status_code == 403
    response = e2e_client.post(
        f"/api/platform/workers/{uuid4()}/drain", headers=org1_user.headers
    )
    assert response.status_code == 403


def test_worker_inventory_rejects_partial_cursor(e2e_client, platform_admin):
    response = e2e_client.get(
        "/api/platform/workers/instances",
        params={"before_id": str(uuid4())},
        headers=platform_admin.headers,
    )
    assert response.status_code == 422
