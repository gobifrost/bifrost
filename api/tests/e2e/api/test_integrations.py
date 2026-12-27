"""
E2E tests for Integrations API.

Tests CRUD operations for integrations and integration mappings.
Tests OAuth configuration and authorization endpoints.
"""

import asyncio
import json

import pytest
import pytest_asyncio
from uuid import UUID, uuid4
from sqlalchemy import select

from src.models.orm import Config, IntegrationMapping, OAuthProvider, OAuthToken


async def _set_role_permissions(
    session_factory, role_id: str, permissions: frozenset[str]
) -> None:
    from src.services.role_permissions import set_role_permissions

    async with session_factory() as session:
        await set_role_permissions(
            session,
            role_id=UUID(role_id),
            permissions=permissions,
        )
        await session.commit()


def _sdk_get(e2e_client, headers, *, name, org_id=None):
    """Read merged integration data via the live, org-scoped SDK endpoint.

    Replaces the former GET /api/integrations/sdk/{name}?org_id= calls (that
    endpoint was DELETED — EXT-1 NEW-H — for taking org_id as a free,
    unchecked Query param). POST /api/sdk/integrations/get goes through
    _resolve_sdk_org_id and returns the same merged ``config`` + ``entity_id``;
    ``scope`` is the org UUID (a bypass platform_admin may target any org).
    """
    body = {"name": name}
    if org_id is not None:
        body["scope"] = str(org_id)
    return e2e_client.post(
        "/api/sdk/integrations/get", headers=headers, json=body
    )


@pytest.mark.e2e
class TestIntegrationsCRUD:
    """Test Integration CRUD operations."""

    @pytest.fixture
    def integration(self, e2e_client, platform_admin):
        """Create an integration and clean up after."""
        integration_name = f"e2e_test_integration_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={
                "name": integration_name,
                "config_schema": [
                    {
                        "key": "api_endpoint",
                        "type": "string",
                        "required": True,
                        "description": "API endpoint URL",
                    }
                ],
            },
        )
        assert response.status_code == 201, f"Create integration failed: {response.text}"
        integration = response.json()

        yield integration

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    def test_create_integration(self, e2e_client, platform_admin):
        """Platform admin can create an integration."""
        integration_name = f"e2e_create_test_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={
                "name": integration_name,
                "config_schema": [
                    {
                        "key": "tenant_id",
                        "type": "string",
                        "required": True,
                        "description": "Tenant ID",
                    }
                ],
            },
        )
        assert response.status_code == 201, f"Create failed: {response.text}"
        integration = response.json()
        assert integration["name"] == integration_name
        assert integration["config_schema"] is not None
        assert len(integration["config_schema"]) == 1
        assert integration["is_deleted"] is False

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    def test_list_integrations(self, e2e_client, platform_admin, integration):
        """Platform admin can list integrations."""
        response = e2e_client.get(
            "/api/integrations",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"List failed: {response.text}"
        data = response.json()
        integrations = data.get("items", data)
        assert isinstance(integrations, list)
        names = [i["name"] for i in integrations]
        assert integration["name"] in names

    def test_get_integration(self, e2e_client, platform_admin, integration):
        """Platform admin can get integration by ID."""
        response = e2e_client.get(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"Get failed: {response.text}"
        data = response.json()
        assert data["id"] == integration["id"]
        assert data["name"] == integration["name"]

    def test_get_integration_by_name(self, e2e_client, platform_admin, integration):
        """Platform admin can get integration by name."""
        response = e2e_client.get(
            f"/api/integrations/by-name/{integration['name']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"Get by name failed: {response.text}"
        data = response.json()
        assert data["id"] == integration["id"]
        assert data["name"] == integration["name"]

    def test_update_integration(self, e2e_client, platform_admin, integration):
        """Platform admin can update an integration."""
        new_name = f"updated_{integration['name']}"
        response = e2e_client.put(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
            json={
                "name": new_name,
            },
        )
        assert response.status_code == 200, f"Update failed: {response.text}"
        updated = response.json()
        assert updated["name"] == new_name

    def test_notes_persist_export_import_and_clear(self, e2e_client, platform_admin):
        """Notes round-trip through the live REST and archive surfaces."""
        name = f"e2e_notes_{uuid4().hex[:8]}"
        created = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": name, "notes": "## Prepare\n\nCreate an API key."},
        )
        assert created.status_code == 201, created.text
        integration = created.json()
        try:
            assert integration["notes"] == "## Prepare\n\nCreate an API key."

            exported = e2e_client.post(
                "/api/export-import/export/integrations",
                headers=platform_admin.headers,
                json={"ids": [integration["id"]]},
            )
            assert exported.status_code == 200, exported.text
            archive = exported.json()
            assert len(archive["items"]) == 1
            assert archive["items"][0]["name"] == name
            assert archive["items"][0]["notes"] == "## Prepare\n\nCreate an API key."

            cleared = e2e_client.put(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
                json={"notes": None},
            )
            assert cleared.status_code == 200, cleared.text
            assert cleared.json()["notes"] is None

            multipart_headers = {
                key: value
                for key, value in platform_admin.headers.items()
                if key.lower() != "content-type"
            }
            restored = e2e_client.post(
                "/api/export-import/import/integrations",
                headers=multipart_headers,
                data={"replace_existing": "true"},
                files={"file": ("integrations.json", exported.content, "application/json")},
            )
            assert restored.status_code == 200, restored.text
            fetched = e2e_client.get(
                f"/api/integrations/{integration['id']}", headers=platform_admin.headers
            )
            assert fetched.status_code == 200, fetched.text
            assert fetched.json()["notes"] == "## Prepare\n\nCreate an API key."

            # An archive from an older server must not erase current notes.
            archive["items"][0].pop("notes")
            legacy_import = e2e_client.post(
                "/api/export-import/import/integrations",
                headers=multipart_headers,
                data={"replace_existing": "true"},
                files={"file": ("legacy.json", json.dumps(archive), "application/json")},
            )
            assert legacy_import.status_code == 200, legacy_import.text
            assert legacy_import.json()["updated"] == 1
            assert legacy_import.json()["errors"] == 0
            retained = e2e_client.get(
                f"/api/integrations/{integration['id']}", headers=platform_admin.headers
            )
            assert retained.status_code == 200, retained.text
            assert retained.json()["notes"] == "## Prepare\n\nCreate an API key."

            archive["items"][0]["notes"] = None
            cleared_import = e2e_client.post(
                "/api/export-import/import/integrations",
                headers=multipart_headers,
                data={"replace_existing": "true"},
                files={"file": ("clear.json", json.dumps(archive), "application/json")},
            )
            assert cleared_import.status_code == 200, cleared_import.text
            assert cleared_import.json()["updated"] == 1
            cleared_again = e2e_client.get(
                f"/api/integrations/{integration['id']}", headers=platform_admin.headers
            )
            assert cleared_again.status_code == 200, cleared_again.text
            assert cleared_again.json()["notes"] is None
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}", headers=platform_admin.headers
            )

    def test_delete_integration(self, e2e_client, platform_admin):
        """Platform admin can soft-delete an integration."""
        # Create an integration to delete
        integration_name = f"e2e_delete_test_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert response.status_code == 201
        integration = response.json()

        # Delete it
        response = e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 204, f"Delete failed: {response.text}"

        # Verify it's soft-deleted (not in normal list)
        response = e2e_client.get(
            "/api/integrations",
            headers=platform_admin.headers,
        )
        integrations = response.json().get("items", response.json())
        ids = [i["id"] for i in integrations]
        assert integration["id"] not in ids

    async def test_delete_integration_removes_oauth_credentials(
        self, e2e_client, platform_admin, org1, db_session
    ):
        """Deleting an integration removes its OAuth provider and tokens so
        the refresh scheduler stops refreshing them."""
        create = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": f"e2e_delete_oauth_{uuid4().hex[:8]}"},
        )
        assert create.status_code == 201, create.text
        integration_id = UUID(create.json()["id"])
        org_id = UUID(str(org1["id"]))

        provider = OAuthProvider(
            provider_name=f"e2e_delete_oauth_{uuid4().hex[:6]}",
            oauth_flow_type="authorization_code",
            client_id="client",
            encrypted_client_secret=b"secret",
            token_url="https://login.example.com/token",
            integration_id=integration_id,
        )
        db_session.add(provider)
        await db_session.flush()
        token = OAuthToken(
            provider_id=provider.id,
            organization_id=org_id,
            encrypted_access_token=b"access",
            encrypted_refresh_token=b"refresh",
        )
        db_session.add(token)
        await db_session.flush()
        mapping = IntegrationMapping(
            integration_id=integration_id,
            organization_id=org_id,
            entity_id="tenant",
            oauth_token_id=token.id,
        )
        db_session.add(mapping)
        await db_session.commit()
        provider_id, token_id, mapping_id = provider.id, token.id, mapping.id

        response = e2e_client.delete(
            f"/api/integrations/{integration_id}", headers=platform_admin.headers
        )
        assert response.status_code == 204, response.text

        db_session.expunge_all()
        assert await db_session.get(OAuthProvider, provider_id) is None
        assert await db_session.get(OAuthToken, token_id) is None
        remaining_mapping = (
            await db_session.execute(
                select(IntegrationMapping).where(IntegrationMapping.id == mapping_id)
            )
        ).scalar_one()
        assert remaining_mapping.oauth_token_id is None

    async def test_recreate_soft_deleted_name_has_fresh_configuration_and_mappings(
        self, e2e_client, platform_admin, org1, db_session
    ):
        """A reused name is a new connection, never a credential revival."""
        name = f"e2e_recreate_deleted_{uuid4().hex[:8]}"
        create_old = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={
                "name": name,
                "config_schema": [
                    {"key": "old_endpoint", "type": "string", "required": True}
                ],
            },
        )
        assert create_old.status_code == 201, create_old.text
        old = create_old.json()
        old_id = old["id"]
        update_old = e2e_client.put(
            f"/api/integrations/{old_id}/config",
            headers=platform_admin.headers,
            json={"config": {"old_endpoint": "https://old.example"}},
        )
        assert update_old.status_code == 200, update_old.text
        create_old_mapping = e2e_client.post(
            f"/api/integrations/{old_id}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "old-tenant",
            },
        )
        assert create_old_mapping.status_code == 201, create_old_mapping.text

        delete_old = e2e_client.delete(
            f"/api/integrations/{old_id}", headers=platform_admin.headers
        )
        assert delete_old.status_code == 204, delete_old.text

        recreate = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={
                "name": name,
                "config_schema": [
                    {"key": "new_endpoint", "type": "string", "required": True}
                ],
            },
        )
        assert recreate.status_code == 201, recreate.text
        fresh = recreate.json()
        assert fresh["id"] != old_id
        assert {item["key"] for item in fresh["config_schema"]} == {"new_endpoint"}

        old_configs = (
            await db_session.execute(Config.__table__.select().where(Config.integration_id == old_id))
        ).all()
        fresh_configs = (
            await db_session.execute(Config.__table__.select().where(Config.integration_id == fresh["id"]))
        ).all()
        fresh_mappings = (
            await db_session.execute(
                IntegrationMapping.__table__.select().where(
                    IntegrationMapping.integration_id == fresh["id"]
                )
            )
        ).all()
        assert old_configs
        assert fresh_configs == []
        assert fresh_mappings == []

    def test_active_integration_name_remains_unique(self, e2e_client, platform_admin):
        name = f"e2e_active_name_{uuid4().hex[:8]}"
        create = e2e_client.post(
            "/api/integrations", headers=platform_admin.headers, json={"name": name}
        )
        assert create.status_code == 201, create.text

        duplicate = e2e_client.post(
            "/api/integrations", headers=platform_admin.headers, json={"name": name}
        )
        assert duplicate.status_code == 409, duplicate.text


