"""
E2E tests for role management.

Tests role CRUD operations and user assignment.
"""

import pytest


@pytest.mark.asyncio
async def test_platform_admin_membership_removal_updates_user(
    e2e_client, platform_admin, db_session
):
    from uuid import uuid4
    from sqlalchemy import delete, select
    from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID
    from shared.sdk_users import set_platform_admin
    from src.core.constants import PROVIDER_ORG_ID
    from src.models import User

    target = User(email=f"membership-{uuid4()}@example.com", name="Membership test",
                  organization_id=PROVIDER_ORG_ID, is_superuser=False)
    db_session.add(target)
    await db_session.flush()
    await set_platform_admin(db_session, target, True, assigned_by="test")
    target_id = target.id
    await db_session.commit()
    try:
        response = e2e_client.delete(
            f"/api/roles/{PLATFORM_ADMIN_ROLE_ID}/users/{target_id}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 204, response.text
        db_session.expire_all()
        stored = await db_session.scalar(select(User).where(User.id == target_id))
        assert stored is not None and stored.is_superuser is False
    finally:
        await db_session.execute(delete(User).where(User.id == target_id))
        await db_session.commit()


@pytest.mark.e2e
class TestRoleCRUD:
    """Test role CRUD operations."""

    @pytest.fixture
    def test_role(self, e2e_client, platform_admin):
        """Create a test role and clean up after."""
        response = e2e_client.post(
            "/api/roles",
            headers=platform_admin.headers,
            json={
                "name": "E2E Test Role",
                "description": "Role for E2E testing",
            },
        )
        assert response.status_code == 201, f"Create role failed: {response.text}"
        role = response.json()

        yield role

        # Cleanup
        e2e_client.delete(
            f"/api/roles/{role['id']}",
            headers=platform_admin.headers,
        )

    def test_create_role(self, e2e_client, platform_admin):
        """Platform admin can create a role."""
        response = e2e_client.post(
            "/api/roles",
            headers=platform_admin.headers,
            json={
                "name": "Form Submitter",
                "description": "Can submit specific forms",
            },
        )
        assert response.status_code == 201, f"Create role failed: {response.text}"
        role = response.json()
        assert role["name"] == "Form Submitter"
        assert "id" in role

        # Cleanup
        e2e_client.delete(
            f"/api/roles/{role['id']}",
            headers=platform_admin.headers,
        )

    def test_list_roles(self, e2e_client, platform_admin, test_role):
        """Users can list roles."""
        response = e2e_client.get(
            "/api/roles",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"List roles failed: {response.text}"
        roles = response.json()
        assert isinstance(roles, list)
        role_names = [r["name"] for r in roles]
        assert "E2E Test Role" in role_names

    def test_role_listing_supports_server_pagination_search_and_sort(
        self, e2e_client, platform_admin
    ):
        created = []
        try:
            for name in ["Paged role Alpha", "Paged role Bravo"]:
                response = e2e_client.post(
                    "/api/roles",
                    headers=platform_admin.headers,
                    json={"name": name, "description": "pagination boundary"},
                )
                assert response.status_code == 201, response.text
                created.append(response.json()["id"])

            first = e2e_client.get(
                "/api/roles",
                headers=platform_admin.headers,
                params={
                    "search": "Paged role",
                    "sort_by": "name",
                    "sort_direction": "asc",
                    "limit": 1,
                    "offset": 0,
                },
            )
            assert first.status_code == 200, first.text
            assert first.headers["X-Total-Count"] == "2"
            assert [role["name"] for role in first.json()] == ["Paged role Alpha"]
            assert first.json()[0]["consumer_counts"]["users"] == 0

            second = e2e_client.get(
                "/api/roles",
                headers=platform_admin.headers,
                params={
                    "search": "Paged role",
                    "sort_by": "name",
                    "sort_direction": "asc",
                    "limit": 1,
                    "offset": 1,
                },
            )
            assert [role["name"] for role in second.json()] == ["Paged role Bravo"]
        finally:
            for role_id in created:
                e2e_client.delete(
                    f"/api/roles/{role_id}", headers=platform_admin.headers
                )

    def test_assign_role_to_user(
        self, e2e_client, platform_admin, org1_user, org2_user, test_role
    ):
        """Platform admin can assign role to user."""
        response = e2e_client.post(
            f"/api/roles/{test_role['id']}/users",
            headers=platform_admin.headers,
            json={
                "user_ids": [
                    str(org1_user.user_id),
                    str(org2_user.user_id),
                ]
            },
        )
        # Accept 200, 201, or 204
        assert response.status_code in [200, 201, 204], \
            f"Assign role failed: {response.status_code} - {response.text}"

        assigned = e2e_client.get(
            f"/api/roles/{test_role['id']}/users",
            headers=platform_admin.headers,
            params={"limit": 1, "offset": 0},
        )
        assert assigned.status_code == 200, assigned.text
        first_page = assigned.json()
        assert first_page["total"] == 2
        assert len(first_page["users"]) == 1
        assert first_page["user_ids"] == [first_page["users"][0]["id"]]
        assert first_page["users"][0]["name"] == org1_user.name
        assert first_page["users"][0]["organization_name"] == "Bifrost Dev Org"

        second = e2e_client.get(
            f"/api/roles/{test_role['id']}/users",
            headers=platform_admin.headers,
            params={"limit": 1, "offset": 1},
        )
        assert second.status_code == 200, second.text
        assert second.json()["total"] == 2
        assert second.json()["users"][0]["name"] == org2_user.name

        searched = e2e_client.get(
            f"/api/roles/{test_role['id']}/users",
            headers=platform_admin.headers,
            params={"search": org2_user.email, "limit": 25, "offset": 0},
        )
        assert searched.status_code == 200, searched.text
        assert searched.json()["total"] == 1
        assert searched.json()["users"][0]["email"] == org2_user.email

    def test_role_membership_changes_write_audit_events(
        self, e2e_client, platform_admin, org1_user, test_role
    ):
        role_id = test_role["id"]
        user_id = str(org1_user.user_id)
        members = f"/api/roles/{role_id}/users"
        headers = platform_admin.headers

        assigned = e2e_client.post(members, headers=headers, json={"user_ids": [user_id]})
        assert assigned.status_code == 204, assigned.text
        removed = e2e_client.delete(f"{members}/{user_id}", headers=headers)
        assert removed.status_code == 204, removed.text

        response = e2e_client.get("/api/audit", headers=headers, params={"action": "role.user"})
        assert response.status_code == 200, response.text
        events = {
            entry["action"]: entry["details"]
            for entry in response.json()["entries"]
            if entry["resource_id"] == role_id
        }
        assert events == {
            "role.user_assigned": {"user_ids": [user_id]},
            "role.user_unassigned": {"user_id": user_id},
        }

    def test_assign_role_to_system_account_refused(
        self, e2e_client, platform_admin, test_role
    ):
        """The system (sentinel) account can never be assigned a role."""
        from src.core.constants import SYSTEM_USER_ID

        response = e2e_client.post(
            f"/api/roles/{test_role['id']}/users",
            headers=platform_admin.headers,
            json={"user_ids": [SYSTEM_USER_ID]},
        )
        assert response.status_code == 422, response.text
        assert "system account" in response.text.lower()

        assigned = e2e_client.get(
            f"/api/roles/{test_role['id']}/users",
            headers=platform_admin.headers,
        )
        assert assigned.status_code == 200, assigned.text
        assert SYSTEM_USER_ID not in assigned.json()["user_ids"]

    def test_delete_assigned_role_cascades(
        self, e2e_client, platform_admin, org1_user, test_role
    ):
        """The HTTP and local shared service can delete an assigned role."""
        role_id = test_role["id"]
        assigned = e2e_client.post(
            f"/api/roles/{role_id}/users",
            headers=platform_admin.headers,
            json={"user_ids": [str(org1_user.user_id)]},
        )
        assert assigned.status_code == 204, assigned.text

        deleted = e2e_client.delete(
            f"/api/roles/{role_id}", headers=platform_admin.headers
        )
        assert deleted.status_code == 204, deleted.text
        missing = e2e_client.get(
            f"/api/roles/{role_id}", headers=platform_admin.headers
        )
        assert missing.status_code == 404, missing.text


@pytest.mark.e2e
class TestRoleAccess:
    """Test role access control."""

    def test_org_user_cannot_create_roles(self, e2e_client, org1_user):
        """Org user should not be able to create roles."""
        response = e2e_client.post(
            "/api/roles",
            headers=org1_user.headers,
            json={
                "name": "Unauthorized Role",
                "description": "Should not be created",
            },
        )
        assert response.status_code == 403
