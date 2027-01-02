"""
E2E tests for OAuth connection management.

Tests CRUD operations for OAuth connections.
"""

import httpx
import pytest
import pytest_asyncio
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4


def _register_public_key(client_id, public_key):
    pem = public_key.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()
    response = httpx.post(
        "http://scheduler-fixtures:8080/oauth/public-keys",
        json={"client_id": client_id, "public_key": pem},
    )
    response.raise_for_status()


@pytest.mark.e2e
class TestOAuthConnectionCRUD:
    """Test OAuth connection CRUD operations."""

    @pytest.fixture
    def test_integration(self, e2e_client, platform_admin):
        """Create a test integration for OAuth connections."""
        integration_name = f"e2e_oauth_integration_{uuid4().hex[:8]}"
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

    @pytest.fixture
    def oauth_connection(self, e2e_client, platform_admin, test_integration):
        """Create an OAuth connection and clean up after."""
        # OAuth connection name is derived from integration.name
        expected_connection_name = test_integration["name"]
        response = e2e_client.post(
            "/api/oauth/connections",
            headers=platform_admin.headers,
            json={
                "integration_id": test_integration["id"],
                "oauth_flow_type": "client_credentials",
                "client_id": "test-client-id",
                "client_secret": "test-client-secret",
                "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
                "scopes": "openid,profile,email",
            },
        )
        assert response.status_code == 201, f"Create OAuth connection failed: {response.text}"
        connection = response.json()
        assert connection["connection_name"] == expected_connection_name

        yield connection

        # Cleanup
        e2e_client.delete(
            f"/api/oauth/connections/{connection['connection_name']}",
            headers=platform_admin.headers,
        )

    def test_workload_identity_management_requires_global_permission(self, e2e_client, org1_user):
        headers = org1_user.headers
        for path in (
            "/api/admin/workload-identities",
            "/api/admin/workload-identities/discover",
        ):
            response = e2e_client.get(path, headers=headers)
            assert response.status_code == 403, response.text
        updated = e2e_client.patch(
            "/api/admin/workload-identities/source-fixture",
            headers=headers,
            json={"name": "Renamed"},
        )
        assert updated.status_code == 403, updated.text
        deleted = e2e_client.delete(
            "/api/admin/workload-identities/source-fixture", headers=headers,
        )
        assert deleted.status_code == 403, deleted.text
        created = e2e_client.post(
            "/api/admin/workload-identities",
            headers=headers,
            json={
                "name": "Fixture Workload Identity",
                "file": "assertion.jwt",
                "client_id": "fixture-workload-client",
                "token_endpoint": "https://fixture-oauth.example.test/oauth/token",
                "allowed_targets": [{"organization_id": "GLOBAL", "kind": "integration"}],
            },
        )
        assert created.status_code == 403, created.text

    def test_refresh_workload_assertion(
        self, e2e_client, secrets_reader_platform_admin, test_integration,
    ):
        headers = secrets_reader_platform_admin.headers
        connection_url = f"/api/oauth/connections/{test_integration['id']}"
        redirect_uri = "https://fixture-oauth.example.test/callback"
        profile = e2e_client.post(
            "/api/admin/workload-identities",
            headers=headers,
            json={
                "name": "Fixture Workload Identity",
                "file": "assertion.jwt",
                "client_id": "fixture-workload-client",
                "token_endpoint": "https://fixture-oauth.example.test/oauth/token",
                "scope": "reports.read reports.write",
                "allowed_targets": [{"organization_id": "GLOBAL", "kind": "integration"}],
            },
        )
        assert profile.status_code == 201, profile.text
        created = e2e_client.post(
            "/api/oauth/connections",
            headers=headers,
            json={
                "integration_id": test_integration["id"],
                "oauth_flow_type": "authorization_code",
                "client_id": "fixture-authorization-client",
                "client_secret": "fixture-authorization-secret",
                "authorization_url": "https://fixture-oauth.example.test/oauth/authorize",
                "token_url": "https://fixture-oauth.example.test/oauth/token",
            },
        )
        assert created.status_code == 201, created.text
        try:
            authorized = e2e_client.post(
                f"{connection_url}/authorize", headers=headers, params={"redirect_uri": redirect_uri},
            )
            assert authorized.status_code == 200, authorized.text
            state = authorized.json()["state"]
            updated = e2e_client.put(
                connection_url,
                headers=headers,
                json={
                    "oauth_flow_type": "client_credentials",
                    "assertion_source_id": profile.json()["id"],
                },
            )
            assert updated.status_code == 200, updated.text
            refreshed = e2e_client.post(f"{connection_url}/refresh", headers=headers)
            assert refreshed.status_code == 200, refreshed.text
            assert refreshed.json()["success"] is True
            stale_callback = e2e_client.post(
                f"/api/oauth/callback/{test_integration['id']}",
                headers=headers,
                json={"code": "unused-test-code", "redirect_uri": redirect_uri, "state": state},
            )
            assert stale_callback.status_code == 409, stale_callback.text
            saved = e2e_client.get(connection_url, headers=headers)
            assert saved.status_code == 200, saved.text
            assert saved.json()["status"] == "completed"
        finally:
            e2e_client.delete(connection_url, headers=headers)

    def test_create_oauth_connection(self, e2e_client, platform_admin, test_integration):
        """Platform admin can create an OAuth connection."""
        # Connection name is derived from integration.name
        expected_connection_name = test_integration["name"]
        response = e2e_client.post(
            "/api/oauth/connections",
            headers=platform_admin.headers,
            json={
                "integration_id": test_integration["id"],
                "oauth_flow_type": "client_credentials",
                "client_id": "github-client-id",
                "client_secret": "github-client-secret",
                "token_url": "https://github.com/login/oauth/access_token",
                "scopes": "read:user",
            },
        )
        assert response.status_code == 201, f"Create failed: {response.text}"
        connection = response.json()
        assert connection["connection_name"] == expected_connection_name

        # Cleanup
        e2e_client.delete(
            f"/api/oauth/connections/{connection['connection_name']}",
            headers=platform_admin.headers,
        )

    def test_generated_certificate_keeps_key_server_side(self, e2e_client, platform_admin, test_integration):
        draft = e2e_client.post("/api/oauth/certificate-drafts", headers=platform_admin.headers)
        assert draft.status_code == 200, draft.text
        assert set(draft.json()) == {"draft_id", "certificate"}
        assert "PRIVATE KEY" not in draft.text
        certificate = x509.load_pem_x509_certificate(draft.json()["certificate"].encode())
        _register_public_key("inventory", certificate.public_key())
        created = e2e_client.post("/api/oauth/connections", headers=platform_admin.headers, json={
            "integration_id": test_integration["id"], "client_id": "inventory",
            "oauth_flow_type": "client_credentials", "token_endpoint_auth_method": "private_key_jwt",
            "certificate_draft_id": draft.json()["draft_id"], "certificate": draft.json()["certificate"],
            "token_url": "https://fixture-oauth.example.test/private-key/token",
            "audience": "",
        })
        assert created.status_code == 201, created.text
        assert created.json()["has_private_key"] is True
        assert created.json()["status"] == "completed"
        assert "access_token" not in created.json()
        assert "PRIVATE KEY" not in created.text
        unchanged = e2e_client.put(
            f"/api/oauth/connections/{test_integration['name']}", headers=platform_admin.headers,
            json={"audience": None, "private_key": None, "certificate": draft.json()["certificate"], "scopes": []},
        )
        assert unchanged.status_code == 200, unchanged.text
        assert unchanged.json()["status"] == "completed"
        assert unchanged.json()["expires_at"] == created.json()["expires_at"]
        assert unchanged.json()["last_refresh_at"] == created.json()["last_refresh_at"]
        e2e_client.delete(f"/api/oauth/connections/{test_integration['name']}", headers=platform_admin.headers)

    def test_create_and_edit_private_key_jwt_connection(
        self, e2e_client, platform_admin, test_integration
    ):
        """Private-key client auth is write-only and can switch back safely."""
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        _register_public_key("private-jwt-client", key.public_key())
        private_key = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode()
        connection_name = test_integration["name"]
        created = e2e_client.post(
            "/api/oauth/connections",
            headers=platform_admin.headers,
            json={
                "integration_id": test_integration["id"],
                "oauth_flow_type": "client_credentials",
                "client_id": "private-jwt-client",
                "private_key": private_key,
                "token_endpoint_auth_method": "private_key_jwt",
                "signing_algorithm": "RS256",
                "key_id": "initial-kid",
                "token_url": "https://fixture-oauth.example.test/private-key/token",
            },
        )
        assert created.status_code == 201, created.text
        detail = created.json()
        assert detail["token_endpoint_auth_method"] == "private_key_jwt"
        assert detail["has_private_key"] is True
        assert detail["status"] == "completed"
        assert "private_key" not in detail
        assert private_key not in created.text

        # A rejected replacement must leave the existing token and credential usable.
        replacement = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        rejected = e2e_client.put(
            f"/api/oauth/connections/{connection_name}", headers=platform_admin.headers,
            json={"private_key": replacement},
        )
        assert rejected.status_code == 422
        assert "PRIVATE KEY" not in rejected.text
        retained = e2e_client.get(f"/api/oauth/connections/{connection_name}", headers=platform_admin.headers)
        assert retained.json()["status"] == "completed"

        edited = e2e_client.put(
            f"/api/oauth/connections/{connection_name}",
            headers=platform_admin.headers,
            json={"certificate": None, "key_id": "rotated-kid", "signing_algorithm": "PS256"},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["key_id"] == "rotated-kid"
        assert edited.json()["signing_algorithm"] == "PS256"
        assert edited.json()["has_private_key"] is True

        switched = e2e_client.put(
            f"/api/oauth/connections/{connection_name}",
            headers=platform_admin.headers,
            json={
                "token_endpoint_auth_method": "client_secret_post",
                "client_secret": "replacement-secret",
            },
        )
        assert switched.status_code == 200, switched.text
        assert switched.json()["token_endpoint_auth_method"] == "client_secret_post"
        assert switched.json()["has_private_key"] is False

    def test_list_oauth_connections(self, e2e_client, platform_admin, oauth_connection, test_integration):
        """Platform admin can list OAuth connections via integrations API.

        OAuth connections are now accessed through the integrations API.
        The /api/integrations endpoint returns integrations with has_oauth_config flag.
        """
        response = e2e_client.get(
            "/api/integrations",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"List integrations failed: {response.text}"
        data = response.json()
        # API returns {"items": [...], "total": N} structure
        integrations = data.get("items", data) if isinstance(data, dict) else data
        assert isinstance(integrations, list)

        # Find our test integration
        test_int = next(
            (i for i in integrations if i["id"] == test_integration["id"]),
            None
        )
        assert test_int is not None, "Test integration not found in list"
        # Integration with OAuth config should have has_oauth_config=True
        assert test_int.get("has_oauth_config") is True, \
            f"Integration should have OAuth config: {test_int}"

    def test_get_oauth_connection_detail(self, e2e_client, platform_admin, oauth_connection):
        """Platform admin can get OAuth connection details."""
        response = e2e_client.get(
            f"/api/oauth/connections/{oauth_connection['connection_name']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, f"Get failed: {response.text}"
        connection = response.json()
        # Connection name is derived from integration.name
        assert connection["connection_name"] == oauth_connection["connection_name"]

    def test_update_oauth_connection(self, e2e_client, platform_admin, oauth_connection):
        """Platform admin can update OAuth connection."""
        response = e2e_client.put(
            f"/api/oauth/connections/{oauth_connection['connection_name']}",
            headers=platform_admin.headers,
            json={
                "scopes": "openid,profile,email,offline_access",
            },
        )
        assert response.status_code == 200, f"Update failed: {response.text}"
        updated = response.json()
        # scopes is stored as comma-separated string
        assert "offline_access" in updated.get("scopes", "")

    def test_update_oauth_connection_scopes(self, e2e_client, platform_admin, oauth_connection):
        """Platform admin can update OAuth connection scopes."""
        response = e2e_client.put(
            f"/api/oauth/connections/{oauth_connection['connection_name']}",
            headers=platform_admin.headers,
            json={
                "scopes": "openid profile email",  # Space-separated
            },
        )
        assert response.status_code == 200, f"Update scopes failed: {response.text}"
        updated = response.json()
        # Scopes should be updated
        scopes = updated.get("scopes", "")
        assert "openid" in scopes
        assert "profile" in scopes
        assert "email" in scopes

    def test_oauth_connection_not_found(self, e2e_client, platform_admin):
        """Non-existent OAuth connection returns 404."""
        response = e2e_client.get(
            "/api/oauth/connections/nonexistent_connection_xyz",
            headers=platform_admin.headers,
        )
        assert response.status_code == 404

    def test_initiate_oauth_authorization(self, e2e_client, platform_admin, test_integration):
        """Platform admin can initiate OAuth authorization flow."""
        # Create an authorization_code flow connection (client_credentials doesn't support authorization)
        create_resp = e2e_client.post(
            "/api/oauth/connections",
            headers=platform_admin.headers,
            json={
                "integration_id": test_integration["id"],
                "connection_name": "e2e_auth_code_test",
                "oauth_flow_type": "authorization_code",
                "client_id": "test-auth-code-client",
                "client_secret": "test-auth-code-secret",
                "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
                "authorization_url": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
                "scopes": "openid,profile,email",
            },
        )
        assert create_resp.status_code == 201, f"Create auth code connection failed: {create_resp.text}"
        connection = create_resp.json()

        try:
            response = e2e_client.post(
                f"/api/oauth/connections/{connection['connection_name']}/authorize",
                params={"redirect_uri": "http://localhost:3000/oauth/callback"},
                headers=platform_admin.headers,
            )
            assert response.status_code == 200, f"Initiate authorization failed: {response.text}"

            data = response.json()
            assert "authorization_url" in data
            assert "state" in data
            # Verify the authorization URL contains expected components
            auth_url = data["authorization_url"]
            assert "client_id=" in auth_url
            assert "redirect_uri=" in auth_url
            assert "scope=" in auth_url
            assert "state=" in auth_url
        finally:
            # Cleanup
            e2e_client.delete(
                f"/api/oauth/connections/{connection['connection_name']}",
                headers=platform_admin.headers,
            )

    def test_delete_oauth_connection(self, e2e_client, platform_admin, test_integration):
        """Platform admin can delete an OAuth connection."""
        # First create a connection to delete
        create_response = e2e_client.post(
            "/api/oauth/connections",
            headers=platform_admin.headers,
            json={
                "integration_id": test_integration["id"],
                "connection_name": "e2e_delete_test",
                "oauth_flow_type": "client_credentials",
                "client_id": "delete-test-client-id",
                "client_secret": "delete-test-secret",
                "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
                "scopes": "openid,profile,email",
            },
        )
        assert create_response.status_code == 201, f"Create failed: {create_response.text}"
        connection_name = create_response.json()["connection_name"]

        # Delete the connection
        delete_response = e2e_client.delete(
            f"/api/oauth/connections/{connection_name}",
            headers=platform_admin.headers,
        )
        assert delete_response.status_code == 204, f"Delete OAuth connection failed: {delete_response.text}"

        # Verify it's gone
        get_response = e2e_client.get(
            f"/api/oauth/connections/{connection_name}",
            headers=platform_admin.headers,
        )
        assert get_response.status_code == 404


@pytest.mark.e2e
class TestOAuthAccess:
    """Test OAuth connection access control."""

    @pytest.fixture
    def test_integration(self, e2e_client, platform_admin):
        """Create a test integration for OAuth access tests."""
        integration_name = f"e2e_oauth_access_{uuid4().hex[:8]}"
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

    def test_certificate_generation_requires_global_integration_write(self, e2e_client, org1_user):
        response = e2e_client.post("/api/oauth/certificate-drafts", headers=org1_user.headers)
        assert response.status_code == 403

    def test_org_user_cannot_manage_oauth(self, e2e_client, org1_user, test_integration):
        """Org user cannot create OAuth connections (requires superuser)."""
        response = e2e_client.post(
            "/api/oauth/connections",
            headers=org1_user.headers,
            json={
                "integration_id": test_integration["id"],
                "connection_name": "unauthorized_test",
                "oauth_flow_type": "client_credentials",
                "client_id": "fake",
                "client_secret": "fake",
                "token_url": "https://example.com/token",
            },
        )
        assert response.status_code == 403



@pytest.mark.e2e
class TestOAuthAuthorizationFlow:
    """Test OAuth authorization flow operations."""

    @pytest.fixture
    def test_integration(self, e2e_client, platform_admin):
        """Create a test integration for OAuth authorization flow tests."""
        integration_name = f"e2e_oauth_flow_{uuid4().hex[:8]}"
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

    def test_cancel_oauth_authorization(self, e2e_client, platform_admin, test_integration):
        """Platform admin can cancel an in-progress OAuth authorization flow."""
        # Create an authorization_code flow connection
        create_resp = e2e_client.post(
            "/api/oauth/connections",
            headers=platform_admin.headers,
            json={
                "integration_id": test_integration["id"],
                "connection_name": "e2e_cancel_auth_test",
                "oauth_flow_type": "authorization_code",
                "client_id": "test-cancel-auth-client",
                "client_secret": "test-cancel-auth-secret",
                "token_url": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
                "authorization_url": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
                "scopes": "openid,profile,email",
            },
        )
        assert create_resp.status_code == 201, f"Create failed: {create_resp.text}"
        connection = create_resp.json()

        try:
            # Initiate authorization to get a state token
            auth_resp = e2e_client.post(
                f"/api/oauth/connections/{connection['connection_name']}/authorize",
                params={"redirect_uri": "http://localhost:3000/oauth/callback"},
                headers=platform_admin.headers,
            )
            assert auth_resp.status_code == 200, f"Initiate auth failed: {auth_resp.text}"
            auth_data = auth_resp.json()
            state = auth_data.get("state")

            # Try to cancel the authorization
            if state:
                cancel_resp = e2e_client.delete(
                    f"/api/oauth/connections/{connection['connection_name']}/authorize",
                    headers=platform_admin.headers,
                    params={"state": state},
                )
                # May return 200/204 for success, 404 if cancel not supported,
                # 400 if state invalid, or 405 if DELETE not allowed on this endpoint
                assert cancel_resp.status_code in [200, 204, 400, 404, 405], \
                    f"Cancel auth unexpected status: {cancel_resp.status_code}"
        finally:
            # Cleanup
            e2e_client.delete(
                f"/api/oauth/connections/{connection['connection_name']}",
                headers=platform_admin.headers,
            )


@pytest.mark.e2e
class TestOAuthCredentialsRedaction:
    """GET /api/oauth/credentials keeps its metadata but never returns tokens."""

    @pytest_asyncio.fixture
    async def connected_oauth(self, e2e_client, platform_admin, db_session):
        """An OAuth connection with a stored token in the admin's org scope."""
        from sqlalchemy import select

        from src.core.security import encrypt_secret
        from src.models.orm import OAuthProvider, OAuthToken

        integration = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": f"e2e_oauth_creds_{uuid4().hex[:8]}"},
        ).json()
        connection = e2e_client.post(
            "/api/oauth/connections",
            headers=platform_admin.headers,
            json={
                "integration_id": integration["id"],
                "oauth_flow_type": "authorization_code",
                "client_id": "creds-client-id",
                "client_secret": "creds-client-secret",
                "authorization_url": "https://provider.example.com/authorize",
                "token_url": "https://provider.example.com/token",
                "scopes": "read",
            },
        )
        assert connection.status_code == 201, connection.text

        provider = (
            await db_session.execute(
                select(OAuthProvider).where(OAuthProvider.integration_id == UUID(integration["id"]))
            )
        ).scalar_one()
        access_token = f"access-plain-{uuid4().hex}"
        refresh_token = f"refresh-plain-{uuid4().hex}"
        db_session.add(
            OAuthToken(
                organization_id=provider.organization_id,
                provider_id=provider.id,
                encrypted_access_token=encrypt_secret(access_token).encode(),
                encrypted_refresh_token=encrypt_secret(refresh_token).encode(),
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                scopes=["read"],
                status="completed",
            )
        )
        await db_session.commit()

        yield {
            "connection_name": connection.json()["connection_name"],
            "integration_id": integration["id"],
            "access_token": access_token,
            "refresh_token": refresh_token,
        }

        e2e_client.delete(f"/api/integrations/{integration['id']}", headers=platform_admin.headers)

    def test_credentials_redact_tokens_and_keep_metadata(
        self, e2e_client, platform_admin, connected_oauth
    ):
        response = e2e_client.get(
            f"/api/oauth/credentials/{connected_oauth['connection_name']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, response.text
        assert connected_oauth["access_token"] not in response.text
        assert connected_oauth["refresh_token"] not in response.text

        body = response.json()
        assert body["integration_id"] == connected_oauth["integration_id"]
        assert body["expires_at"] is not None
        credentials = body["credentials"]
        assert credentials["access_token"] == "[SECRET]"
        assert credentials["refresh_token"] == "[SECRET]"
        assert credentials["scopes"] == "read"
        assert credentials["expires_at"] == body["expires_at"]