@pytest.mark.e2e
class TestIntegrationSchemaRemovalGuard:
    """PUT /api/integrations/{id} refuses to drop config-schema keys that
    have saved Config values, unless ?force_remove_keys=true."""

    @pytest.fixture
    def integration_two_keys(self, e2e_client, platform_admin):
        name = f"e2e_schema_guard_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={
                "name": name,
                "config_schema": [
                    {"key": "endpoint", "type": "string", "required": True},
                    {"key": "timeout", "type": "string", "required": False},
                ],
            },
        )
        assert response.status_code == 201, response.text
        return response.json()

    def test_409_when_removed_key_has_saved_value(
        self, e2e_client, platform_admin, integration_two_keys
    ):
        integration_id = integration_two_keys["id"]
        # Set a default value for the "timeout" key (which we'll then drop).
        set_resp = e2e_client.put(
            f"/api/integrations/{integration_id}/config",
            headers=platform_admin.headers,
            json={"config": {"endpoint": "https://example.com", "timeout": "30"}},
        )
        assert set_resp.status_code == 200, set_resp.text

        response = e2e_client.put(
            f"/api/integrations/{integration_id}",
            headers=platform_admin.headers,
            json={
                "config_schema": [
                    {"key": "endpoint", "type": "string", "required": True},
                ],
            },
        )
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "integration_schema_removal_requires_confirmation"
        assert detail["removed_keys"] == ["timeout"]
        assert detail["affected_config_values"] >= 1

    def test_200_with_force_remove_keys(
        self, e2e_client, platform_admin, integration_two_keys
    ):
        integration_id = integration_two_keys["id"]
        set_resp = e2e_client.put(
            f"/api/integrations/{integration_id}/config",
            headers=platform_admin.headers,
            json={"config": {"endpoint": "https://example.com", "timeout": "30"}},
        )
        assert set_resp.status_code == 200, set_resp.text

        response = e2e_client.put(
            f"/api/integrations/{integration_id}",
            headers=platform_admin.headers,
            params={"force_remove_keys": "true"},
            json={
                "config_schema": [
                    {"key": "endpoint", "type": "string", "required": True},
                ],
            },
        )
        assert response.status_code == 200, response.text
        keys = {i["key"] for i in response.json().get("config_schema") or []}
        assert keys == {"endpoint"}

    def test_200_without_force_when_no_saved_values(
        self, e2e_client, platform_admin, integration_two_keys
    ):
        """Dropping a key with no saved Config values needs no confirmation."""
        integration_id = integration_two_keys["id"]

        response = e2e_client.put(
            f"/api/integrations/{integration_id}",
            headers=platform_admin.headers,
            json={
                "config_schema": [
                    {"key": "endpoint", "type": "string", "required": True},
                ],
            },
        )
        assert response.status_code == 200, response.text
        keys = {i["key"] for i in response.json().get("config_schema") or []}
        assert keys == {"endpoint"}


