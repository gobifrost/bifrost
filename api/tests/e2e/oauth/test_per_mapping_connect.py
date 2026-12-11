"""E2E: per-mapping OAuth authorize endpoint returns a URL with our state token."""

from urllib.parse import urlparse, parse_qs
from uuid import UUID

import pytest
import pytest_asyncio

from src.models.orm import OAuthProvider, OAuthToken


@pytest.mark.e2e
class TestPerMappingAuthorize:
    """Test per-mapping OAuth authorize endpoint."""

    @pytest_asyncio.fixture
    async def integration_with_oauth(self, e2e_client, platform_admin, db_session):
        """Create an integration with an authorization_code OAuth provider."""
        from uuid import uuid4

        integration_name = f"e2e_per_mapping_oauth_{uuid4().hex[:8]}"

        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert response.status_code == 201, f"Create integration failed: {response.text}"
        integration = response.json()

        integration_id = UUID(integration["id"])
        oauth_provider = OAuthProvider(
            provider_name=f"test_provider_{uuid4().hex[:6]}",
            display_name="Test OAuth Provider",
            oauth_flow_type="authorization_code",
            client_id="test-client-id",
            encrypted_client_secret=b"encrypted_secret",
            authorization_url="https://login.example.com/authorize",
            token_url="https://login.example.com/token",
            scopes=["read", "write"],
            redirect_uri="/api/oauth/callback/test_provider",
            integration_id=integration_id,
        )
        db_session.add(oauth_provider)
        await db_session.commit()
        await db_session.refresh(oauth_provider)

        yield {"integration": integration, "oauth_provider": oauth_provider}

        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    @pytest.mark.asyncio
    async def test_authorize_for_mapping_returns_signed_state(
        self, e2e_client, platform_admin, integration_with_oauth, org1
    ):
        """Per-mapping authorize endpoint returns a URL with a signed state token."""
        integration = integration_with_oauth["integration"]
        oauth_provider = integration_with_oauth["oauth_provider"]

        # Create a mapping (no token yet)
        mapping_resp = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "test-entity-123",
                "entity_name": "Test Entity",
            },
        )
        assert mapping_resp.status_code == 201, f"Create mapping failed: {mapping_resp.text}"
        mapping_id = mapping_resp.json()["id"]

        try:
            # Request authorize URL for this mapping
            resp = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}/oauth/authorize",
                headers=platform_admin.headers,
                json={"redirect_uri": "http://localhost:3000/callback"},
            )
            assert resp.status_code == 200, f"Authorize failed: {resp.text}"
            body = resp.json()
            assert "authorization_url" in body

            parsed = urlparse(body["authorization_url"])
            qs = parse_qs(parsed.query)
            assert "state" in qs, "state param missing from authorization URL"
            # The state must be our signed token (contains a "." separating body + sig)
            state_token = qs["state"][0]
            assert "." in state_token, "state token is not a signed token (missing '.')"

            # And it must round-trip back to our mapping
            from src.services.oauth_state import decode_state

            payload = decode_state(state_token)
            assert payload["mapping_id"] == mapping_id
            assert payload["provider_id"] == str(oauth_provider.id)
        finally:
            # Cleanup mapping
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
            )

    @pytest.mark.asyncio
    async def test_authorize_for_mapping_404_on_missing_mapping(
        self, e2e_client, platform_admin, integration_with_oauth
    ):
        """Returns 404 when mapping does not exist."""
        integration = integration_with_oauth["integration"]
        from uuid import uuid4

        fake_mapping_id = str(uuid4())
        resp = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings/{fake_mapping_id}/oauth/authorize",
            headers=platform_admin.headers,
            json={"redirect_uri": "http://localhost:3000/callback"},
        )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_authorize_for_mapping_404_on_missing_integration(
        self, e2e_client, platform_admin
    ):
        """Returns 404 when integration does not exist."""
        from uuid import uuid4

        fake_integration_id = str(uuid4())
        fake_mapping_id = str(uuid4())
        resp = e2e_client.post(
            f"/api/integrations/{fake_integration_id}/mappings/{fake_mapping_id}/oauth/authorize",
            headers=platform_admin.headers,
            json={"redirect_uri": "http://localhost:3000/callback"},
        )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_authorize_for_mapping_400_client_credentials(
        self, e2e_client, platform_admin, db_session, org1
    ):
        """Returns 400 for client_credentials flow (no authorization_url)."""
        from uuid import UUID, uuid4

        integration_name = f"e2e_cc_mapping_{uuid4().hex[:8]}"
        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert response.status_code == 201
        integration = response.json()
        integration_id = UUID(integration["id"])

        oauth_provider = OAuthProvider(
            provider_name=f"cc_provider_{uuid4().hex[:6]}",
            oauth_flow_type="client_credentials",
            client_id="test-client-id",
            encrypted_client_secret=b"encrypted_secret",
            token_url="https://login.example.com/token",
            integration_id=integration_id,
        )
        db_session.add(oauth_provider)
        await db_session.commit()

        # Create a mapping
        mapping_resp = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "cc-entity",
                "entity_name": "CC Entity",
            },
        )
        assert mapping_resp.status_code == 201
        mapping_id = mapping_resp.json()["id"]

        try:
            resp = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}/oauth/authorize",
                headers=platform_admin.headers,
                json={"redirect_uri": "http://localhost:3000/callback"},
            )
            assert resp.status_code == 400
            assert "client_credentials" in resp.json()["detail"]
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
            )
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )


@pytest.mark.e2e
class TestPerMappingDisconnect:
    """Test per-mapping OAuth disconnect endpoint."""

    @pytest_asyncio.fixture
    async def integration_with_oauth(self, e2e_client, platform_admin, db_session):
        """Create an integration with an authorization_code OAuth provider."""
        from uuid import uuid4

        integration_name = f"e2e_disconnect_oauth_{uuid4().hex[:8]}"

        response = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert response.status_code == 201, f"Create integration failed: {response.text}"
        integration = response.json()

        integration_id = UUID(integration["id"])
        oauth_provider = OAuthProvider(
            provider_name=f"test_provider_{uuid4().hex[:6]}",
            display_name="Test OAuth Provider",
            oauth_flow_type="authorization_code",
            client_id="test-client-id",
            encrypted_client_secret=b"encrypted_secret",
            authorization_url="https://login.example.com/authorize",
            token_url="https://login.example.com/token",
            scopes=["read", "write"],
            redirect_uri="/api/oauth/callback/test_provider",
            integration_id=integration_id,
        )
        db_session.add(oauth_provider)
        await db_session.commit()
        await db_session.refresh(oauth_provider)

        yield {"integration": integration, "oauth_provider": oauth_provider}

        e2e_client.delete(
            f"/api/integrations/{integration['id']}",
            headers=platform_admin.headers,
        )

    @pytest.mark.asyncio
    async def test_disconnect_mapping_clears_token_link_and_deletes_token(
        self, e2e_client, platform_admin, db_session, org1, integration_with_oauth
    ):
        """Disconnect clears oauth_token_id and deletes the OAuthToken row."""
        integration = integration_with_oauth["integration"]

        # Create a mapping
        mapping_resp = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "disconnect-entity-123",
                "entity_name": "Disconnect Test Entity",
            },
        )
        assert mapping_resp.status_code == 201, f"Create mapping failed: {mapping_resp.text}"
        mapping = mapping_resp.json()
        mapping_id = mapping["id"]

        try:
            # Create an OAuthToken and link it to the mapping directly via db_session
            oauth_provider = integration_with_oauth["oauth_provider"]
            token = OAuthToken(
                provider_id=oauth_provider.id,
                encrypted_access_token=b"encrypted_access_token",
                scopes=["read", "write"],
            )
            db_session.add(token)
            await db_session.commit()
            await db_session.refresh(token)
            token_id = token.id

            # Link the token to the mapping via direct DB update
            from sqlalchemy import update
            from src.models.orm import IntegrationMapping

            await db_session.execute(
                update(IntegrationMapping)
                .where(IntegrationMapping.id == UUID(mapping_id))
                .values(oauth_token_id=token_id)
            )
            await db_session.commit()

            # Verify link is in place via GET
            get_resp = e2e_client.get(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
            )
            assert get_resp.status_code == 200, f"GET mapping failed: {get_resp.text}"
            assert get_resp.json()["oauth_token_id"] == str(token_id)

            # POST disconnect
            disconnect_resp = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}/oauth/disconnect",
                headers=platform_admin.headers,
            )
            assert disconnect_resp.status_code == 204, f"Disconnect failed: {disconnect_resp.text}"
            assert disconnect_resp.content == b""

            # GET mapping — oauth_token_id must be None
            get_after = e2e_client.get(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
            )
            assert get_after.status_code == 200, f"GET after disconnect failed: {get_after.text}"
            assert get_after.json()["oauth_token_id"] is None

            # Verify the OAuthToken row is deleted
            db_session.expire_all()
            deleted_token = await db_session.get(OAuthToken, token_id)
            assert deleted_token is None, "OAuthToken row should have been deleted"

        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
            )

    @pytest.mark.asyncio
    async def test_mapping_list_includes_connection_status(
        self, e2e_client, platform_admin, db_session, org1, integration_with_oauth
    ):
        """Mapping list response includes connection_status from the per-mapping OAuth token."""
        integration = integration_with_oauth["integration"]

        # Create a mapping
        mapping_resp = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "status-entity-456",
                "entity_name": "Status Test Entity",
            },
        )
        assert mapping_resp.status_code == 201, f"Create mapping failed: {mapping_resp.text}"
        mapping = mapping_resp.json()
        mapping_id = mapping["id"]

        try:
            # Create an OAuthToken with status="completed" and link it to the mapping
            oauth_provider = integration_with_oauth["oauth_provider"]
            token = OAuthToken(
                provider_id=oauth_provider.id,
                encrypted_access_token=b"encrypted_access_token",
                scopes=["read", "write"],
                status="completed",
                status_message="Connected successfully",
            )
            db_session.add(token)
            await db_session.commit()
            await db_session.refresh(token)
            token_id = token.id

            # Link the token to the mapping via direct DB update
            from sqlalchemy import update
            from src.models.orm import IntegrationMapping

            await db_session.execute(
                update(IntegrationMapping)
                .where(IntegrationMapping.id == UUID(mapping_id))
                .values(oauth_token_id=token_id)
            )
            await db_session.commit()

            # GET /api/integrations/{integration_id}/mappings
            list_resp = e2e_client.get(
                f"/api/integrations/{integration['id']}/mappings",
                headers=platform_admin.headers,
            )
            assert list_resp.status_code == 200, f"List mappings failed: {list_resp.text}"
            items = list_resp.json()["items"]

            # Find our mapping in the list
            our_mapping = next((m for m in items if m["id"] == mapping_id), None)
            assert our_mapping is not None, f"Mapping {mapping_id} not found in list"
            assert our_mapping["connection_status"] == "completed"
            assert our_mapping["connection_message"] == "Connected successfully"

        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
            )

    @pytest.mark.asyncio
    async def test_integration_list_counts_default_and_override_connections(
        self, e2e_client, platform_admin, db_session, org1, integration_with_oauth
    ):
        """List health includes the default token and distinct mapping overrides."""
        from sqlalchemy import update
        from src.models.orm import IntegrationMapping

        integration = integration_with_oauth["integration"]
        oauth_provider = integration_with_oauth["oauth_provider"]
        mapping_resp = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={
                "organization_id": str(org1["id"]),
                "entity_id": "health-summary-entity",
            },
        )
        assert mapping_resp.status_code == 201
        mapping_id = UUID(mapping_resp.json()["id"])

        default_token = OAuthToken(
            provider_id=oauth_provider.id,
            organization_id=None,
            encrypted_access_token=b"default-access-token",
            status="connected",
        )
        override_token = OAuthToken(
            provider_id=oauth_provider.id,
            organization_id=UUID(org1["id"]),
            encrypted_access_token=b"override-access-token",
            status="failed",
        )
        db_session.add_all([default_token, override_token])
        await db_session.flush()
        await db_session.execute(
            update(IntegrationMapping)
            .where(IntegrationMapping.id == mapping_id)
            .values(oauth_token_id=override_token.id)
        )
        await db_session.commit()

        response = e2e_client.get(
            "/api/integrations",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200
        summary = next(
            item
            for item in response.json()["items"]
            if item["id"] == integration["id"]
        )
        assert summary["mapping_count"] == 1
        assert summary["connected_count"] == 1
        assert summary["needs_reconnection_count"] == 1
        assert summary["connection_status_counts"] == {
            "connected": 1,
            "failed": 1,
        }


@pytest.mark.e2e
class TestPerMappingRefresh:
    """POST /mappings/{id}/oauth/refresh proactively refreshes a per-row token."""

    @pytest.mark.asyncio
    async def test_refresh_404_when_no_mapping(self, e2e_client, platform_admin):
        from uuid import uuid4

        resp = e2e_client.post(
            f"/api/integrations/{uuid4()}/mappings/{uuid4()}/oauth/refresh",
            headers=platform_admin.headers,
        )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_refresh_400_when_mapping_has_no_token(
        self, e2e_client, platform_admin, org1
    ):
        from uuid import uuid4

        # Create a bare integration + mapping with no oauth_token_id
        integ_resp = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": f"e2e_refresh_no_token_{uuid4().hex[:8]}"},
        )
        assert integ_resp.status_code == 201
        integration = integ_resp.json()

        try:
            mapping_resp = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings",
                headers=platform_admin.headers,
                json={"organization_id": str(org1["id"]), "entity_id": "x"},
            )
            assert mapping_resp.status_code == 201
            mapping_id = mapping_resp.json()["id"]

            refresh_resp = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}/oauth/refresh",
                headers=platform_admin.headers,
            )
            assert refresh_resp.status_code == 400
            assert "no per-row oauth connection" in refresh_resp.json()["detail"].lower()
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )


@pytest.mark.e2e
class TestEmptyEntityId:
    """Mappings can be created and updated with an empty entity_id.

    This supports the per-mapping OAuth Connect flow: a user can create a
    mapping ahead of time (or implicitly by clicking Connect) and the OAuth
    callback fills entity_id from the provider's entity_id_source config.
    """

    @pytest.mark.asyncio
    async def test_create_mapping_with_empty_entity_id(
        self, e2e_client, platform_admin, org1
    ):
        """POST /mappings accepts entity_id="" (was previously blocked by min_length=1)."""
        from uuid import uuid4

        integration_name = f"e2e_empty_entity_{uuid4().hex[:8]}"
        integ_resp = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert integ_resp.status_code == 201
        integration = integ_resp.json()

        try:
            mapping_resp = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings",
                headers=platform_admin.headers,
                json={
                    "organization_id": str(org1["id"]),
                    "entity_id": "",
                    "entity_name": "",
                },
            )
            assert mapping_resp.status_code == 201, mapping_resp.text
            mapping = mapping_resp.json()
            assert mapping["entity_id"] == ""
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

    @pytest.mark.asyncio
    async def test_update_mapping_clears_entity_id(
        self, e2e_client, platform_admin, org1
    ):
        """PUT /mappings/{id} accepts entity_id="" so a user can clear the field."""
        from uuid import uuid4

        integration_name = f"e2e_clear_entity_{uuid4().hex[:8]}"
        integ_resp = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert integ_resp.status_code == 201
        integration = integ_resp.json()

        try:
            mapping_resp = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings",
                headers=platform_admin.headers,
                json={
                    "organization_id": str(org1["id"]),
                    "entity_id": "initial-value",
                    "entity_name": "Initial",
                },
            )
            assert mapping_resp.status_code == 201
            mapping_id = mapping_resp.json()["id"]

            put_resp = e2e_client.put(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
                json={"entity_id": ""},
            )
            assert put_resp.status_code == 200, put_resp.text
            assert put_resp.json()["entity_id"] == ""
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

    @pytest.mark.asyncio
    async def test_batch_upsert_accepts_empty_entity_id(
        self, e2e_client, platform_admin, org1
    ):
        """POST /mappings/batch accepts entity_id="" entries."""
        from uuid import uuid4

        integration_name = f"e2e_batch_empty_{uuid4().hex[:8]}"
        integ_resp = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert integ_resp.status_code == 201
        integration = integ_resp.json()

        try:
            batch_resp = e2e_client.post(
                f"/api/integrations/{integration['id']}/mappings/batch",
                headers=platform_admin.headers,
                json={
                    "mappings": [
                        {"organization_id": str(org1["id"]), "entity_id": ""}
                    ]
                },
            )
            assert batch_resp.status_code == 200, batch_resp.text
            assert batch_resp.json()["created"] == 1
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )


