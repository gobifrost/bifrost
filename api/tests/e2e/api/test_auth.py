"""
E2E tests for authentication flows.

Tests registration, MFA setup, login, logout, token management, and security.
These tests explicitly verify auth flows work correctly.

Note: The platform_admin fixture handles registration and MFA setup.
These tests verify the flows work correctly and test security aspects.
"""

import jwt
import pytest
from uuid import uuid4

from tests.e2e.fixtures.setup import _login_user
from tests.helpers.totp import (
    complete_mfa_login,
    last_accepted_totp_code,
    login_with_totp,
)


@pytest.mark.e2e
class TestHealthCheck:
    """Basic health check tests."""

    def test_health_check(self, e2e_client):
        """Verify API is running."""
        response = e2e_client.get("/health")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"

    def test_health_with_details(self, e2e_client, platform_admin):
        """Health check with service details (requires auth)."""
        response = e2e_client.get(
            "/health",
            headers=platform_admin.headers,
            params={"detail": "true"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"

    def test_live_health_check(self, e2e_client):
        """Verify liveness probe is shallow and public."""
        response = e2e_client.get("/health/live")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"

    def test_ready_health_check(self, e2e_client):
        """Verify readiness reports the core serving dependencies it found healthy."""
        response = e2e_client.get("/health/ready")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert data["components"]["database"]["status"] == "healthy"
        assert data["components"]["redis"]["status"] == "healthy"
        assert data["components"]["s3"]["status"] == "healthy"

    def test_detailed_health_check(self, e2e_client):
        """Verify detailed health reports core dependency components."""
        response = e2e_client.get("/health/detailed")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "healthy"
        assert set(data["components"]) == {"database", "redis", "s3"}
        assert data["components"]["database"]["type"] == "postgresql"
        assert data["components"]["redis"]["type"] == "redis"
        assert data["components"]["s3"]["type"] == "s3"


@pytest.mark.e2e
class TestRegistrationFlow:
    """Test user registration flows."""

    def test_first_user_becomes_platform_admin(self, platform_admin):
        """First user to register should become platform admin."""
        # platform_admin fixture does the registration
        assert platform_admin.is_superuser is True
        assert platform_admin.access_token is not None

    def test_platform_admin_can_access_protected_endpoints(
        self, e2e_client, platform_admin
    ):
        """Verify platform admin has valid token."""
        response = e2e_client.get("/auth/me", headers=platform_admin.headers)
        assert response.status_code == 200
        data = response.json()
        assert data["email"] == platform_admin.email
        assert data["is_superuser"] is True

    def test_org_user_not_superuser(self, org1_user):
        """Org users should not be superusers."""
        assert org1_user.is_superuser is False
        assert org1_user.access_token is not None


@pytest.mark.e2e
class TestMFAFlow:
    """Test MFA setup and verification flows."""

    def test_login_requires_mfa(self, private_client, platform_admin):
        """Login should require MFA for password auth."""
        response = private_client.post(
            "/auth/login",
            data={
                "username": platform_admin.email,
                "password": platform_admin.password,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert response.status_code == 200
        data = response.json()
        # Already has MFA, so should require verification
        assert data.get("mfa_required") is True

    def test_trusted_device_requires_browser_proof_and_respects_revocation(
        self, private_client, platform_admin
    ):
        def login():
            response = private_client.post(
                "/auth/login",
                data={"username": platform_admin.email, "password": platform_admin.password},
            )
            assert response.status_code == 200
            return response.json()

        first = login()
        assert first["mfa_required"]
        verified = complete_mfa_login(
            private_client, first["mfa_token"], platform_admin.totp_secret,
            trust_device=True,
        )
        assert verified.status_code == 200
        cookie_name = f"bifrost_trusted_device_{platform_admin.user_id}"
        proof = private_client.cookies.get(cookie_name, path="/auth")
        assert proof

        def includes_browser_proof(path: str) -> bool:
            request = private_client.build_request("GET", path)
            cookies = request.headers.get("cookie", "").split(";")
            return any(cookie.strip().split("=", 1)[0] == cookie_name for cookie in cookies)

        assert includes_browser_proof("/auth/login")
        assert includes_browser_proof("/api/auth/login")
        assert not includes_browser_proof("/api/applications")
        trusted_login = login()
        assert trusted_login.get("access_token")
        devices = private_client.get("/auth/mfa/trusted-devices", headers={"Authorization": f"Bearer {trusted_login['access_token']}"})
        assert devices.status_code == 200
        current = next(d for d in devices.json()["devices"] if d["is_current"])
        private_client.cookies.delete(cookie_name, path="/auth")
        login_without_proof = login()
        assert login_without_proof["mfa_required"]
        private_client.cookies.set(cookie_name, "A" * 43, path="/auth")
        login_with_invalid_proof = login()
        assert login_with_invalid_proof["mfa_required"]
        private_client.cookies.delete(cookie_name, path="/auth")
        private_client.cookies.set(cookie_name, proof, path="/auth")
        revoked = private_client.delete(
            f"/auth/mfa/trusted-devices/{current['id']}", headers={"Authorization": f"Bearer {trusted_login['access_token']}"}
        )
        assert revoked.status_code == 200
        reverify = login()
        assert reverify["mfa_required"]
        private_client.cookies.delete(cookie_name, path="/auth")
        verified_again = complete_mfa_login(
            private_client, reverify["mfa_token"], platform_admin.totp_secret,
            trust_device=True,
        )
        assert verified_again.status_code == 200
        trusted_again = login()
        assert trusted_again.get("access_token")
        revoked_all = private_client.delete(
            "/auth/mfa/trusted-devices", headers={"Authorization": f"Bearer {trusted_again['access_token']}"}
        )
        assert revoked_all.status_code == 200
        after_revoke_all = login()
        assert after_revoke_all["mfa_required"]

    def test_mfa_status_shows_enabled(self, e2e_client, platform_admin):
        """MFA status should show enabled for enrolled user."""
        response = e2e_client.get(
            "/auth/mfa/status",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200
        assert response.json()["mfa_enabled"] is True

    def test_mfa_login_with_totp(self, private_client, platform_admin):
        """Complete MFA login flow with TOTP code."""
        # Login to get MFA token
        response = private_client.post(
            "/auth/login",
            data={
                "username": platform_admin.email,
                "password": platform_admin.password,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert response.status_code == 200
        data = response.json()
        assert data.get("mfa_required") is True
        mfa_token = data["mfa_token"]

        # Complete MFA
        response = complete_mfa_login(
            private_client, mfa_token, platform_admin.totp_secret
        )
        assert response.status_code == 200
        tokens = response.json()
        assert "access_token" in tokens
        assert "refresh_token" in tokens

    def test_accepted_totp_code_cannot_authenticate_twice(
        self, private_client, platform_admin
    ):
        """An accepted TOTP code is single-use; resubmitting it is refused."""
        accepted = login_with_totp(
            private_client,
            platform_admin.email,
            platform_admin.password,
            platform_admin.totp_secret,
        )
        assert accepted.status_code == 200, accepted.text
        code = last_accepted_totp_code(platform_admin.totp_secret)
        assert code, "Helper should record the accepted code"

        login = private_client.post(
            "/auth/login",
            data={
                "username": platform_admin.email,
                "password": platform_admin.password,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert login.status_code == 200
        mfa_token = login.json()["mfa_token"]

        replay = private_client.post(
            "/auth/mfa/login",
            json={"mfa_token": mfa_token, "code": code},
        )
        assert replay.status_code == 401
        assert replay.json()["detail"] == "Invalid MFA code"


@pytest.mark.e2e
class TestTokenSecurity:
    """Test token security features."""

    def test_access_token_has_required_claims(self, platform_admin):
        """Access tokens must include type, iss, and aud claims."""
        access_token = platform_admin.access_token
        payload = jwt.decode(access_token, options={"verify_signature": False})

        assert payload.get("type") == "access", "Token should have type=access"
        assert payload.get("iss") == "bifrost-api", "Token should have issuer claim"
        assert payload.get("aud") == "bifrost-client", "Token should have audience claim"

    def test_refresh_token_rejected_as_access_token(self, private_client, platform_admin):
        """
        Security: Refresh tokens should be rejected when used as access tokens.
        """
        # Get a fresh refresh token
        response = login_with_totp(
            private_client,
            platform_admin.email,
            platform_admin.password,
            platform_admin.totp_secret,
        )
        assert response.status_code == 200, f"Login failed: {response.text}"
        data = response.json()

        refresh_token = data.get("refresh_token")
        assert refresh_token, "Should receive refresh token"

        # Try to use refresh token as access token
        response = private_client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {refresh_token}"},
        )
        assert response.status_code == 401, "Refresh token should be rejected as access token"

    def test_refresh_token_rotation(self, private_client, platform_admin):
        """
        Security: Refresh token should be rotated on use (old token invalidated).
        """
        # Login to get fresh tokens
        response = login_with_totp(
            private_client,
            platform_admin.email,
            platform_admin.password,
            platform_admin.totp_secret,
        )
        assert response.status_code == 200, f"Login failed: {response.text}"
        data = response.json()

        old_refresh_token = data.get("refresh_token")
        assert old_refresh_token, "Should receive refresh token"

        # Use refresh token to get new tokens
        response = private_client.post(
            "/auth/refresh",
            json={"refresh_token": old_refresh_token},
        )
        assert response.status_code == 200, f"Refresh should succeed: {response.text}"
        new_data = response.json()
        new_refresh_token = new_data.get("refresh_token")
        assert new_refresh_token != old_refresh_token, "Should receive new refresh token"

        # Try to use old refresh token again (should fail - single use)
        response = private_client.post(
            "/auth/refresh",
            json={"refresh_token": old_refresh_token},
        )
        assert response.status_code == 401, "Old refresh token should be rejected after rotation"


@pytest.mark.e2e
class TestCSRFProtection:
    """Test CSRF protection."""

    def test_bearer_auth_no_csrf_required(self, e2e_client, platform_admin):
        """Bearer auth should work without CSRF token."""
        response = e2e_client.post(
            "/api/config",
            json={
                "key": "csrf_test_key",
                "value": "test",
                "is_secret": False,
                "type": "string",
            },
            headers=platform_admin.headers,
        )
        # This should succeed (bearer auth, no CSRF needed)
        assert response.status_code == 201, f"Bearer auth should not require CSRF: {response.text}"

        # Cleanup
        config_id = response.json()["id"]
        cleanup = e2e_client.delete(
            f"/api/config/{config_id}",
            headers=platform_admin.headers,
        )
        assert cleanup.status_code == 204, cleanup.text

    def test_browser_session_can_mutate_with_csrf_header(self, private_client, platform_admin):
        assert platform_admin.access_token
        key = f"browser_csrf_{uuid4().hex}"
        csrf_token = uuid4().hex
        private_client.cookies.set("access_token", platform_admin.access_token)
        private_client.cookies.set("csrf_token", csrf_token)
        headers = {"X-CSRF-Token": csrf_token}

        response = private_client.post(
            "/api/config",
            json={"key": key, "value": "test", "is_secret": False, "type": "string"},
            headers=headers,
        )
        assert response.status_code == 201, response.text
        config_id = response.json()["id"]
        cleanup = private_client.delete(f"/api/config/{config_id}", headers=headers)
        assert cleanup.status_code == 204, cleanup.text


@pytest.mark.e2e
class TestOrgValidation:
    """Test organization scope validation via query params."""

    def test_invalid_scope_returns_empty(self, e2e_client, platform_admin):
        """Valid but non-existent org UUID in scope returns empty results (org filtering)."""
        fake_org_id = str(uuid4())

        # With scope param filtering, a non-existent org just returns no results
        # rather than a 400 error (the org is used for filtering, not validation)
        response = e2e_client.get(
            "/api/config",
            params={"scope": fake_org_id},
            headers=platform_admin.headers,
        )
        # Platform admins can filter by any org - returns empty if org doesn't exist
        assert response.status_code == 200
        assert response.json() == []


@pytest.mark.e2e
class TestLogoutAndRevocation:
    """Test logout and session revocation."""

    def test_logout_revokes_refresh_token(self, private_client, platform_admin):
        """Logout should revoke the refresh token."""
        # Login to get fresh tokens
        response = login_with_totp(
            private_client,
            platform_admin.email,
            platform_admin.password,
            platform_admin.totp_secret,
        )
        assert response.status_code == 200, f"Login failed: {response.text}"
        data = response.json()

        access_token = data.get("access_token")
        refresh_token = data.get("refresh_token")
        assert access_token and refresh_token

        # Logout - pass refresh_token in body for API clients
        response = private_client.post(
            "/auth/logout",
            headers={"Authorization": f"Bearer {access_token}"},
            json={"refresh_token": refresh_token},
        )
        assert response.status_code == 200

        # Try to use refresh token (should fail)
        response = private_client.post(
            "/auth/refresh",
            json={"refresh_token": refresh_token},
        )
        assert response.status_code == 401, "Refresh token should be revoked after logout"

    def test_revoke_all_sessions(self, private_client, platform_admin):
        """Revoke-all should invalidate all refresh tokens."""
        try:
            # Login to get fresh tokens
            response = login_with_totp(
                private_client,
                platform_admin.email,
                platform_admin.password,
                platform_admin.totp_secret,
            )
            assert response.status_code == 200, f"Login failed: {response.text}"
            data = response.json()

            access_token = data.get("access_token")
            refresh_token = data.get("refresh_token")
            assert access_token and refresh_token

            # Revoke all sessions, including the shared fixture's session family.
            response = private_client.post(
                "/auth/revoke-all",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            assert response.status_code == 200
            revoke_data = response.json()
            assert "sessions_revoked" in revoke_data

            response = private_client.post(
                "/auth/refresh",
                json={"refresh_token": refresh_token},
            )
            assert response.status_code == 401, "Refresh token should be revoked after revoke-all"

            response = private_client.get(
                "/auth/me",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            assert response.status_code == 401, "Access token should be refused after revoke-all"
        finally:
            _login_user(platform_admin)


# NOTE: Rate limiting tests have been moved to test_security.py
# They run last to avoid affecting other tests that need login


@pytest.mark.e2e
async def test_numeric_recovery_code_can_complete_mfa(private_client, platform_admin, db_session):
    """Recovery codes may consist entirely of digits; TOTP codes have six digits."""
    from sqlalchemy import delete
    from src.core.security import get_password_hash
    from src.models import MFARecoveryCode

    recovery_id = uuid4()
    recovery = MFARecoveryCode(
        id=recovery_id, user_id=platform_admin.user_id,
        code_hash=get_password_hash("12345678"),
    )
    db_session.add(recovery)
    await db_session.commit()
    try:
        login = private_client.post(
            "/auth/login",
            data={"username": platform_admin.email, "password": platform_admin.password},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert login.status_code == 200
        verified = private_client.post(
            "/auth/mfa/login",
            json={"mfa_token": login.json()["mfa_token"], "code": "1234-5678"},
        )
        assert verified.status_code == 200, verified.text
        await db_session.refresh(recovery)
        assert recovery.is_used is True
    finally:
        await db_session.rollback()
        await db_session.execute(delete(MFARecoveryCode).where(MFARecoveryCode.id == recovery_id))
        await db_session.commit()