@pytest.mark.e2e
class TestIntegrationMappingsCRUD:
    """Test IntegrationMapping CRUD operations."""

    @pytest.fixture
    def integration_for_mapping(self, e2e_client, platform_admin):
        """Create an integration for mapping tests."""
        integration_name = f"e2e_mapping_integration_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name, "connection_fields": [{"key": "region", "label": "Region"}]},
        )
        assert response.status_code == 201
        integration = response.json()

        yield integration

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    @pytest.fixture
    def mapping(self, e2e_client, platform_admin, integration_for_mapping, org1):
        """Create a mapping and clean up after."""
        response = e2e_client.post(
            f"/api/integrations/{integration_for_mapping['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "tenant-12345",
                "entity_name": "Test Tenant",
            },
        )
        assert response.status_code == 201, f"Create mapping failed: {response.text}"
        mapping = response.json()

        yield mapping

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration_for_mapping['id']}/mappings/{mapping['id']}",
            headers=platform_admin.headers,
        )

    def test_create_mapping(self, e2e_client, platform_admin, integration_for_mapping, org1):
        """Platform admin can create an integration mapping."""
        response = e2e_client.post(
            f"/api/integrations/{integration_for_mapping['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "tenant-create-test",
                "entity_name": "Create Test Tenant",
                "connection_field_overrides": {"region": "north"},
            },
        )
        assert response.status_code == 201, f"Create failed: {response.text}"
        mapping = response.json()
        assert mapping["connection_field_overrides"] == {"region": "north"}
        assert mapping["entity_id"] == "tenant-create-test"
        assert mapping["entity_name"] == "Create Test Tenant"
        assert mapping["organization_id"] == str(org1["id"])

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration_for_mapping['id']}/mappings/{mapping['id']}",
            headers=platform_admin.headers,
        )

    def test_list_mappings(self, e2e_client, platform_admin, integration_for_mapping, mapping):
        """Platform admin can list integration mappings."""
        response = e2e_client.get(
            f"/api/integrations/{integration_for_mapping['id']}/mappings",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"List failed: {response.text}"
        data = response.json()
        mappings = data.get("items", data)
        assert isinstance(mappings, list)
        assert len(mappings) >= 1
        ids = [m["id"] for m in mappings]
        assert mapping["id"] in ids

    def test_get_mapping(self, e2e_client, platform_admin, integration_for_mapping, mapping):
        """Platform admin can get a mapping by ID."""
        response = e2e_client.get(
            f"/api/integrations/{integration_for_mapping['id']}/mappings/{mapping['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"Get failed: {response.text}"
        data = response.json()
        assert data["id"] == mapping["id"]
        assert data["entity_id"] == mapping["entity_id"]

    def test_get_mapping_by_org(self, e2e_client, platform_admin, integration_for_mapping, mapping, org1):
        """Platform admin can get a mapping by organization."""
        response = e2e_client.get(
            f"/api/integrations/{integration_for_mapping['id']}/mappings/by-org/{org1['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"Get by org failed: {response.text}"
        data = response.json()
        assert data["id"] == mapping["id"]
        assert data["organization_id"] == str(org1["id"])

    def test_update_mapping(self, e2e_client, platform_admin, integration_for_mapping, mapping):
        """Platform admin can update a mapping."""
        response = e2e_client.put(
            f"/api/integrations/{integration_for_mapping['id']}/mappings/{mapping['id']}",
            headers=platform_admin.headers,
            json={
                "entity_name": "Updated Tenant Name",
            },
        )
        assert response.status_code == 200, f"Update failed: {response.text}"
        updated = response.json()
        assert updated["entity_name"] == "Updated Tenant Name"

    def test_delete_mapping(self, e2e_client, platform_admin, integration_for_mapping, org1):
        """Platform admin can delete a mapping."""
        # Create a mapping to delete
        response = e2e_client.post(
            f"/api/integrations/{integration_for_mapping['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "tenant-delete-test",
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        # Delete it
        response = e2e_client.delete(
            f"/api/integrations/{integration_for_mapping['id']}/mappings/{mapping['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 204, f"Delete failed: {response.text}"

        # Verify it's gone
        response = e2e_client.get(
            f"/api/integrations/{integration_for_mapping['id']}/mappings/{mapping['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 404


@pytest.mark.e2e
class TestIntegrationsSDK:
    """Test Integration SDK endpoint."""

    @pytest.fixture
    def integration_with_mapping(self, e2e_client, platform_admin, org1):
        """Create an integration with a mapping for SDK tests."""
        integration_name = f"e2e_sdk_integration_{uuid4().hex[:8]}"

        # Create integration
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={
                "name": integration_name,
                "entity_id": "global-tenant-123",
                "entity_id_name": "Tenant ID",
                "config_schema": [
                    {
                        "key": "api_url",
                        "type": "string",
                        "required": False,
                        "default": "https://api.example.com",
                    }
                ],
            },
        )
        assert response.status_code == 201
        integration = response.json()

        # Create mapping
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "org-tenant-456",
                "entity_name": "Org Tenant",
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        yield {"integration": integration, "mapping": mapping, "org": org1}

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
            headers=platform_admin.headers,
        )
        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    def test_get_sdk_data(self, e2e_client, platform_admin, integration_with_mapping):
        """SDK endpoint returns integration data for an org."""
        integration = integration_with_mapping["integration"]
        org = integration_with_mapping["org"]

        response = _sdk_get(e2e_client, platform_admin.headers, name=integration['name'], org_id=org["id"])
        assert response.status_code == 200, f"Get SDK data failed: {response.text}"
        data = response.json()

        assert data["integration_id"] == integration["id"]
        assert data["entity_id"] == "org-tenant-456"  # From mapping
        assert "config" in data

    def test_get_sdk_data_not_found(self, e2e_client, platform_admin, org1):
        """The live SDK get endpoint returns null for a non-existent
        integration (the deleted /sdk/{name} endpoint 404'd; the replacement
        returns None/200 — a miss, not an error)."""
        response = _sdk_get(e2e_client, platform_admin.headers, name="nonexistent_integration", org_id=org1["id"])
        assert response.status_code == 200, response.text
        assert response.json() is None

    def test_get_sdk_data_no_mapping(self, e2e_client, platform_admin, org1):
        """With no org mapping, the live SDK get endpoint falls back to
        integration defaults (the deleted /sdk/{name} endpoint 404'd on a
        missing mapping; the replacement returns the integration-level
        defaults, which for a bare integration is an empty config)."""
        integration_name = f"e2e_no_mapping_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert response.status_code == 201
        integration = response.json()

        try:
            response = _sdk_get(e2e_client, platform_admin.headers, name=integration_name, org_id=org1["id"])
            assert response.status_code == 200, response.text
            data = response.json()
            assert data is not None
            assert data["config"] == {}
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )


@pytest.mark.e2e
class TestIntegrationOAuth:
    """Test Integration OAuth configuration and authorization endpoints."""

    @pytest_asyncio.fixture
    async def integration_with_oauth(self, e2e_client, platform_admin, db_session):
        """Create an integration with OAuth provider."""
        integration_name = f"e2e_oauth_integration_{uuid4().hex[:8]}"

        # Create integration
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={
                "name": integration_name,
                "config_schema": [
                    {
                        "key": "tenant_id",
                        "type": "string",
                        "required": True,
                    }
                ],
            },
        )
        assert response.status_code == 201
        integration = response.json()

        # Create OAuth provider directly in database
        from uuid import UUID
        integration_id = UUID(integration["id"])
        oauth_provider = OAuthProvider(
            provider_name="test_provider",
            display_name="Test OAuth Provider",
            oauth_flow_type="authorization_code",
            client_id="test-client-id",
            encrypted_client_secret=b"encrypted_secret",
            authorization_url="https://provider.example.com/authorize",
            token_url="https://provider.example.com/token",
            scopes=["read", "write"],
            redirect_uri="/api/oauth/callback/test_provider",
            integration_id=integration_id,
        )
        db_session.add(oauth_provider)
        await db_session.commit()

        yield {"integration": integration, "oauth_provider": oauth_provider}

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    def test_get_oauth_config(self, e2e_client, platform_admin, integration_with_oauth):
        """Platform admin can get OAuth configuration for an integration."""
        integration = integration_with_oauth["integration"]
        oauth_provider = integration_with_oauth["oauth_provider"]

        response = e2e_client.get(
            f"/api/integrations/{integration['id']}/oauth",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"Get OAuth config failed: {response.text}"
        data = response.json()

        assert data["provider_name"] == oauth_provider.provider_name
        assert data["display_name"] == oauth_provider.display_name
        assert data["oauth_flow_type"] == oauth_provider.oauth_flow_type
        assert data["client_id"] == oauth_provider.client_id
        assert data["authorization_url"] == oauth_provider.authorization_url
        assert data["token_url"] == oauth_provider.token_url
        assert data["scopes"] == oauth_provider.scopes

    def test_get_oauth_config_not_found(self, e2e_client, platform_admin):
        """Returns 404 if no OAuth config exists for integration."""
        # Create integration without OAuth provider
        integration_name = f"e2e_no_oauth_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert response.status_code == 201
        integration = response.json()

        try:
            response = e2e_client.get(
                f"/api/integrations/{integration['id']}/oauth",
                headers=platform_admin.headers,
            )
            assert response.status_code == 404
            assert "No OAuth configuration" in response.json()["detail"]
        finally:
            # Cleanup
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

    def test_get_oauth_authorize_url(
        self, e2e_client, platform_admin, integration_with_oauth
    ):
        """Platform admin can get OAuth authorization URL."""
        integration = integration_with_oauth["integration"]

        response = e2e_client.get(
            f"/api/integrations/{integration['id']}/oauth/authorize",
            headers=platform_admin.headers,
            params={"redirect_uri": "http://localhost:3000/callback"},
        )
        assert response.status_code == 200, f"Get authorize URL failed: {response.text}"
        data = response.json()

        assert "authorization_url" in data
        assert "state" in data
        assert "Redirect user" in data["message"]

        # Verify authorization URL contains expected parameters
        auth_url = data["authorization_url"]
        assert "https://provider.example.com/authorize?" in auth_url
        assert "client_id=test-client-id" in auth_url
        assert "response_type=code" in auth_url
        assert "state=" in auth_url
        assert "scope=read+write" in auth_url
        assert "redirect_uri=" in auth_url

    def test_get_oauth_authorize_url_missing_redirect_uri(
        self, e2e_client, platform_admin, integration_with_oauth
    ):
        """Returns 422 if redirect_uri is not provided."""
        integration = integration_with_oauth["integration"]

        response = e2e_client.get(
            f"/api/integrations/{integration['id']}/oauth/authorize",
            headers=platform_admin.headers,
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_get_oauth_authorize_url_client_credentials_flow(
        self, e2e_client, platform_admin, db_session
    ):
        """Returns 400 for client_credentials flow (no user authorization needed)."""
        integration_name = f"e2e_client_creds_{uuid4().hex[:8]}"

        # Create integration
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert response.status_code == 201
        integration = response.json()

        # Create OAuth provider with client_credentials flow (no authorization_url)
        from uuid import UUID
        integration_id = UUID(integration["id"])
        oauth_provider = OAuthProvider(
            provider_name="client_creds_provider",
            oauth_flow_type="client_credentials",
            client_id="test-client-id",
            encrypted_client_secret=b"encrypted_secret",
            token_url="https://provider.example.com/token",
            # No authorization_url for client_credentials flow
            integration_id=integration_id,
        )
        db_session.add(oauth_provider)
        await db_session.commit()

        try:
            response = e2e_client.get(
                f"/api/integrations/{integration['id']}/oauth/authorize",
                headers=platform_admin.headers,
                params={"redirect_uri": "http://localhost:3000/callback"},
            )
            assert response.status_code == 400
            assert "client_credentials" in response.json()["detail"]
        finally:
            # Cleanup
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )


@pytest.mark.e2e
class TestIntegrationConfig:
    """Test Integration config defaults and merging."""

    @pytest.fixture
    def integration_with_schema(self, e2e_client, platform_admin):
        """Create an integration with config schema for testing."""
        integration_name = f"e2e_config_test_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={
                "name": integration_name,
                "config_schema": [
                    {"key": "api_url", "type": "string", "required": True},
                    {"key": "timeout", "type": "int", "required": False},
                    {"key": "debug", "type": "bool", "required": False},
                ],
            },
        )
        assert response.status_code == 201
        integration = response.json()

        yield integration

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    def test_set_integration_config_defaults(self, e2e_client, platform_admin, integration_with_schema):
        """Platform admin can set integration-level config defaults."""
        integration = integration_with_schema

        # Set default config
        response = e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "api_url": "https://api.default.com",
                    "timeout": 30,
                    "debug": False,
                }
            },
        )
        assert response.status_code == 200, f"Set config failed: {response.text}"
        data = response.json()
        assert data["integration_id"] == integration["id"]
        assert data["config"]["api_url"] == "https://api.default.com"
        assert data["config"]["timeout"] == 30
        assert data["config"]["debug"] is False

    def test_get_integration_config_defaults(self, e2e_client, platform_admin, integration_with_schema):
        """Platform admin can get integration-level config defaults."""
        integration = integration_with_schema

        # Set default config first
        e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "api_url": "https://api.example.com",
                    "timeout": 60,
                }
            },
        )

        # Get default config
        response = e2e_client.get(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"Get config failed: {response.text}"
        data = response.json()
        assert data["integration_id"] == integration["id"]
        assert data["config"]["api_url"] == "https://api.example.com"
        assert data["config"]["timeout"] == 60

    def test_config_merging_defaults_with_overrides(self, e2e_client, platform_admin, integration_with_schema, org1):
        """Config merging: org overrides take precedence over defaults."""
        integration = integration_with_schema

        # Set integration defaults
        e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "api_url": "https://api.default.com",
                    "timeout": 30,
                    "debug": False,
                }
            },
        )

        # Create mapping with org-specific override
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "tenant-123",
                "config": {
                    "api_url": "https://api.org-override.com",  # Override
                    "timeout": 60,  # Override
                    # debug not provided - should use default
                },
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        try:
            # Verify SDK endpoint returns merged config
            response = _sdk_get(e2e_client, platform_admin.headers, name=integration['name'], org_id=org1["id"])
            assert response.status_code == 200, f"Get SDK data failed: {response.text}"
            data = response.json()

            # Org overrides should take precedence
            assert data["config"]["api_url"] == "https://api.org-override.com"
            assert data["config"]["timeout"] == 60
            # Default should be used where no override exists
            assert data["config"]["debug"] is False
        finally:
            # Cleanup
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
            )

    def test_org_config_override_precedence(self, e2e_client, platform_admin, integration_with_schema, org1):
        """Org config values override integration defaults."""
        integration = integration_with_schema

        # Set integration defaults
        e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "api_url": "https://default.com",
                    "timeout": 10,
                }
            },
        )

        # Create mapping with org override
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "override-test",
                "config": {
                    "timeout": 999,  # Override only timeout
                },
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        try:
            # Get SDK data
            response = _sdk_get(e2e_client, platform_admin.headers, name=integration['name'], org_id=org1["id"])
            assert response.status_code == 200
            data = response.json()

            # api_url should use default, timeout should use override
            assert data["config"]["api_url"] == "https://default.com"
            assert data["config"]["timeout"] == 999
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
            )

    def test_clearing_override_falls_back_to_default(self, e2e_client, platform_admin, integration_with_schema, org1):
        """Clearing an org override falls back to integration default."""
        integration = integration_with_schema

        # Set integration defaults
        e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "api_url": "https://default.com",
                }
            },
        )

        # Create mapping with override
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "clear-test",
                "config": {
                    "api_url": "https://override.com",
                },
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        try:
            # Verify override is active
            response = _sdk_get(e2e_client, platform_admin.headers, name=integration['name'], org_id=org1["id"])
            data = response.json()
            assert data["config"]["api_url"] == "https://override.com"

            # Clear override by updating mapping with null value for the key
            response = e2e_client.put(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
                json={
                    "config": {"api_url": None},
                },
            )
            assert response.status_code == 200

            # Verify fallback to default
            response = _sdk_get(e2e_client, platform_admin.headers, name=integration['name'], org_id=org1["id"])
            data = response.json()
            assert data["config"]["api_url"] == "https://default.com"
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
            )

    def test_sdk_returns_default_when_org_has_no_override(self, e2e_client, platform_admin, integration_with_schema, org1):
        """SDK returns integration default when org has no override for a key."""
        integration = integration_with_schema

        # Set integration defaults
        e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "api_url": "https://default-only.com",
                    "timeout": 45,
                }
            },
        )

        # Create mapping WITHOUT config overrides
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "no-override",
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        try:
            # Call SDK endpoint, verify defaults are returned
            response = _sdk_get(e2e_client, platform_admin.headers, name=integration['name'], org_id=org1["id"])
            assert response.status_code == 200
            data = response.json()

            # Should return defaults
            assert data["config"]["api_url"] == "https://default-only.com"
            assert data["config"]["timeout"] == 45
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
            )

    def test_sdk_returns_org_override_when_set(self, e2e_client, platform_admin, integration_with_schema, org1):
        """SDK returns org override when set."""
        integration = integration_with_schema

        # Set integration defaults
        e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "api_url": "https://default.com",
                }
            },
        )

        # Create mapping WITH config overrides
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "with-override",
                "config": {
                    "api_url": "https://org-specific.com",
                },
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        try:
            # Call SDK endpoint, verify overrides are returned
            response = _sdk_get(e2e_client, platform_admin.headers, name=integration['name'], org_id=org1["id"])
            assert response.status_code == 200
            data = response.json()

            # Should return org override
            assert data["config"]["api_url"] == "https://org-specific.com"
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
            )

    def test_sdk_returns_empty_dict_when_no_config(self, e2e_client, platform_admin, org1):
        """SDK returns empty config dict when no schema/defaults/overrides."""
        # Create integration WITHOUT config_schema
        integration_name = f"e2e_no_config_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert response.status_code == 201
        integration = response.json()

        try:
            # Create mapping without config
            response = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings",
                headers=platform_admin.headers,
                json={
                    "organization_id": str(org1["id"]),
                    "entity_id": "no-config",
                },
            )
            assert response.status_code == 201
            mapping = response.json()

            # Call SDK endpoint, verify config is empty dict
            response = _sdk_get(e2e_client, platform_admin.headers, name=integration_name, org_id=org1["id"])
            assert response.status_code == 200
            data = response.json()
            assert data["config"] == {}

            # Cleanup mapping
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
            )
        finally:
            # Cleanup integration
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

    def test_sdk_handles_null_config_values_gracefully(self, e2e_client, platform_admin, integration_with_schema, org1):
        """SDK handles null/missing config values gracefully."""
        integration = integration_with_schema

        # Set partial config (some keys null/missing)
        e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "api_url": "https://partial.com",
                    # timeout not set
                }
            },
        )

        # Create mapping
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "null-test",
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        try:
            # Verify SDK returns correctly merged config
            response = _sdk_get(e2e_client, platform_admin.headers, name=integration['name'], org_id=org1["id"])
            assert response.status_code == 200
            data = response.json()

            # Should have api_url, timeout not present (not in config dict)
            assert data["config"]["api_url"] == "https://partial.com"
            assert "timeout" not in data["config"]
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
            )


