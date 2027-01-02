"""Account credential management requires the user's live browser session."""

from dataclasses import replace
from uuid import uuid4

import pytest

from tests.e2e.fixtures.setup import _anonymous_client, _login_user


@pytest.mark.e2e
def test_account_management_requires_matching_live_browser_session(platform_admin):
    user = _login_user(replace(platform_admin))
    assert user.access_token and user.refresh_token
    routes = [
        ("POST", "/auth/mfa/totp/setup", None),
        ("POST", "/auth/mfa/totp/verify", {"code": "123456"}),
        ("DELETE", "/auth/mfa", {"mfa_code": "123456"}),
        ("POST", "/auth/mfa/recovery-codes/regenerate", {"mfa_code": "123456"}),
        ("GET", "/auth/mfa/trusted-devices", None),
        ("DELETE", "/auth/mfa/trusted-devices", None),
        ("DELETE", f"/auth/mfa/trusted-devices/{uuid4()}", None),
        ("POST", "/auth/passkeys/register/options", {}),
        ("POST", "/auth/passkeys/register/verify", {"credential": {}}),
        ("DELETE", f"/auth/passkeys/{uuid4()}", None),
        ("POST", "/api/profile/password", {"new_password": "Example-password-42!"}),
    ]
    with _anonymous_client() as browser:
        for method, path, body in routes:
            response = browser.request(method, path, headers=user.headers, json=body)
            assert response.status_code == 403, (path, response.text)

        other_session = _login_user(replace(platform_admin))
        assert other_session.refresh_token
        browser.cookies.set("refresh_token", other_session.refresh_token)
        response = browser.get("/auth/mfa/trusted-devices", headers=user.headers)
        assert response.status_code == 403, response.text

        browser.cookies.set("refresh_token", user.refresh_token)
        response = browser.get("/auth/mfa/trusted-devices", headers=user.headers)
        assert response.status_code == 200, response.text
        response = browser.post("/auth/logout", headers=user.headers, json={"refresh_token": user.refresh_token})
        assert response.status_code == 200, response.text
        response = browser.get("/auth/mfa/trusted-devices", headers=user.headers)
        assert response.status_code in (401, 403), response.text
