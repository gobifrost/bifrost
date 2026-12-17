"""Browser impersonation uses a browser-wide, fail-closed cookie marker."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from http.cookies import SimpleCookie
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from src.core.security import create_access_token
from src.models.orm.applications import Application
from src.models.orm.audit import AuditLog
from src.models.orm.executions import Execution
from tests.e2e.conftest import write_and_register
from tests.e2e.fixtures.setup import _anonymous_client, _login_user
from tests.e2e.fixtures.users import E2EUser


def _cookie_value(response, name: str) -> str:
    for header in response.headers.get_list("set-cookie"):
        parsed = SimpleCookie()
        parsed.load(header)
        if name in parsed:
            return parsed[name].value
    raise AssertionError(f"Response did not set {name}")


@contextmanager
def _owned_browser_session(user: E2EUser) -> Iterator[tuple[httpx.Client, E2EUser]]:
    """Create and revoke a browser login without mutating shared fixture tokens."""
    caller = _login_user(replace(user))
    assert caller.access_token is not None
    assert caller.refresh_token is not None

    with _anonymous_client() as browser:
        csrf_token = uuid4().hex
        browser.cookies.set("csrf_token", csrf_token)
        browser.headers["X-CSRF-Token"] = csrf_token
        try:
            yield browser, caller
        finally:
            ended = browser.post("/auth/impersonation/end", headers=caller.headers)
            assert ended.status_code == 204, ended.text

            logged_out = browser.post(
                "/auth/logout",
                headers=caller.headers,
                json={"refresh_token": caller.refresh_token},
            )
            assert logged_out.status_code == 200, logged_out.text


@pytest.mark.e2e
def test_browser_impersonation_cookie_overrides_human_credentials_and_exits_fail_closed(
    platform_admin, org1_user
) -> None:
    with _owned_browser_session(platform_admin) as (browser, caller):
        # The credential exchange used a separate client, so there are no auth cookies yet.
        non_browser = browser.post(
            f"/auth/impersonate/{org1_user.user_id}",
            headers=caller.headers,
        )
        assert non_browser.status_code == 403

        browser.cookies.set("access_token", caller.access_token)
        browser.cookies.set("refresh_token", caller.refresh_token)
        original_cookie = (
            f"access_token={caller.access_token}; refresh_token={caller.refresh_token}; "
            f"csrf_token={browser.cookies['csrf_token']}"
        )
        started = browser.post(
            f"/auth/impersonate/{org1_user.user_id}",
            headers=caller.headers,
        )

        assert started.status_code == 200, started.text
        payload = started.json()
        assert payload["token_type"] == "bearer"
        assert payload["expires_in"] == 1800
        assert set(payload) == {"access_token", "token_type", "expires_in"}

        marker = _cookie_value(started, "impersonation_token")
        active_cookie = f"impersonation_token={marker}; {original_cookie}"

        # The marker drives ordinary browser requests, including cookie-only calls.
        target_me = browser.get("/auth/me")
        assert target_me.status_code == 200
        assert target_me.json()["id"] == str(org1_user.user_id)

        # A human bearer credential cannot silently escape browser-wide impersonation.
        target_with_bearer = browser.get("/auth/me", headers=caller.headers)
        assert target_with_bearer.status_code == 200
        assert target_with_bearer.json()["id"] == str(org1_user.user_id)

        # Refresh would otherwise replace the operator's login cookie and end the state.
        refresh = browser.post("/auth/refresh")
        assert refresh.status_code == 401

        for path in ("/auth/device/authorize", "/auth/device/deny"):
            device = browser.post(
                path,
                headers=caller.headers,
                json={"user_code": "ABCD-EFGH"},
            )
            assert device.status_code == 403

        # Temporary support authority cannot enroll a lasting target login.
        for path, body in (
            ("/auth/passkeys/register/options", {}),
            ("/auth/passkeys/register/verify", {"credential": {}}),
            ("/auth/mfa/totp/setup", {}),
            ("/auth/mfa/totp/verify", {"code": "123456"}),
            ("/auth/mfa/recovery-codes/regenerate", {"mfa_code": "123456"}),
            ("/api/profile/password", {"new_password": "New-password-42!"}),
        ):
            denied = browser.post(path, headers=caller.headers, json=body)
            assert denied.status_code == 403, (path, denied.text)
            assert "Exit impersonation" in denied.text

        token = payload["access_token"]
        nested = browser.post(
            f"/auth/impersonate/{caller.user_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert nested.status_code == 403

        # Exit deliberately authenticates the original operator, bypassing marker override.
        ended = browser.post("/auth/impersonation/end", headers=caller.headers)
        assert ended.status_code == 204
        assert "impersonation_token=\"\"" in ended.headers["set-cookie"]

        revoked = browser.get("/auth/me", headers={"Cookie": active_cookie})
        assert revoked.status_code == 401

        # Exit remains an idempotent cleanup when the session record is already gone.
        ended_again = browser.post(
            "/auth/impersonation/end",
            headers={**caller.headers, "Cookie": active_cookie},
        )
        assert ended_again.status_code == 204

        # An expired signed marker still cannot make the browser fall back to admin,
        # and Exit can clear it with the original live refresh session.
        expired_marker = create_access_token(
            {
                "sub": str(org1_user.user_id),
                "email": org1_user.email,
                "org_id": str(org1_user.organization_id),
                "impersonated_by_user_id": str(caller.user_id),
                "impersonation_session_id": "ed02c290-8570-4bc7-ae33-c8b391490159",
            },
            expires_delta=timedelta(seconds=-1),
        )
        expired_cookie = (
            f"impersonation_token={expired_marker}; refresh_token={caller.refresh_token}; "
            f"csrf_token={browser.cookies['csrf_token']}"
        )
        expired = browser.post("/auth/impersonation/end", headers={"Cookie": expired_cookie})
        assert expired.status_code == 204


@pytest_asyncio.fixture
async def identity_app(db_session, e2e_client, platform_admin, org1):
    """Seed V2 App metadata and one runnable workflow without building a bundle."""
    suffix = uuid4().hex
    name = f"impersonation_identity_{suffix}"
    path = f"{name}.py"
    app = Application(
        name="Impersonation Identity",
        slug=f"impersonation-identity-{suffix}",
        organization_id=UUID(org1["id"]),
        app_model="standalone_v2",
        access_level="authenticated",
    )
    db_session.add(app)
    await db_session.commit()
    source = f"""from bifrost import context, workflow