# Note: TestIntegrationsCLI class was removed during SDK simplification.
# CLI endpoints for integrations now use JWT authentication from `bifrost login`
# rather than developer API keys from `/api/sdk/keys`.


@pytest.mark.e2e
class TestIntegrationConfigSecrets:
    """Test that integration config secrets are properly encrypted and typed."""

    @pytest.fixture
    def sdk_secret_reader(
        self, e2e_client, platform_admin, org1_user, async_session_factory
    ):
        """Grant the SDK caller only the explicit org-scoped secret read it needs.

        Platform Admin's wildcard deliberately excludes ``secrets.read``. The
        human-facing integration routes remain redacted; only the SDK read
        below receives decrypted configuration through this narrow grant.
        """
        role_response = e2e_client.post(
            "/api/roles",
            headers=platform_admin.headers,
            json={"name": f"Contoso SDK Secret Reader {uuid4().hex[:8]}"},
        )
        assert role_response.status_code == 201, role_response.text
        role = role_response.json()
        asyncio.run(
            _set_role_permissions(
                async_session_factory,
                role["id"],
                frozenset({"integrations.read", "secrets.read"}),
            )
        )

        assignment = e2e_client.post(
            f"/api/roles/{role['id']}/users",
            headers=platform_admin.headers,
            json={"user_ids": [str(org1_user.user_id)]},
        )
        assert assignment.status_code == 204, assignment.text

        yield org1_user.headers

        e2e_client.delete(f"/api/roles/{role['id']}", headers=platform_admin.headers)

    @pytest.fixture
    def integration_with_secret_schema(self, e2e_client, platform_admin):
        """Create an integration with a secret config field."""
        integration_name = f"e2e_secret_test_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={
                "name": integration_name,
                "config_schema": [
                    {"key": "base_url", "type": "string", "required": True},
                    {"key": "api_key", "type": "secret", "required": True},
                ],
            },
        )
        assert response.status_code == 201
        integration = response.json()

        yield integration

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    def test_secret_defaults_are_encrypted_in_db(
        self, e2e_client, platform_admin, integration_with_secret_schema
    ):
        """Secret config values saved via integration defaults are encrypted."""
        integration = integration_with_secret_schema

        # Set defaults including a secret
        response = e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "base_url": "https://api.example.com",
                    "api_key": "super-secret-key-12345",
                }
            },
        )
        assert response.status_code == 200

        # Verify the config list endpoint masks the secret
        response = e2e_client.get(
            "/api/config",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200
        configs = response.json()

        # Find our api_key config
        api_key_config = next(
            (c for c in configs if c["key"] == "api_key"
             and c.get("integration_id") == integration["id"]),
            None,
        )
        assert api_key_config is not None, f"api_key config not found in {[c['key'] for c in configs]}"
        assert api_key_config["type"] == "secret", f"Expected type 'secret', got '{api_key_config['type']}'"
        assert api_key_config["value"] == "[SECRET]", f"Secret value should be masked, got '{api_key_config['value']}'"

    def test_secret_roundtrip_via_sdk(
        self,
        e2e_client,
        platform_admin,
        integration_with_secret_schema,
        org1,
        sdk_secret_reader,
    ):
        """Secret saved via integration defaults can be decrypted for SDK consumption."""
        integration = integration_with_secret_schema

        # Set defaults including a secret
        e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "base_url": "https://api.example.com",
                    "api_key": "my-secret-api-key",
                }
            },
        )

        # Create mapping
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "secret-roundtrip-test",
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        try:
            # Get SDK data - should return decrypted secret
            response = _sdk_get(e2e_client, sdk_secret_reader, name=integration['name'], org_id=org1["id"])
            assert response.status_code == 200
            data = response.json()

            assert data["config"]["base_url"] == "https://api.example.com"
            assert data["config"]["api_key"] == "my-secret-api-key"
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
            )

    def test_org_override_secret_is_encrypted(
        self,
        e2e_client,
        platform_admin,
        integration_with_secret_schema,
        org1,
        sdk_secret_reader,
    ):
        """Secret config values saved via org mapping overrides are encrypted."""
        integration = integration_with_secret_schema

        # Set defaults
        e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={
                "config": {
                    "base_url": "https://api.default.com",
                    "api_key": "default-key",
                }
            },
        )

        # Create mapping with org-specific secret override
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "org-secret-test",
                "config": {
                    "api_key": "org-specific-secret-key",
                },
            },
        )
        assert response.status_code == 201
        mapping = response.json()

        try:
            # SDK should return the org override (decrypted)
            response = _sdk_get(e2e_client, sdk_secret_reader, name=integration['name'], org_id=org1["id"])
            assert response.status_code == 200
            data = response.json()

            assert data["config"]["api_key"] == "org-specific-secret-key"
            assert data["config"]["base_url"] == "https://api.default.com"
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
            )

    def test_admin_default_config_routes_redact_secrets(
        self, e2e_client, platform_admin, integration_with_secret_schema
    ):
        """Default-config admin reads and the PUT echo mask secret fields."""
        integration = integration_with_secret_schema
        plaintext = f"default-plain-{uuid4().hex}"

        put = e2e_client.put(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
            json={"config": {"base_url": "https://api.example.com", "api_key": plaintext}},
        )
        get = e2e_client.get(
            f"/api/integrations/{integration['id']}/config",
            headers=platform_admin.headers,
        )
        detail = e2e_client.get(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

        for response in (put, get, detail):
            assert response.status_code == 200, response.text
            assert plaintext not in response.text
        for config in (put.json()["config"], get.json()["config"], detail.json()["config_defaults"]):
            assert config == {"base_url": "https://api.example.com", "api_key": "[SECRET]"}

    def test_admin_mapping_routes_redact_secret_overrides(
        self,
        e2e_client,
        platform_admin,
        integration_with_secret_schema,
        org1,
        sdk_secret_reader,
    ):
        """Mapping create/get/by-org/update and the detail view mask org secrets."""
        integration = integration_with_secret_schema
        base = f"/api/integrations/{integration['id']}"
        plaintext = f"org-plain-{uuid4().hex}"
        rotated = f"org-rotated-{uuid4().hex}"

        create = e2e_client.post(
            f"{base}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "redaction-test",
                "config": {"api_key": plaintext},
            },
        )
        assert create.status_code == 201, create.text
        mapping = create.json()

        try:
            reads = [
                create,
                e2e_client.get(f"{base}/mappings/{mapping['id']}", headers=platform_admin.headers),
                e2e_client.get(f"{base}/mappings/by-org/{org1['id']}", headers=platform_admin.headers),
                e2e_client.put(
                    f"{base}/mappings/{mapping['id']}",
                    headers=platform_admin.headers,
                    json={"config": {"api_key": rotated}},
                ),
            ]
            detail = e2e_client.get(base, headers=platform_admin.headers)

            for response in [*reads, detail]:
                assert response.status_code in (200, 201), response.text
                assert plaintext not in response.text
                assert rotated not in response.text
            for response in reads:
                assert response.json()["config"] == {"api_key": "[SECRET]"}
            detail_mapping = next(m for m in detail.json()["mappings"] if m["id"] == mapping["id"])
            assert detail_mapping["config"] == {"api_key": "[SECRET]"}

            # The rotation still reached the engine-facing SDK path.
            sdk = _sdk_get(e2e_client, sdk_secret_reader, name=integration["name"], org_id=org1["id"])
            assert sdk.status_code == 200, sdk.text
            assert sdk.json()["config"]["api_key"] == rotated
        finally:
            e2e_client.delete(f"{base}/mappings/{mapping['id']}", headers=platform_admin.headers)

    def test_saving_redacted_placeholder_keeps_stored_secret(
        self,
        e2e_client,
        platform_admin,
        integration_with_secret_schema,
        org1,
        sdk_secret_reader,
    ):
        """The admin UI saves the config it read back; the placeholder must not
        overwrite the stored secret at either the default or the org tier."""
        integration = integration_with_secret_schema
        base = f"/api/integrations/{integration['id']}"
        default_secret = f"default-keep-{uuid4().hex}"
        org_secret = f"org-keep-{uuid4().hex}"

        e2e_client.put(
            f"{base}/config",
            headers=platform_admin.headers,
            json={"config": {"base_url": "https://api.example.com", "api_key": default_secret}},
        )
        echoed = e2e_client.get(f"{base}/config", headers=platform_admin.headers).json()["config"]
        resave = e2e_client.put(
            f"{base}/config",
            headers=platform_admin.headers,
            json={"config": {**echoed, "base_url": "https://api.changed.example.com"}},
        )
        assert resave.status_code == 200, resave.text

        mapping = e2e_client.post(
            f"{base}/mappings",
            headers=platform_admin.headers,
            json={"organization_id": str(org1["id"]), "entity_id": "keep-test"},
        ).json()
        try:
            # Global tier: mapping has no org override, so the SDK resolves the default.
            sdk = _sdk_get(e2e_client, sdk_secret_reader, name=integration["name"], org_id=org1["id"])
            assert sdk.json()["config"]["api_key"] == default_secret
            assert sdk.json()["config"]["base_url"] == "https://api.changed.example.com"

            e2e_client.put(
                f"{base}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
                json={"config": {"api_key": org_secret}},
            )
            echoed_org = e2e_client.get(
                f"{base}/mappings/{mapping['id']}", headers=platform_admin.headers
            ).json()["config"]
            resave_org = e2e_client.put(
                f"{base}/mappings/{mapping['id']}",
                headers=platform_admin.headers,
                json={"config": echoed_org},
            )
            assert resave_org.status_code == 200, resave_org.text

            sdk = _sdk_get(e2e_client, sdk_secret_reader, name=integration["name"], org_id=org1["id"])
            assert sdk.json()["config"]["api_key"] == org_secret
        finally:
            e2e_client.delete(f"{base}/mappings/{mapping['id']}", headers=platform_admin.headers)


    def test_sdk_upsert_mapping_stores_secret_encrypted_and_masks_reads(
        self,
        e2e_client,
        platform_admin,
        integration_with_secret_schema,
        org1,
        sdk_secret_reader,
        async_session_factory,
    ):
        """SDK ``upsert_mapping`` saves through the encrypting path on create
        and update; callers without ``secrets.read`` see the placeholder."""
        integration = integration_with_secret_schema
        created_secret = f"sdk-create-{uuid4().hex}"
        rotated_secret = f"sdk-rotate-{uuid4().hex}"

        def upsert(secret: str):
            response = e2e_client.post(
                "/api/sdk/integrations/upsert_mapping",
                headers=platform_admin.headers,
                json={
                    "name": integration["name"],
                    "scope": str(org1["id"]),
                    "entity_id": "sdk-secret",
                    "config": {"api_key": secret},
                },
            )
            assert response.status_code == 200, response.text
            return response

        created = upsert(created_secret)
        try:
            # Platform Admin lacks secrets.read: the echo is masked.
            assert created.json()["config"]["api_key"] == "[SECRET]"
            assert created_secret not in created.text
            (row,) = asyncio.run(
                _stored_configs(async_session_factory, integration["id"], "api_key", org1["id"])
            )
            assert row.config_type.value == "secret"
            assert row.value["value"] != created_secret

            rotated = upsert(rotated_secret)
            assert rotated_secret not in rotated.text
            (row,) = asyncio.run(
                _stored_configs(async_session_factory, integration["id"], "api_key", org1["id"])
            )
            assert row.config_type.value == "secret"
            assert row.value["value"] != rotated_secret

            masked = _sdk_get(e2e_client, platform_admin.headers, name=integration["name"], org_id=org1["id"])
            assert masked.status_code == 200, masked.text
            assert masked.json()["config"]["api_key"] == "[SECRET]"

            revealed = _sdk_get(e2e_client, sdk_secret_reader, name=integration["name"], org_id=org1["id"])
            assert revealed.status_code == 200, revealed.text
            assert revealed.json()["config"]["api_key"] == rotated_secret
        finally:
            e2e_client.post(
                "/api/sdk/integrations/delete_mapping",
                headers=platform_admin.headers,
                json={"name": integration["name"], "scope": str(org1["id"])},
            )

    def test_changing_a_field_to_secret_encrypts_saved_values(
        self,
        e2e_client,
        platform_admin,
        org1,
        sdk_secret_reader,
        async_session_factory,
    ):
        """Retyping a schema field to secret encrypts values already saved;
        retyping it back is refused while a secret value is stored."""
        name = f"e2e_retype_{uuid4().hex[:8]}"
        created = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": name, "config_schema": [{"key": "api_key", "type": "string"}]},
        )
        assert created.status_code == 201, created.text
        integration = created.json()
        base = f"/api/integrations/{integration['id']}"
        default_value = f"retype-default-{uuid4().hex}"
        org_value = f"retype-org-{uuid4().hex}"
        try:
            e2e_client.put(
                f"{base}/config",
                headers=platform_admin.headers,
                json={"config": {"api_key": default_value}},
            )
            mapping = e2e_client.post(
                f"{base}/mappings",
                headers=platform_admin.headers,
                json={
                    "organization_id": str(org1["id"]),
                    "entity_id": "retype",
                    "config": {"api_key": org_value},
                },
            )
            assert mapping.status_code == 201, mapping.text

            retyped = e2e_client.put(
                base,
                headers=platform_admin.headers,
                json={"config_schema": [{"key": "api_key", "type": "secret"}]},
            )
            assert retyped.status_code == 200, retyped.text

            rows = asyncio.run(_stored_configs(async_session_factory, integration["id"], "api_key"))
            assert len(rows) == 2
            for row in rows:
                assert row.config_type.value == "secret"
                assert row.value["value"] not in (default_value, org_value)

            detail = e2e_client.get(base, headers=platform_admin.headers)
            assert default_value not in detail.text and org_value not in detail.text
            sdk = _sdk_get(e2e_client, sdk_secret_reader, name=name, org_id=org1["id"])
            assert sdk.json()["config"]["api_key"] == org_value

            back = e2e_client.put(
                base,
                headers=platform_admin.headers,
                json={"config_schema": [{"key": "api_key", "type": "string"}]},
            )
            assert back.status_code == 400, back.text
            assert default_value not in back.text and org_value not in back.text
        finally:
            e2e_client.delete(base, headers=platform_admin.headers)


    def test_generic_config_writes_keep_integration_rows_consistent(
        self,
        e2e_client,
        platform_admin,
        integration_with_secret_schema,
        org1,
        async_session_factory,
    ):
        """``PUT /api/config/{id}`` cannot give an integration value a type other
        than its schema field's, and SDK ``configs.set`` of the same key writes a
        separate plain config instead of the integration's row."""
        integration = integration_with_secret_schema
        base = f"/api/integrations/{integration['id']}"
        secret = f"integration-secret-{uuid4().hex}"
        mapping = e2e_client.post(
            f"{base}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "generic-write",
                "config": {"api_key": secret},
            },
        )
        assert mapping.status_code == 201, mapping.text
        try:
            (row,) = asyncio.run(
                _stored_configs(async_session_factory, integration["id"], "api_key", org1["id"])
            )
            stored = row.value["value"]

            retype = e2e_client.put(
                f"/api/config/{row.id}",
                headers=platform_admin.headers,
                json={"type": "string", "value": "now-plain"},
            )
            assert retype.status_code == 400, retype.text

            sdk_set = e2e_client.post(
                "/api/sdk/config/set",
                headers=platform_admin.headers,
                json={"key": "api_key", "value": "plain-config", "scope": str(org1["id"])},
            )
            assert sdk_set.status_code == 204, sdk_set.text

            (row,) = asyncio.run(
                _stored_configs(async_session_factory, integration["id"], "api_key", org1["id"])
            )
            assert row.config_type.value == "secret"
            assert row.value["value"] == stored
        finally:
            e2e_client.delete(
                f"{base}/mappings/{mapping.json()['id']}", headers=platform_admin.headers
            )
            e2e_client.post(
                "/api/sdk/config/delete",
                headers=platform_admin.headers,
                json={"key": "api_key", "scope": str(org1["id"])},
            )


