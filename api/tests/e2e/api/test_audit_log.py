"""
E2E tests for the audit log feature.

Covers:
- Login success/failure emit events
- User/org/role lifecycle events
- Filtering (action prefix, outcome)
- Access control (non-platform-admin denied)
"""

from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select

from src.models.orm.audit import AuditLog


@pytest.mark.e2e
class TestAuditLogAccess:
    """Only platform admins can read the audit log."""

    def test_platform_admin_can_list(self, e2e_client, platform_admin):
        response = e2e_client.get("/api/audit", headers=platform_admin.headers)
        assert response.status_code == 200
        assert "entries" in response.json()

    def test_org_user_denied(self, e2e_client, org1_user):
        response = e2e_client.get("/api/audit", headers=org1_user.headers)
        assert response.status_code == 403


@pytest.mark.e2e
class TestAuditLogEmission:
    """User-initiated actions should produce audit rows."""

    def test_user_create_emits_event(self, e2e_client, platform_admin, org1):
        headers = platform_admin.headers
        headers["Authorization"] = f"bearer {platform_admin.access_token}"
        create_resp = e2e_client.post(
            "/api/users",
            headers=headers,
            json={
                "email": "audit-test-create@gobifrost.dev",
                "name": "Audit Create",
                "organization_id": org1["id"],
                "is_superuser": False,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        new_user_id = create_resp.json()["id"]

        list_resp = e2e_client.get(
            "/api/audit?action=user.",
            headers=platform_admin.headers,
        )
        assert list_resp.status_code == 200
        entries = list_resp.json()["entries"]
        matching = [
            e for e in entries
            if e["action"] == "user.create" and e.get("resource_id") == new_user_id
        ]
        assert matching, "Expected a user.create audit event for the new user"
        assert matching[0]["outcome"] == "success"
        assert matching[0]["actor"]["user_id"] == str(platform_admin.user_id)

    def test_organization_create_emits_event(self, e2e_client, platform_admin):
        create_resp = e2e_client.post(
            "/api/organizations",
            headers=platform_admin.headers,
            json={
                "name": "Audit Test Org",
                "domain": "audit-test-org.example",
                "is_active": True,
            },
        )
        assert create_resp.status_code == 201, create_resp.text
        new_org_id = create_resp.json()["id"]

        list_resp = e2e_client.get(
            "/api/audit?action=organization.",
            headers=platform_admin.headers,
        )
        assert list_resp.status_code == 200
        entries = list_resp.json()["entries"]
        matching = [
            e for e in entries
            if e["action"] == "organization.create"
            and e.get("resource_id") == new_org_id
        ]
        assert matching, "Expected an organization.create audit event"

    @pytest.mark.asyncio
    async def test_login_failure_emits_event(self, private_client, db_session):
        """A refused sign-in is recorded even though the request fails."""
        email = f"no-such-user-{uuid4().hex[:8]}@gobifrost.dev"
        resp = private_client.post(
            "/auth/login",
            data={"username": email, "password": "wrongpassword"},
        )
        assert resp.status_code == 401

        rows = (
            await db_session.execute(
                select(AuditLog.outcome, AuditLog.details).where(
                    AuditLog.action == "auth.login.failed",
                    AuditLog.details["email"].astext == email,
                )
            )
        ).all()
        assert [(outcome, details["reason"]) for outcome, details in rows] == [
            ("failure", "user_not_found")
        ]

    def test_outcome_filter(self, e2e_client, platform_admin):
        resp = e2e_client.get(
            "/api/audit?outcome=success",
            headers=platform_admin.headers,
        )
        assert resp.status_code == 200
        for entry in resp.json()["entries"]:
            assert entry["outcome"] == "success"

    @pytest.mark.asyncio
    async def test_search_matches_file_path_and_table_context(
        self,
        e2e_client,
        platform_admin,
        db_session,
    ):
        path = f"reports/deny-{uuid4().hex}.csv"
        table_name = f"customers_{uuid4().hex[:8]}"
        db_session.add_all([
            AuditLog(
                action="policy.deny",
                user_id=platform_admin.user_id,
                organization_id=None,
                resource_type="file",
                outcome="failure",
                source="http",
                details={"path": path, "location": "reports"},
            ),
            AuditLog(
                action="policy.deny",
                user_id=platform_admin.user_id,
                organization_id=None,
                resource_type="table_document",
                outcome="failure",
                source="http",
                details={"table_name": table_name, "table_id": str(uuid4())},
            ),
        ])
        await db_session.commit()

        for needle, expected_context in (
            (path, path),
            (table_name, table_name),
            (platform_admin.email, path),
        ):
            response = e2e_client.get(
                "/api/audit",
                headers=platform_admin.headers,
                params={"search": needle},
            )
            assert response.status_code == 200, response.text
            assert any(
                entry["details"] and expected_context in str(entry["details"])
                for entry in response.json()["entries"]
            )

    @pytest.mark.asyncio
    async def test_list_returns_impersonation_provenance(self, e2e_client, platform_admin, db_session):
        resource_id, session_id = uuid4(), uuid4()
        db_session.add(
            AuditLog(
                user_id=platform_admin.user_id,
                impersonated_by_user_id=platform_admin.user_id,
                impersonation_session_id=session_id,
                action="test.impersonation.audit",
                resource_type="test",
                resource_id=resource_id,
                outcome="success",
                source="http",
            )
        )
        await db_session.commit()

        response = e2e_client.get("/api/audit?action=test.impersonation.", headers=platform_admin.headers)

        assert response.status_code == 200, response.text
        [entry] = [row for row in response.json()["entries"] if row["resource_id"] == str(resource_id)]
        assert entry["impersonation_session_id"] == str(session_id)
        assert entry["actor"]["impersonated_by_user_id"] == str(platform_admin.user_id)
        assert entry["actor"]["impersonated_by_email"] == platform_admin.email
        assert entry["actor"]["impersonated_by_name"] == platform_admin.name


@pytest.mark.e2e
class TestAuditLogPagination:
    """Pagination uses a continuation token."""

    def test_limit_caps_results(self, e2e_client, platform_admin):
        resp = e2e_client.get("/api/audit?limit=1", headers=platform_admin.headers)
        assert resp.status_code == 200
        body = resp.json()
        assert len(body["entries"]) <= 1


    @pytest.mark.asyncio
    async def test_workflow_filter_pages_across_actions(self, e2e_client, platform_admin, db_session):
        workflow_id = str(uuid4())
        created_at = datetime.now(timezone.utc)
        ids = sorted([uuid4() for _ in range(3)], reverse=True)
        unrelated_id, malformed_id = uuid4(), uuid4()
        db_session.add_all([
            AuditLog(id=ids[0], created_at=created_at, action="access.check", details={"workflow_id": workflow_id}),
            AuditLog(id=ids[1], created_at=created_at, action="access.check_gap", details={"workflow_id": workflow_id}),
            AuditLog(id=ids[2], created_at=created_at, action="workflow.execute", details={"workflow_id": workflow_id}),
            AuditLog(id=unrelated_id, created_at=created_at, action="access.check", details={"workflow_id": str(uuid4())}),
            AuditLog(id=malformed_id, created_at=created_at, action="test.metadata", details={"workflow_id": "?" * 5000}),
        ])
        await db_session.commit()

        try:
            params = {"workflow_id": workflow_id, "limit": 2}
            first = e2e_client.get("/api/audit", headers=platform_admin.headers, params=params)
            assert first.status_code == 200, first.text
            body = first.json()
            assert [UUID(row["id"]) for row in body["entries"]] == ids[:2]
            second = e2e_client.get(
                "/api/audit", headers=platform_admin.headers,
                params={**params, "continuation_token": body["continuation_token"]},
            )
            assert second.status_code == 200, second.text
            assert [UUID(row["id"]) for row in second.json()["entries"]] == ids[2:]
        finally:
            await db_session.execute(delete(AuditLog).where(AuditLog.id.in_([*ids, unrelated_id, malformed_id])))
            await db_session.commit()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_audit_log_time_range(e2e_client, platform_admin, db_session):
    entry = AuditLog(
        action=f"test.time-range.{uuid4().hex}",
        created_at=datetime(2026, 9, 1, 12, tzinfo=timezone.utc),
    )
    db_session.add(entry)
    await db_session.commit()

    try:
        for start, end in (
            ("2026-09-01T11:59:00Z", "2026-09-01T12:01:00Z"),
            ("2026-09-01T16:59:00+05:00", "2026-09-01T17:01:00+05:00"),
            ("2026-09-01T11:59:00", "2026-09-01T12:01:00"),
            ("2026-09-01", "2026-09-02"),
        ):
            response = e2e_client.get(
                "/api/audit",
                headers=platform_admin.headers,
                params={"action": entry.action, "start_date": start, "end_date": end},
            )
            assert response.status_code == 200, response.text
            assert [row["id"] for row in response.json()["entries"]] == [str(entry.id)], start

        # The offset must be honored: 17:01+05:00 is 12:01Z, after the entry.
        for start, end in (
            ("2026-09-01T12:01:00Z", "2026-09-01T13:00:00Z"),
            ("2026-09-01T17:01:00+05:00", "2026-09-01T18:00:00+05:00"),
        ):
            response = e2e_client.get(
                "/api/audit",
                headers=platform_admin.headers,
                params={"action": entry.action, "start_date": start, "end_date": end},
            )
            assert response.status_code == 200, response.text
            assert response.json()["entries"] == [], start
    finally:
        await db_session.execute(delete(AuditLog).where(AuditLog.id == entry.id))
        await db_session.commit()


@pytest.mark.e2e
class TestAuditLogRetentionWindow:
    """The list states how far back the database goes."""

    def test_list_reports_retention_window(self, e2e_client, platform_admin):
        resp = e2e_client.get("/api/audit?limit=1", headers=platform_admin.headers)
        assert resp.status_code == 200
        retention = resp.json()["retention"]
        assert retention["hot_days"] == 30
        assert retention["archive_days"] == 365
        datetime.fromisoformat(retention["oldest_in_database"])
