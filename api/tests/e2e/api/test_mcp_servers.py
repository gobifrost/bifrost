"""E2E tests for the MCP server templates router.

Covers list / create / get / patch / delete and the discovery endpoint
against an unreachable URL (the discovery helper returns ``None`` on
network failure, which is the negative path).

The discovery happy-path (real well-known JSON parsed into form fields)
is exercised in ``tests/unit/services/test_mcp_client_discovery.py`` —
the cross-process e2e runner cannot mock into the API container.
"""

from __future__ import annotations

import asyncio
from uuid import UUID, uuid4

import pytest

from tests.e2e.fixtures.run_as import create_person, ok


@pytest.mark.e2e
class TestMCPServersCRUD:
    """Server-template CRUD."""

    @pytest.fixture
    def server(self, e2e_client, platform_admin):
        """Create a platform-level server template; clean up after."""
        name = f"e2e_mcp_server_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/mcp-servers",
            headers=platform_admin.headers,
            json={
                "name": name,
                "server_url": "https://example.com/mcp",
                "is_active": True,
            },
        )
        assert response.status_code == 201, f"Create failed: {response.text}"
        server = response.json()
        yield server
        e2e_client.delete(
            f"/api/mcp-servers/{server['id']}?hard=true",
            headers=platform_admin.headers,
        )

    def test_create_server(self, e2e_client, platform_admin):
        name = f"e2e_create_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/mcp-servers",
            headers=platform_admin.headers,
            json={
                "name": name,
                "server_url": "https://example.com/mcp",
            },
        )
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["name"] == name
        assert body["server_url"] == "https://example.com/mcp"
        assert body["is_active"] is True
        assert body["organization_id"] is None
        assert body["connections"] == []

        # cleanup
        e2e_client.delete(
            f"/api/mcp-servers/{body['id']}?hard=true",
            headers=platform_admin.headers,
        )

    def test_create_server_requires_admin(self, e2e_client, org1_user):
        response = e2e_client.post(
            "/api/mcp-servers",
            headers=org1_user.headers,
            json={
                "name": f"e2e_unauth_{uuid4().hex[:8]}",
                "server_url": "https://example.com/mcp",
            },
        )
        assert response.status_code == 403, response.text

    def test_create_server_rejects_oauth_provider_id(
        self, e2e_client, platform_admin
    ):
        """OAuth providers must be created inline with the MCP server."""
        owner = e2e_client.post(
            "/api/mcp-servers",
            headers=platform_admin.headers,
            json={
                "name": f"e2e_provider_owner_{uuid4().hex[:8]}",
                "server_url": "https://example.com/mcp",
                "oauth_provider": {
                    "oauth_flow_type": "client_credentials",
                    "token_url": "https://example.com/oauth/token",
                },
            },
        )
        assert owner.status_code == 201, owner.text
        try:
            response = e2e_client.post(
                "/api/mcp-servers",
                headers=platform_admin.headers,
                json={
                    "name": f"e2e_reject_provider_id_{uuid4().hex[:8]}",
                    "server_url": "https://example.com/mcp",
                    "oauth_provider_id": owner.json()["oauth_provider_id"],
                },
            )
            if response.status_code == 201:
                e2e_client.delete(
                    f"/api/mcp-servers/{response.json()['id']}?hard=true",
                    headers=platform_admin.headers,
                )
            assert response.status_code == 422, response.text
        finally:
            e2e_client.delete(
                f"/api/mcp-servers/{owner.json()['id']}?hard=true",
                headers=platform_admin.headers,
            )

    def test_list_servers_admin_sees_all(self, e2e_client, platform_admin, server):
        response = e2e_client.get(
            "/api/mcp-servers",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, response.text
        names = [s["name"] for s in response.json()]
        assert server["name"] in names

    def test_list_servers_org_user_sees_platform_level(
        self, e2e_client, org1_user, server
    ):
        """Platform-level (org_id NULL) templates are visible to org users."""
        response = e2e_client.get(
            "/api/mcp-servers",
            headers=org1_user.headers,
        )
        assert response.status_code == 200, response.text
        names = [s["name"] for s in response.json()]
        assert server["name"] in names

    def test_get_server(self, e2e_client, platform_admin, server):
        response = e2e_client.get(
            f"/api/mcp-servers/{server['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["id"] == server["id"]
        assert body["connections"] == []

    def test_get_server_404(self, e2e_client, platform_admin):
        response = e2e_client.get(
            f"/api/mcp-servers/{uuid4()}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 404

    def test_get_server_hides_other_orgs_connections_from_regular_users(
        self, e2e_client, platform_admin, org1_user, org2_user, org1, org2, server
    ):
        """A shared server template's connections are per-org secrets-bearing
        rows; a regular user must only see their own org's connection, never
        another org's — even though the template itself is shared/global."""
        conn1 = e2e_client.post(
            "/api/mcp-connections",
            headers=platform_admin.headers,
            json={
                "server_id": server["id"],
                "organization_id": str(org1["id"]),
                "client_id": "org1-client",
                "client_secret": "org1-secret",
            },
        )
        assert conn1.status_code == 201, conn1.text
        conn2 = e2e_client.post(
            "/api/mcp-connections",
            headers=platform_admin.headers,
            json={
                "server_id": server["id"],
                "organization_id": str(org2["id"]),
                "client_id": "org2-client",
                "client_secret": "org2-secret",
            },
        )
        assert conn2.status_code == 201, conn2.text

        try:
            # Platform admin sees both connections.
            admin_view = e2e_client.get(
                f"/api/mcp-servers/{server['id']}",
                headers=platform_admin.headers,
            )
            assert admin_view.status_code == 200, admin_view.text
            admin_org_ids = {
                c["organization_id"] for c in admin_view.json()["connections"]
            }
            assert admin_org_ids == {str(org1["id"]), str(org2["id"])}

            # org1_user sees only org1's connection.
            org1_view = e2e_client.get(
                f"/api/mcp-servers/{server['id']}",
                headers=org1_user.headers,
            )
            assert org1_view.status_code == 200, org1_view.text
            org1_connections = org1_view.json()["connections"]
            assert [c["organization_id"] for c in org1_connections] == [str(org1["id"])]

            # org2_user sees only org2's connection.
            org2_view = e2e_client.get(
                f"/api/mcp-servers/{server['id']}",
                headers=org2_user.headers,
            )
            assert org2_view.status_code == 200, org2_view.text
            org2_connections = org2_view.json()["connections"]
            assert [c["organization_id"] for c in org2_connections] == [str(org2["id"])]
        finally:
            e2e_client.delete(
                f"/api/mcp-connections/{conn1.json()['id']}",
                headers=platform_admin.headers,
            )
            e2e_client.delete(
                f"/api/mcp-connections/{conn2.json()['id']}",
                headers=platform_admin.headers,
            )

    def test_update_server(self, e2e_client, platform_admin, server):
        response = e2e_client.patch(
            f"/api/mcp-servers/{server['id']}",
            headers=platform_admin.headers,
            json={"server_url": "https://updated.example.com/mcp", "is_active": False},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["server_url"] == "https://updated.example.com/mcp"
        assert body["is_active"] is False

    def test_update_server_requires_admin(self, e2e_client, org1_user, server):
        response = e2e_client.patch(
            f"/api/mcp-servers/{server['id']}",
            headers=org1_user.headers,
            json={"server_url": "https://hax.example.com/mcp"},
        )
        assert response.status_code == 403

    def test_scope_move_requires_destination_access(
        self, e2e_client, platform_admin, org1, org2, async_session_factory,
    ):
        admin = platform_admin.headers
        tag = uuid4().hex[:8]
        role = ok(
            e2e_client.post("/api/roles", headers=admin, json={"name": f"MCP Editor {tag}"}),
            201,
        )

        async def grant_template_write() -> None:
            from src.core.database import close_db
            from src.models.orm.users import RolePermission

            try:
                async with async_session_factory() as session:
                    session.add(RolePermission(role_id=UUID(role["id"]), permission="mcp.readwrite"))
                    await session.commit()
            finally:
                await close_db()

        asyncio.run(grant_template_write())
        editor = create_person(
            e2e_client, admin, org1, tag, "mcp-editor",
            additional=[{
                "role_id": role["id"],
                "boundaries": [{"kind": "organization", "organization_id": org1["id"]}],
            }],
        )
        created = ok(
            e2e_client.post(
                "/api/mcp-servers",
                headers=admin,
                json={
                    "name": f"Scoped Template {tag}",
                    "server_url": "https://example.com/mcp",
                    "organization_id": org1["id"],
                },
            ),
            201,
        )
        path = f"/api/mcp-servers/{created['id']}"
        try:
            ok(e2e_client.patch(path, headers=editor.headers, json={"is_active": False}))
            for target in (org2["id"], None):
                response = e2e_client.patch(
                    path, headers=editor.headers, json={"organization_id": target},
                )
                assert response.status_code == 403, response.text
                persisted = ok(e2e_client.get(path, headers=admin))
                assert persisted["organization_id"] == org1["id"]
        finally:
            e2e_client.delete(f"{path}?hard=true", headers=admin)

    def test_authorized_scope_move_validates_and_updates_destination(
        self, e2e_client, platform_admin, org1, server,
    ):
        path = f"/api/mcp-servers/{server['id']}"
        headers = platform_admin.headers
        response = e2e_client.patch(
            path, headers=headers, json={"organization_id": str(uuid4())},
        )
        assert response.status_code == 422, response.text
        assert ok(e2e_client.get(path, headers=headers))["organization_id"] is None

        moved = ok(e2e_client.patch(path, headers=headers, json={"organization_id": org1["id"]}))
        assert moved["organization_id"] == org1["id"]
        restored = ok(e2e_client.patch(path, headers=headers, json={"organization_id": None}))
        assert restored["organization_id"] is None

    def test_update_server_rejects_oauth_provider_id(
        self, e2e_client, platform_admin, server
    ):
        """OAuth provider ownership cannot be reassigned after creation."""
        owner = e2e_client.post(
            "/api/mcp-servers",
            headers=platform_admin.headers,
            json={
                "name": f"e2e_provider_owner_{uuid4().hex[:8]}",
                "server_url": "https://example.com/mcp",
                "oauth_provider": {
                    "oauth_flow_type": "client_credentials",
                    "token_url": "https://example.com/oauth/token",
                },
            },
        )
        assert owner.status_code == 201, owner.text
        try:
            response = e2e_client.patch(
                f"/api/mcp-servers/{server['id']}",
                headers=platform_admin.headers,
                json={"oauth_provider_id": owner.json()["oauth_provider_id"]},
            )
            assert response.status_code == 422, response.text
        finally:
            e2e_client.delete(
                f"/api/mcp-servers/{owner.json()['id']}?hard=true",
                headers=platform_admin.headers,
            )

    def test_soft_delete_marks_inactive(self, e2e_client, platform_admin):
        # Create then soft-delete
        name = f"e2e_softdel_{uuid4().hex[:8]}"
        create = e2e_client.post(
            "/api/mcp-servers",
            headers=platform_admin.headers,
            json={"name": name, "server_url": "https://example.com/mcp"},
        )
        assert create.status_code == 201
        server_id = create.json()["id"]

        delete = e2e_client.delete(
            f"/api/mcp-servers/{server_id}",
            headers=platform_admin.headers,
        )
        assert delete.status_code == 204

        # Still exists with is_active=False
        get = e2e_client.get(
            f"/api/mcp-servers/{server_id}",
            headers=platform_admin.headers,
        )
        assert get.status_code == 200
        assert get.json()["is_active"] is False

        # active_only=true filters it out of list
        listing = e2e_client.get(
            "/api/mcp-servers?active_only=true",
            headers=platform_admin.headers,
        )
        ids = [s["id"] for s in listing.json()]
        assert server_id not in ids

        # active_only=false includes it
        listing_all = e2e_client.get(
            "/api/mcp-servers?active_only=false",
            headers=platform_admin.headers,
        )
        ids_all = [s["id"] for s in listing_all.json()]
        assert server_id in ids_all

        # Cleanup
        e2e_client.delete(
            f"/api/mcp-servers/{server_id}?hard=true",
            headers=platform_admin.headers,
        )

    def test_hard_delete_removes_row(self, e2e_client, platform_admin):
        name = f"e2e_harddel_{uuid4().hex[:8]}"
        create = e2e_client.post(
            "/api/mcp-servers",
            headers=platform_admin.headers,
            json={"name": name, "server_url": "https://example.com/mcp"},
        )
        assert create.status_code == 201
        server_id = create.json()["id"]

        delete = e2e_client.delete(
            f"/api/mcp-servers/{server_id}?hard=true",
            headers=platform_admin.headers,
        )
        assert delete.status_code == 204

        get = e2e_client.get(
            f"/api/mcp-servers/{server_id}",
            headers=platform_admin.headers,
        )
        assert get.status_code == 404


@pytest.mark.e2e
class TestMCPServerDiscover:
    """Discovery endpoint negative path (positive path is unit-tested).

    A refused loopback connection exercises the discovery helper's connection
    failure path without spending ten seconds exhausting two network timeouts.
    """

    def test_discover_returns_null_when_endpoint_unreachable(
        self, e2e_client, platform_admin
    ):
        # Port 1 is intentionally not exposed by the API container. A refused
        # local connection is deterministic and reaches the same httpx failure
        # handling as a remote endpoint that cannot be reached.
        response = e2e_client.post(
            "/api/mcp-servers/discover",
            headers=platform_admin.headers,
            json={"server_url": "http://127.0.0.1:1/mcp"},
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"metadata": None}

    def test_discover_requires_admin(self, e2e_client, org1_user):
        response = e2e_client.post(
            "/api/mcp-servers/discover",
            headers=org1_user.headers,
            json={"server_url": "https://example.com/mcp"},
        )
        assert response.status_code == 403