async def _stored_configs(session_factory, integration_id: str, key: str, org_id=None):
    """The stored config rows for one integration key (org row only when given)."""
    async with session_factory() as session:
        query = select(Config).where(
            Config.integration_id == UUID(integration_id), Config.key == key
        )
        if org_id is not None:
            query = query.where(Config.organization_id == UUID(str(org_id)))
        return list((await session.execute(query)).scalars().all())


@pytest.mark.e2e
class TestIntegrationsAuthorization:
    """Test authorization for integrations endpoints."""

    def test_non_superuser_cannot_list_integrations(self, e2e_client, org1_user):
        """Non-superuser should get 403 when listing integrations."""
        response = e2e_client.get(
            "/api/integrations",
            headers=org1_user.headers,
        )
        assert response.status_code == 403

    def test_non_superuser_cannot_create_integration(self, e2e_client, org1_user):
        """Non-superuser should get 403 when creating integrations."""
        response = e2e_client.post(
            "/api/integrations",
            headers=org1_user.headers,
            json={"name": "test_integration"},
        )
        assert response.status_code == 403

    def test_non_superuser_cannot_modify_integration(self, e2e_client, org1_user, platform_admin):
        """Non-superuser should get 403 when modifying integrations."""
        # First create as admin
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": f"auth_test_{uuid4().hex[:8]}"},
        )
        integration = response.json()

        try:
            # Try to update as non-superuser
            response = e2e_client.put(
                f"/api/integrations/{integration['id']}",
                headers=org1_user.headers,
                json={"name": "hacked", "workflow_links": [{"workflow_id": str(uuid4()), "label": "Unauthorized"}]},
            )
            assert response.status_code == 403

            # Try to delete as non-superuser
            response = e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=org1_user.headers,
            )
            assert response.status_code == 403
        finally:
            # Cleanup as admin
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

    def test_non_superuser_cannot_read_integration_logo(
        self, e2e_client, org1_user, platform_admin
    ):
        """Logo read needs the same access as the integration record itself
        (platform admin only) — not just any authenticated user."""
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": f"logo_auth_test_{uuid4().hex[:8]}"},
        )
        integration = response.json()

        try:
            denied = e2e_client.get(
                f"/api/integrations/{integration['id']}/logo",
                headers=org1_user.headers,
            )
            assert denied.status_code == 403, denied.text

            # Admin gets a real response (404 "no logo set" since none was
            # uploaded — not a 403), proving the gate is access-based.
            admin_resp = e2e_client.get(
                f"/api/integrations/{integration['id']}/logo",
                headers=platform_admin.headers,
            )
            assert admin_resp.status_code == 404, admin_resp.text
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

    def test_non_superuser_cannot_access_mappings(self, e2e_client, org1_user, platform_admin, org1):
        """Non-superuser should get 403 when accessing mappings."""
        # Create integration as admin
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": f"mapping_auth_test_{uuid4().hex[:8]}"},
        )
        integration = response.json()

        try:
            # Try to list mappings as non-superuser
            response = e2e_client.get(
                f"/api/integrations/{integration['id']}/mappings",
                headers=org1_user.headers,
            )
            assert response.status_code == 403

            # Try to create mapping as non-superuser
            response = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings",
                headers=org1_user.headers,
                json={
                    "organization_id": str(org1["id"]),
                    "entity_id": "test",
                },
            )
            assert response.status_code == 403
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

    # Note: the former GET /api/integrations/sdk/{name} endpoint was DELETED
    # (EXT-1 NEW-H — cross-tenant leak via a free org_id Query param). SDK
    # integration reads now go through POST /api/sdk/integrations/get, which is
    # org-scoped (_resolve_sdk_org_id) and external-gated; its isolation is
    # covered by tests/e2e/platform/test_cli_integrations_external.py.