@workflow(name={name!r})
async def {name}():
    return {{"user_id": str(context.user_id)}}
"""
    admin = platform_admin.headers
    try:
        workflow = write_and_register(
            e2e_client, admin, path, source, name, organization_id=org1["id"],
        )
        shared = e2e_client.patch(
            f"/api/workflows/{workflow['id']}", headers=admin,
            json={"access_level": "authenticated"},
        )
        assert shared.status_code == 200, shared.text
        yield app.id, workflow["id"]
    finally:
        await db_session.delete(app)
        await db_session.commit()
        deleted = e2e_client.delete("/api/files/editor", params={"path": path}, headers=admin)
        assert deleted.status_code == 204, deleted.text


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_impersonated_app_workflow_retains_user_and_operator(
    platform_admin, org1_user, identity_app, db_session,
) -> None:
    app_id, workflow_id = identity_app
    with _owned_browser_session(platform_admin) as (browser, caller):
        browser.cookies.set("access_token", caller.access_token)
        browser.cookies.set("refresh_token", caller.refresh_token)
        started = browser.post(f"/auth/impersonate/{org1_user.user_id}", headers=caller.headers)
        assert started.status_code == 200, started.text

        # Match the same-origin SDK request. Keep the browser cookies and
        # remove the fixture's CSRF header only for this workflow call.
        request = browser.build_request(
            "POST", "/api/workflows/execute",
            headers={
                "Authorization": f"Bearer {started.json()['access_token']}",
                "X-Bifrost-App": str(app_id),
            },
            json={"workflow_id": workflow_id, "sync": True},
        )
        del request.headers["X-CSRF-Token"]
        has_marker = "impersonation_token=" in request.headers.get("Cookie", "")
        assert has_marker
        response = browser.send(request)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == "Success", result.get("error")
        assert result["result"] == {"user_id": str(org1_user.user_id)}

        execution = await db_session.get(Execution, UUID(result["execution_id"]))
        assert execution is not None
        assert execution.executed_by == org1_user.user_id
        assert execution.run_user_id == org1_user.user_id
        assert execution.impersonated_by_user_id == caller.user_id
        assert execution.impersonation_session_id is not None
        operator = await db_session.scalar(
            select(AuditLog.user_id).where(
                AuditLog.action == "auth.impersonation.started",
                AuditLog.resource_id == org1_user.user_id,
                AuditLog.impersonation_session_id == execution.impersonation_session_id,
            )
        )
        assert operator == caller.user_id


@pytest.mark.e2e
def test_browser_impersonation_endpoint_rejects_a_user_without_permission(
    platform_admin, org1_user,
) -> None:
    with _owned_browser_session(org1_user) as (browser, caller):
        browser.cookies.set("access_token", caller.access_token)
        browser.cookies.set("refresh_token", caller.refresh_token)
        response = browser.post(
            f"/auth/impersonate/{platform_admin.user_id}",
            headers=caller.headers,
        )
        assert response.status_code == 403
        assert "permission" in response.json()["detail"].lower()
        assert "impersonation_token" not in response.cookies
