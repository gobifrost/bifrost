"""REST E2E coverage for filtered and grouped table document counts."""

from uuid import uuid4

import pytest


pytestmark = pytest.mark.e2e


def _create_table(e2e_client, platform_admin, *, policies, organization_id=None) -> str:
    response = e2e_client.post(
        "/api/tables",
        headers=platform_admin.headers,
        json={
            "name": f"count_{uuid4().hex[:8]}",
            "organization_id": organization_id,
            "policies": policies,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _insert_many(e2e_client, platform_admin, table_id: str, rows: list[dict]) -> None:
    response = e2e_client.post(
        f"/api/tables/{table_id}/documents/batch",
        headers=platform_admin.headers,
        json={"documents": [{"data": row} for row in rows]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["inserted"] == len(rows)


def _admin_and_visible_read_policies() -> dict:
    return {
        "policies": [
            {
                "name": "admin_bypass",
                "actions": ["read", "create", "update", "delete"],
                "when": {"user": "is_platform_admin"},
            },
            {
                "name": "visible_to_members",
                "actions": ["read"],
                "when": {"eq": [{"row": "visibility"}, "visible"]},
            },
        ]
    }


def _admin_only_policies() -> dict:
    return {
        "policies": [
            {
                "name": "admin_bypass",
                "actions": ["read", "create", "update", "delete"],
                "when": {"user": "is_platform_admin"},
            }
        ]
    }


@pytest.fixture
def count_table(e2e_client, platform_admin):
    """Create only the tables a case needs and remove them even on assertion failure."""
    table_ids: list[str] = []

    def create(*, policies: dict, organization_id=None) -> str:
        table_id = _create_table(
            e2e_client,
            platform_admin,
            policies=policies,
            organization_id=organization_id,
        )
        table_ids.append(table_id)
        return table_id

    yield create

    for table_id in table_ids:
        response = e2e_client.delete(
            f"/api/tables/{table_id}", headers=platform_admin.headers
        )
        assert response.status_code == 204, response.text


def test_post_count_matches_query_for_non_admin_read_policy_and_filter(
    e2e_client, platform_admin, alice_user, count_table
):
    """POST count shares query's row policy and filter semantics for a member."""
    table_id = count_table(
        policies=_admin_and_visible_read_policies(),
    )
    _insert_many(
        e2e_client,
        platform_admin,
        table_id,
        [
            {"visibility": "visible", "is_enabled": True, "bucket": "active"},
            # PostgreSQL's JSONB != comparison must include a missing key.
            {"visibility": "visible", "bucket": "missing-enabled"},
            {"visibility": "visible", "is_enabled": True, "bucket": 7},
            {"visibility": "visible", "is_enabled": True, "bucket": True},
            {"visibility": "visible", "is_enabled": True, "bucket": None},
            {"visibility": "visible", "is_enabled": True},
            {"visibility": "visible", "is_enabled": True, "bucket": []},
            {"visibility": "visible", "is_enabled": True, "bucket": {}},
            {"visibility": "visible", "is_enabled": False, "bucket": "disabled"},
            {"visibility": "private", "is_enabled": True, "bucket": "private"},
        ],
    )

    where = {"is_enabled": {"ne": False}}
    query = e2e_client.post(
        f"/api/tables/{table_id}/documents/query",
        headers=alice_user.headers,
        json={"where": where, "limit": 100},
    )
    assert query.status_code == 200, query.text
    queried = query.json()
    assert queried["total"] == 8
    assert any(
        document["data"].get("bucket") == "missing-enabled"
        for document in queried["documents"]
    ), "a missing is_enabled key must satisfy is_enabled != false"

    counted = e2e_client.post(
        f"/api/tables/{table_id}/documents/count",
        headers=alice_user.headers,
        json={"where": where},
    )
    assert counted.status_code == 200, counted.text
    assert counted.json() == {"table_id": table_id, "count": queried["total"]}

    grouped = e2e_client.post(
        f"/api/tables/{table_id}/documents/count",
        headers=alice_user.headers,
        json={"where": where, "group_by": "bucket"},
    )
    assert grouped.status_code == 200, grouped.text
    grouped_body = grouped.json()
    assert grouped_body["table_id"] == table_id
    assert "count" not in grouped_body
    assert {group["value"]: group["count"] for group in grouped_body["groups"]} == {
        "active": 1,
        "missing-enabled": 1,
        "7": 1,
        "true": 1,
    }
    assert all(isinstance(group["value"], str) for group in grouped_body["groups"])


def test_post_count_returns_empty_results_when_read_is_not_granted(
    e2e_client, platform_admin, alice_user, count_table
):
    """A table with no matching read grant exposes neither count nor groups."""
    table_id = count_table(
        policies=_admin_only_policies(),
    )
    _insert_many(
        e2e_client,
        platform_admin,
        table_id,
        [{"bucket": "private"}, {"bucket": "also-private"}],
    )

    query = e2e_client.post(
        f"/api/tables/{table_id}/documents/query",
        headers=alice_user.headers,
        json={},
    )
    assert query.status_code == 200, query.text
    assert query.json()["total"] == 0

    counted = e2e_client.post(
        f"/api/tables/{table_id}/documents/count",
        headers=alice_user.headers,
        json={},
    )
    assert counted.status_code == 200, counted.text
    assert counted.json() == {"table_id": table_id, "count": 0}

    grouped = e2e_client.post(
        f"/api/tables/{table_id}/documents/count",
        headers=alice_user.headers,
        json={"group_by": "bucket"},
    )
    assert grouped.status_code == 200, grouped.text
    assert grouped.json() == {"table_id": table_id, "groups": []}


def test_post_count_rejects_non_admin_foreign_scope(
    e2e_client, platform_admin, alice_user, org2, count_table
):
    """The POST count route rejects a foreign explicit organization scope."""
    table_id = count_table(
        organization_id=org2["id"],
        policies=_admin_only_policies(),
    )

    response = e2e_client.post(
        f"/api/tables/{table_id}/documents/count",
        headers=alice_user.headers,
        params={"scope": org2["id"]},
        json={},
    )
    assert response.status_code == 403, response.text