@pytest.mark.e2e
class TestBatchMappingUpsert:
    """Test batch upsert of integration mappings."""

    @pytest.fixture
    def integration_for_batch(self, e2e_client, platform_admin):
        """Create an integration for batch mapping tests."""
        integration_name = f"e2e_batch_integration_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert response.status_code == 201
        integration = response.json()

        yield integration

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    def test_batch_create_new_mappings(
        self, e2e_client, platform_admin, integration_for_batch, org1, org2
    ):
        """Batch upsert creates new mappings for unmapped orgs."""
        integration = integration_for_batch

        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings/batch",
            headers=platform_admin.headers,
            json={
                "mappings": [
                    {
                        "organization_id": str(org1["id"]),
                        "entity_id": "batch-entity-1",
                        "entity_name": "Batch Org 1",
                    },
                    {
                        "organization_id": str(org2["id"]),
                        "entity_id": "batch-entity-2",
                        "entity_name": "Batch Org 2",
                    },
                ]
            },
        )
        assert response.status_code == 200, f"Batch upsert failed: {response.text}"
        data = response.json()
        assert data["created"] == 2
        assert data["updated"] == 0
        assert data["errors"] == []

        # Verify mappings were created
        response = e2e_client.get(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200
        mappings = response.json()["items"]
        entity_ids = {m["entity_id"] for m in mappings}
        assert "batch-entity-1" in entity_ids
        assert "batch-entity-2" in entity_ids

        # Cleanup
        for m in mappings:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{m['id']}",
                headers=platform_admin.headers,
            )

    def test_batch_update_existing_mappings(
        self, e2e_client, platform_admin, integration_for_batch, org1
    ):
        """Batch upsert updates existing mappings."""
        integration = integration_for_batch

        # Create a mapping first
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "original-entity",
                "entity_name": "Original Name",
            },
        )
        assert response.status_code == 201
        original_mapping = response.json()

        # Batch upsert with same org should update
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings/batch",
            headers=platform_admin.headers,
            json={
                "mappings": [
                    {
                        "organization_id": str(org1["id"]),
                        "entity_id": "updated-entity",
                        "entity_name": "Updated Name",
                    },
                ]
            },
        )
        assert response.status_code == 200, f"Batch upsert failed: {response.text}"
        data = response.json()
        assert data["created"] == 0
        assert data["updated"] == 1
        assert data["errors"] == []

        # Verify mapping was updated (same mapping ID, new values)
        response = e2e_client.get(
            f"/api/integrations/{integration['id']}/mappings/by-org/{org1['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200
        updated = response.json()
        assert updated["id"] == original_mapping["id"]
        assert updated["entity_id"] == "updated-entity"
        assert updated["entity_name"] == "Updated Name"

        # Cleanup
        e2e_client.delete(
            f"/api/integrations/{integration['id']}/mappings/{updated['id']}",
            headers=platform_admin.headers,
        )

    def test_batch_mixed_create_and_update(
        self, e2e_client, platform_admin, integration_for_batch, org1, org2
    ):
        """Batch upsert handles a mix of creates and updates."""
        integration = integration_for_batch

        # Pre-create a mapping for org1
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "existing-entity",
                "entity_name": "Existing",
            },
        )
        assert response.status_code == 201

        # Batch upsert: org1 (update) + org2 (create)
        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings/batch",
            headers=platform_admin.headers,
            json={
                "mappings": [
                    {
                        "organization_id": str(org1["id"]),
                        "entity_id": "updated-existing",
                        "entity_name": "Updated Existing",
                    },
                    {
                        "organization_id": str(org2["id"]),
                        "entity_id": "new-entity",
                        "entity_name": "New Entity",
                    },
                ]
            },
        )
        assert response.status_code == 200, f"Batch upsert failed: {response.text}"
        data = response.json()
        assert data["created"] == 1
        assert data["updated"] == 1
        assert data["errors"] == []

        # Verify org1 was updated
        response = e2e_client.get(
            f"/api/integrations/{integration['id']}/mappings/by-org/{org1['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200
        assert response.json()["entity_id"] == "updated-existing"

        # Verify org2 was created
        response = e2e_client.get(
            f"/api/integrations/{integration['id']}/mappings/by-org/{org2['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200
        assert response.json()["entity_id"] == "new-entity"

        # Cleanup
        mappings_resp = e2e_client.get(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
        )
        for m in mappings_resp.json()["items"]:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{m['id']}",
                headers=platform_admin.headers,
            )

    def test_batch_empty_list_rejected(
        self, e2e_client, platform_admin, integration_for_batch
    ):
        """Batch upsert rejects an empty mappings list with 422."""
        integration = integration_for_batch

        response = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings/batch",
            headers=platform_admin.headers,
            json={"mappings": []},
        )
        assert response.status_code == 422, (
            f"Expected 422 for empty mappings list, got {response.status_code}: {response.text}"
        )

    def test_batch_nonexistent_integration(self, e2e_client, platform_admin, org1):
        """Batch upsert returns 404 for a nonexistent integration."""
        fake_id = str(uuid4())

        response = e2e_client.post(
            f"/api/integrations/{fake_id}/mappings/batch",
            headers=platform_admin.headers,
            json={
                "mappings": [
                    {
                        "organization_id": str(org1["id"]),
                        "entity_id": "entity-1",
                    },
                ]
            },
        )
        assert response.status_code == 404, (
            f"Expected 404 for nonexistent integration, got {response.status_code}: {response.text}"
        )


