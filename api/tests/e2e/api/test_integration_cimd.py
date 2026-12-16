"""Personal OAuth clients must not become shared or confidential registrations."""
from uuid import uuid4

import pytest


@pytest.mark.e2e
def test_personal_identity_excludes_secrets_and_shared_authorization(
    e2e_client, platform_admin, org1_user, org2_user,
):
    headers = platform_admin.headers
    name = "profile_" + uuid4().hex[:10]
    response = e2e_client.post("/api/integrations", headers=headers, json={
        "name": name, "allow_personal_connections": True,
    })
    assert response.status_code == 201
    integration = response.json()["id"]
    path = f"/api/integrations/{integration}"
    metadata = f"{path}/personal/oauth/client-metadata.json"
    client_id = "http://localhost:3000" + metadata
    provider = {
        "integration_id": integration,
        "oauth_flow_type": "authorization_code",
        "authorization_url": "https://fixture-oauth.example.test/personal/authorize",
        "token_url": "https://fixture-oauth.example.test/personal/token",
        "client_id": client_id,
        "scopes": "profile.read",
    }
    try:
        assert e2e_client.get(metadata).status_code == 404
        secret = e2e_client.post("/api/oauth/connections", headers=headers, json={
            **provider, "client_secret": "fixture-secret",
        })
        assert secret.status_code == 422
        created = e2e_client.post("/api/oauth/connections", headers=headers, json=provider)
        assert created.status_code == 201
        assert e2e_client.get(metadata).json()["client_id"] == client_id
        shared = e2e_client.get(
            f"{path}/oauth/authorize", headers=headers,
            params={"redirect_uri": "http://localhost:3000/oauth/callback"},
        )
        assert shared.status_code == 422
        assert "My Connections" in shared.json()["detail"]
        change = e2e_client.put(
            f"/api/oauth/connections/{name}", headers=headers, json={"client_secret": "fixture-secret"}
        )
        assert change.status_code == 422
        # Personal sign-in doesn't grant access to the definition or to another user's flow.
        personal = f"{path}/personal/oauth"
        redirect = f"http://localhost:3000/oauth/personal/{integration}"
        assert e2e_client.get("/api/integrations", headers=org1_user.headers).status_code == 403
        assert e2e_client.get(f"{path}/mappings", headers=org1_user.headers).status_code == 403
        start = e2e_client.post(
            f"{personal}/authorize", headers=org1_user.headers, json={"redirect_uri": redirect},
        )
        assert start.status_code == 200
        forwarded = e2e_client.post(
            f"{personal}/callback", headers=org2_user.headers,
            json={"redirect_uri": redirect, "state": start.json()["state"], "code": "unused"},
        )
        assert forwarded.status_code == 400
        assert forwarded.json()["detail"] == "Invalid OAuth state"
        disabled = e2e_client.put(path, headers=headers, json={"allow_personal_connections": False})
        assert disabled.status_code == 200
        unavailable = e2e_client.post(
            f"{personal}/authorize", headers=org1_user.headers, json={"redirect_uri": redirect},
        )
        assert unavailable.status_code == 404
        assert e2e_client.get(metadata).status_code == 404
    finally:
        e2e_client.delete(path, headers=headers)
