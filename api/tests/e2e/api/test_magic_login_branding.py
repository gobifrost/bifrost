"""App branding is a presentation choice bound to a login credential."""

from uuid import uuid4

import pytest


@pytest.fixture
def magic_login_settings(e2e_client, platform_admin):
    endpoint = "/auth/magic-link/settings"
    headers = platform_admin.headers
    response = e2e_client.get(endpoint, headers=headers)
    assert response.status_code == 200
    original = response.json()["enabled"]

    def set_enabled(enabled: bool) -> None:
        result = e2e_client.put(endpoint, headers=headers, json={"enabled": enabled})
        assert result.status_code == 200
        assert result.json() == {"enabled": enabled, "unavailable_reason": None}

    try:
        yield endpoint, set_enabled
    finally:
        set_enabled(original)

@pytest.mark.e2e
def test_branded_link_uses_the_recipients_organization(
    e2e_client, platform_admin, org1, org2, magic_login_settings,
):
    headers = platform_admin.headers
    slug = f"review-desk-{uuid4().hex[:8]}"
    user = e2e_client.post(
        "/api/users",
        headers=headers,
        json={"email": f"{slug}@example.com", "name": "Review Desk Recipient", "organization_id": org1["id"]},
    )
    assert user.status_code == 201
    user_id = user.json()["id"]
    issue_path = f"/api/users/{user_id}/magic-login-links"
    app_ids = []

    def create_app(org_id, name):
        response = e2e_client.post(
            "/api/applications",
            headers=headers,
            json={
                "name": name, "slug": slug, "organization_id": org_id,
                "app_model": "inline_v1", "access_level": "authenticated",
            },
        )
        assert response.status_code == 201
        app_id = response.json()["id"]
        app_ids.append(app_id)
        return app_id

    try:
        _, set_enabled = magic_login_settings
        set_enabled(True)
        other_app = create_app(org2["id"], "Other Company's App")
        denied = e2e_client.post(issue_path, headers=headers, json={"branding_app_slug": slug})
        assert denied.status_code == 403
        assert denied.json()["detail"] == "Branding app is unavailable"
        removed = e2e_client.delete(f"/api/applications/{other_app}", headers=headers)
        assert removed.status_code == 204
        app_ids.remove(other_app)

        app_id = create_app(org1["id"], "Review Desk")
        issued = e2e_client.post(issue_path, headers=headers, json={"branding_app_slug": slug})
        assert issued.status_code == 201
        token = issued.json()["url"].split("#token=", 1)[1]
        origin = {"Origin": "http://localhost:3000"}

        def presentation():
            return e2e_client.post("/auth/magic-link/presentation", headers=origin, json={"token": token})

        result = presentation()
        assert result.status_code == 200
        assert result.headers["Cache-Control"] == "no-store"
        assert result.json() == {"display_name": None, "app_name": "Review Desk", "app_logo_webp": None}

        removed = e2e_client.delete(f"/api/applications/{app_id}", headers=headers)
        assert removed.status_code == 204
        app_ids.remove(app_id)
        result = presentation()
        assert result.json() == {"display_name": None, "app_name": None, "app_logo_webp": None}
    finally:
        for app_id in app_ids:
            e2e_client.delete(f"/api/applications/{app_id}", headers=headers)
        e2e_client.delete(f"/api/users/{user_id}", headers=headers)


@pytest.mark.e2e
def test_only_a_platform_admin_can_enable_magic_login(
    e2e_client, platform_admin, org1_user, org1, magic_login_settings,
):
    endpoint, set_enabled = magic_login_settings
    headers = platform_admin.headers
    deny_read = e2e_client.get(endpoint, headers=org1_user.headers)
    deny_write = e2e_client.put(endpoint, headers=org1_user.headers, json={"enabled": True})
    assert deny_read.status_code == deny_write.status_code == 403

    user = e2e_client.post(
        "/api/users", headers=headers,
        json={"email": f"magic-settings-{uuid4().hex}@example.com", "name": "Test Recipient", "organization_id": org1["id"]},
    )
    assert user.status_code == 201
    user_id = user.json()["id"]
    try:
        issue_path = f"/api/users/{user_id}/magic-login-links"
        set_enabled(False)
        disabled = e2e_client.post(issue_path, headers=headers, json={})
        assert disabled.status_code == 404

        set_enabled(True)
        issued = e2e_client.post(issue_path, headers=headers, json={})
        assert issued.status_code == 201
        token = issued.json()["url"].split("#token=", 1)[1]

        set_enabled(False)
        redeem = e2e_client.post(
            "/auth/magic-link/redeem",
            headers={"Origin": "http://localhost:3000"},
            json={"token": token},
        )
        assert redeem.status_code == 404
    finally:
        e2e_client.delete(f"/api/users/{user_id}", headers=headers)