@pytest.mark.e2e
def test_integration_choice_labels_persist_on_create_and_update(e2e_client, platform_admin):
    name = f"Choice metadata {uuid4().hex}"
    schema = {"key": "region", "type": "string", "options": ["eu"], "option_labels": {"eu": "Europe"}}
    response = e2e_client.post("/api/integrations", headers=platform_admin.headers, json={"name": name, "config_schema": [schema]})
    assert response.status_code == 201, response.text
    integration_id = response.json()["id"]
    try:
        created = e2e_client.get(f"/api/integrations/{integration_id}", headers=platform_admin.headers)
        assert created.json()["config_schema"][0]["option_labels"] == {"eu": "Europe"}
        schema["option_labels"] = {"eu": "European Union"}
        updated = e2e_client.put(f"/api/integrations/{integration_id}", headers=platform_admin.headers, json={"config_schema": [schema]})
        assert updated.status_code == 200, updated.text
        read = e2e_client.get(f"/api/integrations/{integration_id}", headers=platform_admin.headers)
        assert read.json()["config_schema"][0]["options"] == ["eu"]
        assert read.json()["config_schema"][0]["option_labels"] == {"eu": "European Union"}
    finally:
        deleted = e2e_client.delete(f"/api/integrations/{integration_id}", headers=platform_admin.headers)
        assert deleted.status_code in {200, 204}, deleted.text