@pytest.mark.e2e
class TestEntityIdSourceConfig:
    """PATCH /oauth/entity_id_source persists the picker selection."""

    @pytest.mark.asyncio
    async def test_patch_sets_entity_id_source(
        self, e2e_client, platform_admin, db_session
    ):
        from uuid import uuid4
        from src.models.orm import OAuthProvider as _OP

        integration_name = f"e2e_eid_source_{uuid4().hex[:8]}"
        integ_resp = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert integ_resp.status_code == 201
        integration = integ_resp.json()
        integration_id = UUID(integration["id"])

        provider = _OP(
            provider_name=f"prov_{uuid4().hex[:6]}",
            oauth_flow_type="authorization_code",
            client_id="x",
            encrypted_client_secret=b"x",
            token_url="https://example.com/token",
            integration_id=integration_id,
        )
        db_session.add(provider)
        await db_session.commit()
        await db_session.refresh(provider)
        provider_id = provider.id

        try:
            resp = e2e_client.patch(
                f"/api/integrations/{integration['id']}/oauth/entity_id_source",
                headers=platform_admin.headers,
                json={"type": "id_token_claim", "key": "tid"},
            )
            assert resp.status_code == 200, resp.text

            db_session.expire_all()
            refetched = await db_session.get(_OP, provider_id)
            assert refetched.entity_id_source == {"type": "id_token_claim", "key": "tid"}
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

    @pytest.mark.asyncio
    async def test_patch_with_apply_to_mapping_backfills_entity_id(
        self, e2e_client, platform_admin, db_session, org1
    ):
        from uuid import uuid4
        from src.models.orm import OAuthProvider as _OP

        integration_name = f"e2e_eid_apply_{uuid4().hex[:8]}"
        integ_resp = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        integration = integ_resp.json()
        integration_id = UUID(integration["id"])

        provider = _OP(
            provider_name=f"prov_{uuid4().hex[:6]}",
            oauth_flow_type="authorization_code",
            client_id="x",
            encrypted_client_secret=b"x",
            token_url="https://example.com/token",
            integration_id=integration_id,
        )
        db_session.add(provider)
        await db_session.commit()

        mapping_resp = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={"organization_id": str(org1["id"]), "entity_id": ""},
        )
        assert mapping_resp.status_code == 201
        mapping_id = mapping_resp.json()["id"]

        try:
            resp = e2e_client.patch(
                f"/api/integrations/{integration['id']}/oauth/entity_id_source",
                headers=platform_admin.headers,
                json={
                    "type": "id_token_claim",
                    "key": "tid",
                    "apply_to_mapping_id": mapping_id,
                    "apply_value": "tenant-uuid-from-picker",
                },
            )
            assert resp.status_code == 200, resp.text

            get_resp = e2e_client.get(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
            )
            assert get_resp.json()["entity_id"] == "tenant-uuid-from-picker"
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )


@pytest.mark.e2e
class TestClearEntityIdSource:
    """DELETE /oauth/entity_id_source nulls the source and optionally clears mappings."""

    @pytest.mark.asyncio
    async def test_delete_clears_source_only_by_default(
        self, e2e_client, platform_admin, db_session, org1
    ):
        from uuid import uuid4
        from src.models.orm import OAuthProvider as _OP

        integration_name = f"e2e_clear_eid_{uuid4().hex[:8]}"
        integ_resp = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        assert integ_resp.status_code == 201
        integration = integ_resp.json()
        integration_id = UUID(integration["id"])

        provider = _OP(
            provider_name=f"prov_{uuid4().hex[:6]}",
            oauth_flow_type="authorization_code",
            client_id="x",
            encrypted_client_secret=b"x",
            token_url="https://example.com/token",
            integration_id=integration_id,
            entity_id_source={"type": "id_token_claim", "key": "tid"},
        )
        db_session.add(provider)
        await db_session.commit()
        await db_session.refresh(provider)
        provider_id = provider.id

        mapping_resp = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={"organization_id": str(org1["id"]), "entity_id": "tenant-abc"},
        )
        assert mapping_resp.status_code == 201
        mapping_id = mapping_resp.json()["id"]

        try:
            resp = e2e_client.delete(
                f"/api/integrations/{integration['id']}/oauth/entity_id_source",
                headers=platform_admin.headers,
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["entity_id_source"] is None
            assert resp.json()["cleared_mapping_count"] == 0

            db_session.expire_all()
            refetched = await db_session.get(_OP, provider_id)
            assert refetched.entity_id_source is None

            # Mapping value untouched by default
            get_resp = e2e_client.get(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
            )
            assert get_resp.json()["entity_id"] == "tenant-abc"
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

    @pytest.mark.asyncio
    async def test_delete_with_clear_mappings_blanks_entity_ids(
        self, e2e_client, platform_admin, db_session, org1
    ):
        from uuid import uuid4
        from src.models.orm import OAuthProvider as _OP

        integration_name = f"e2e_clear_eid_full_{uuid4().hex[:8]}"
        integ_resp = e2e_client.post(
            "/api/integrations",
            headers=platform_admin.headers,
            json={"name": integration_name},
        )
        integration = integ_resp.json()
        integration_id = UUID(integration["id"])

        provider = _OP(
            provider_name=f"prov_{uuid4().hex[:6]}",
            oauth_flow_type="authorization_code",
            client_id="x",
            encrypted_client_secret=b"x",
            token_url="https://example.com/token",
            integration_id=integration_id,
            entity_id_source={"type": "id_token_claim", "key": "tid"},
        )
        db_session.add(provider)
        await db_session.commit()

        mapping_resp = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings",
            headers=platform_admin.headers,
            json={"organization_id": str(org1["id"]), "entity_id": "tenant-xyz"},
        )
        mapping_id = mapping_resp.json()["id"]

        try:
            resp = e2e_client.delete(
                f"/api/integrations/{integration['id']}/oauth/entity_id_source"
                "?clear_mappings=true",
                headers=platform_admin.headers,
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["entity_id_source"] is None
            assert resp.json()["cleared_mapping_count"] == 1

            get_resp = e2e_client.get(
                f"/api/integrations/{integration['id']}/mappings/{mapping_id}",
                headers=platform_admin.headers,
            )
            assert get_resp.json()["entity_id"] == ""
        finally:
            e2e_client.delete(
                f"/api/integrations/{integration['id']}",
                headers=platform_admin.headers,
            )

@pytest.mark.e2e
@pytest.mark.asyncio
async def test_mapping_oauth_round_trip_stores_token_in_mapping_scope(
    e2e_client, secrets_reader_platform_admin, db_session, org1
):
    """Exercise the API, fixture provider, Redis nonce and persisted mapping token."""
    import httpx
    from sqlalchemy import select
    from uuid import uuid4
    from src.core.security import decrypt_secret
    from src.models.orm import IntegrationMapping

    headers = secrets_reader_platform_admin.headers
    integration = e2e_client.post(
        "/api/integrations", headers=headers, json={"name": f"oauth_roundtrip_{uuid4().hex[:8]}"}
    )
    assert integration.status_code == 201, integration.text
    integration = integration.json()
    try:
        connection = e2e_client.post("/api/oauth/connections", headers=headers, json={
            "integration_id": integration["id"], "oauth_flow_type": "authorization_code",
            "client_id": "scheduler-fixture-client", "client_secret": "scheduler-fixture-secret",
            "authorization_url": "https://fixture.example.test/oauth/authorize",
            "token_url": "https://fixture.example.test/oauth/token", "scopes": "fixture.read",
        })
        assert connection.status_code == 201, connection.text
        provider = (await db_session.execute(select(OAuthProvider).where(
            OAuthProvider.integration_id == UUID(integration["id"])
        ))).scalar_one()
        provider.authorization_url = "http://scheduler-fixtures:8080/oauth/authorize"
        provider.token_url = "http://scheduler-fixtures:8080/oauth/token"
        await db_session.commit()
        mapping = e2e_client.post(f"/api/integrations/{integration['id']}/mappings", headers=headers,
                                  json={"organization_id": str(org1["id"]), "entity_id": "fixture"})
        assert mapping.status_code == 201, mapping.text
        mapping_id = UUID(mapping.json()["id"])
        redirect_uri = "http://client:80/oauth/callback"
        authorize = e2e_client.post(
            f"/api/integrations/{integration['id']}/mappings/{mapping_id}/oauth/authorize",
            headers=headers, json={"redirect_uri": redirect_uri},
        )
        assert authorize.status_code == 200, authorize.text
        async with httpx.AsyncClient(follow_redirects=False) as client:
            provider_response = await client.get(authorize.json()["authorization_url"])
        assert provider_response.status_code == 302
        params = parse_qs(urlparse(provider_response.headers["location"]).query)
        callback = e2e_client.post(
            f"/api/oauth/callback/{integration['name']}", headers=headers,
            json={"code": params["code"][0], "state": params["state"][0], "redirect_uri": redirect_uri},
        )
        assert callback.status_code == 200, callback.text
        assert callback.json()["success"] is True
        db_session.expire_all()
        row = await db_session.get(IntegrationMapping, mapping_id)
        assert row is not None and row.oauth_token_id is not None
        token = await db_session.get(OAuthToken, row.oauth_token_id)
        assert token is not None and token.organization_id == UUID(str(org1["id"]))
        assert decrypt_secret(token.encrypted_access_token.decode()) == "scheduler-fixture-access-authorized"
        assert decrypt_secret(token.encrypted_refresh_token.decode()) == "scheduler-fixture-refresh"
        tokens = (await db_session.execute(select(OAuthToken).where(OAuthToken.provider_id == token.provider_id))).scalars().all()
        assert len(tokens) == 1
    finally:
        e2e_client.delete(f"/api/integrations/{integration['id']}", headers=headers)