@pytest.mark.e2e
class TestIntegrationWorkflowLinks:
    def test_links_survive_independent_reads_updates_and_clear(self, e2e_client, platform_admin):
        headers = platform_admin.headers
        links = [{"workflow_id": str(uuid4()), "label": "Sync Now", "pinned": True}]
        response = e2e_client.post("/api/integrations", headers=headers, json={"name": f"linked-{uuid4()}", "workflow_links": links})
        assert response.status_code == 201, response.text
        integration_id = response.json()["id"]
        url = f"/api/integrations/{integration_id}"
        try:
            assert e2e_client.get(url, headers=headers).json()["workflow_links"] == links
            response = e2e_client.put(url, headers=headers, json={"description": "Updated description"})
            assert response.status_code == 200, response.text
            assert e2e_client.get(url, headers=headers).json()["workflow_links"] == links
            links[0].update(label="Refresh Directory", pinned=False)
            response = e2e_client.put(url, headers=headers, json={"workflow_links": links})
            assert response.status_code == 200, response.text
            assert e2e_client.get(url, headers=headers).json()["workflow_links"] == links
            assert e2e_client.put(url, headers=headers, json={"workflow_links": []}).status_code == 200
            assert e2e_client.get(url, headers=headers).json()["workflow_links"] == []
        finally:
            e2e_client.delete(url, headers=headers)
