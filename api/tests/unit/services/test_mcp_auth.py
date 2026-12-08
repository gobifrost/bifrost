"""
Unit tests for MCP Authentication.

Tests the BifrostAuthProvider class which implements OAuth 2.1 for MCP:
- OAuth discovery metadata endpoints
- Authorization code flow with PKCE
- Token verification for MCP requests

Uses mocked dependencies for fast, isolated testing.
"""

import base64
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.core.security import create_access_token
from src.models.orm.federated_credentials import FederatedCredential
from src.services.mcp_server.auth import (
    BifrostAuthProvider,
    create_bifrost_auth_provider,
)


from shared.mcp_oauth import _mcp_auth_code_key, _mcp_state_key
from tests.unit.authorization.committed_runs import committed_world

# ==================== Fixtures ====================


@pytest.fixture
def auth_provider() -> BifrostAuthProvider:
    """Create a BifrostAuthProvider with test base URL."""
    return BifrostAuthProvider(base_url="https://test.example.com")


@pytest.fixture
def regular_user_payload() -> dict:
    """Create a payload for a regular org user."""
    return {
        "sub": str(uuid4()),
        "email": "user@org.local",
        "name": "Regular User",
        "is_superuser": False,
        "org_id": str(uuid4()),
    }


@pytest.fixture
def regular_user_access_token(regular_user_payload) -> str:
    """Create a valid access token for a regular user."""
    return create_access_token(regular_user_payload)


# ==================== BifrostAuthProvider Tests ====================


class TestBifrostAuthProviderInit:
    """Tests for BifrostAuthProvider initialization."""

    def test_uses_provided_base_url(self):
        """Should use the provided base URL."""
        provider = BifrostAuthProvider(base_url="https://custom.example.com")
        assert provider.base_url == "https://custom.example.com"
        assert provider.issuer == "https://custom.example.com"

    def test_strips_trailing_slash(self):
        """Should strip trailing slash from base URL."""
        provider = BifrostAuthProvider(base_url="https://example.com/")
        assert provider.base_url == "https://example.com"

    @patch("src.config.get_settings")
    def test_falls_back_to_settings(self, mock_get_settings):
        """Should fall back to settings.mcp_base_url if no base_url provided."""
        mock_settings = MagicMock()
        mock_settings.public_url = "https://settings.example.com"
        mock_get_settings.return_value = mock_settings

        provider = BifrostAuthProvider()
        assert provider.base_url == "https://settings.example.com"


class TestGetRoutes:
    """Tests for get_routes() method."""

    def test_returns_oauth_routes(self, auth_provider):
        """Should return all required OAuth routes."""
        routes = auth_provider.get_routes()

        # Get route paths
        paths = [route.path for route in routes]

        # Check all required OAuth endpoints
        assert "/.well-known/oauth-authorization-server" in paths
        assert "/.well-known/oauth-protected-resource" in paths
        assert "/authorize" in paths
        assert "/token" in paths
        assert "/register" in paths
        assert "/mcp/callback" in paths


class TestAuthorizationServerMetadata:
    """Tests for OAuth authorization server metadata endpoint."""

    @pytest.mark.asyncio
    async def test_returns_correct_metadata(self, auth_provider):
        """Should return RFC 8414 compliant metadata."""
        mock_request = MagicMock()

        response = await auth_provider._authorization_server_metadata(mock_request)
        data = response.body.decode()

        metadata = json.loads(data)

        assert metadata["issuer"] == "https://test.example.com"
        assert metadata["authorization_endpoint"] == "https://test.example.com/authorize"
        assert metadata["token_endpoint"] == "https://test.example.com/token"
        assert metadata["registration_endpoint"] == "https://test.example.com/register"
        assert "code" in metadata["response_types_supported"]
        assert "authorization_code" in metadata["grant_types_supported"]
        assert "S256" in metadata["code_challenge_methods_supported"]


class TestProtectedResourceMetadata:
    """Tests for OAuth protected resource metadata endpoint."""

    @pytest.mark.asyncio
    async def test_returns_correct_metadata(self, auth_provider):
        """Should return RFC 9728 compliant metadata."""
        mock_request = MagicMock()

        response = await auth_provider._protected_resource_metadata(mock_request)
        data = response.body.decode()

        metadata = json.loads(data)

        assert metadata["resource"] == "https://test.example.com/mcp"
        assert "https://test.example.com" in metadata["authorization_servers"]
        assert "mcp:access" in metadata["scopes_supported"]
        assert "header" in metadata["bearer_methods_supported"]


class TestCheckMcpAccess:
    """Tests for MCP access permission checking.

    Access is gated only on the ``enabled`` master switch. Per-user/tool access
    is handled downstream by ``MCPToolAccessService`` via agent role membership,
    so a non-superuser with no matching roles will connect successfully and
    simply see an empty tool set.
    """

    @pytest.mark.asyncio
    async def test_allows_non_admin_when_enabled(self, auth_provider):
        """Non-admins are allowed through — role-scoped tools are filtered later."""
        mock_config = MagicMock()
        mock_config.enabled = True

        with patch("src.core.database.get_db_context") as mock_db, \
             patch("src.services.mcp_server.config_service.get_mcp_config_cached") as mock_get_config:
            mock_db.return_value.__aenter__ = AsyncMock()
            mock_db.return_value.__aexit__ = AsyncMock()
            mock_get_config.return_value = mock_config

            result = await auth_provider._check_mcp_access({"is_superuser": False})
            assert result is True

    @pytest.mark.asyncio
    async def test_allows_admin_when_enabled(self, auth_provider):
        """Platform admins are allowed through."""
        mock_config = MagicMock()
        mock_config.enabled = True

        with patch("src.core.database.get_db_context") as mock_db, \
             patch("src.services.mcp_server.config_service.get_mcp_config_cached") as mock_get_config:
            mock_db.return_value.__aenter__ = AsyncMock()
            mock_db.return_value.__aexit__ = AsyncMock()
            mock_get_config.return_value = mock_config

            result = await auth_provider._check_mcp_access({"is_superuser": True})
            assert result is True

    @pytest.mark.asyncio
    async def test_denies_when_disabled(self, auth_provider):
        """Should deny all access when MCP is disabled, including admins."""
        mock_config = MagicMock()
        mock_config.enabled = False

        with patch("src.core.database.get_db_context") as mock_db, \
             patch("src.services.mcp_server.config_service.get_mcp_config_cached") as mock_get_config:
            mock_db.return_value.__aenter__ = AsyncMock()
            mock_db.return_value.__aexit__ = AsyncMock()
            mock_get_config.return_value = mock_config

            result = await auth_provider._check_mcp_access({"is_superuser": True})
            assert result is False


    @pytest.mark.asyncio
    async def test_denies_when_settings_cannot_be_loaded(self, auth_provider, monkeypatch):
        from src.services.mcp_server import config_service

        monkeypatch.setattr(config_service, "_cached_config", config_service.MCPConfig())
        monkeypatch.setattr(
            config_service, "_cache_time", datetime.now(timezone.utc) - timedelta(minutes=2),
        )
        db = AsyncMock()
        db.execute.side_effect = RuntimeError("configuration unavailable")

        with patch("src.core.database.get_db_context") as mock_db:
            mock_db.return_value.__aenter__ = AsyncMock(return_value=db)
            mock_db.return_value.__aexit__ = AsyncMock(return_value=False)

            assert await auth_provider._check_mcp_access({}) is False
            db.execute.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("row", "expected"),
        [
            (None, True),
            (SimpleNamespace(value_json={"enabled": True}), True),
            (SimpleNamespace(value_json={"enabled": False}), False),
            (SimpleNamespace(value_json={"enabled": "false"}), False),
            (SimpleNamespace(value_json={"enabled": True, "allowed_tool_ids": "tool"}), False),
            (SimpleNamespace(value_json={"enabled": True, "blocked_tool_ids": 42}), False),
            (SimpleNamespace(value_json={"enabled": True, "blocked_tool_ids": [1]}), False),
            (SimpleNamespace(value_json={"enabled": True, "blocked_tool_id": ["tool"]}), False),
            (SimpleNamespace(value_json={"enabled": True, "require_platform_admin": True}), True),
            (SimpleNamespace(value_json={"enabled": True, "require_platform_admin": "true"}), False),
            (SimpleNamespace(value_json={"enabled": True, "blocked_tool_ids": ["tool"]}), True),
            (SimpleNamespace(value_json={}), False),
            (SimpleNamespace(value_json=None), False),
        ],
    )
    async def test_saved_settings_must_be_valid(self, auth_provider, row, expected):
        from src.services.mcp_server.config_service import MCPConfigService

        if row is not None:
            row = SimpleNamespace(value_json=row.value_json, updated_at=None, updated_by=None)

        db = AsyncMock()
        db.execute.return_value.scalars = MagicMock(
            return_value=MagicMock(first=MagicMock(return_value=row))
        )

        async def get_config(session):
            return await MCPConfigService(session).get_config()

        with patch("src.core.database.get_db_context") as mock_db, patch(
            "src.services.mcp_server.config_service.get_mcp_config_cached",
            side_effect=get_config,
        ):
            mock_db.return_value.__aenter__ = AsyncMock(return_value=db)
            mock_db.return_value.__aexit__ = AsyncMock(return_value=False)

            assert await auth_provider._check_mcp_access({}) is expected


# ==================== Redis Key Functions Tests ====================


class TestRedisKeys:
    """Tests for Redis key generation functions."""

    def test_mcp_auth_code_key(self):
        """Should derive the auth code key from the code with the server secret."""
        key = _mcp_auth_code_key("test-code-123")
        again = _mcp_auth_code_key("test-code-123")
        prefixed = key.startswith("bifrost:mcp:auth_code:")
        assert prefixed
        assert "test-code-123" not in key
        assert key == again

    def test_mcp_state_key(self):
        """Should generate correct state key."""
        key = _mcp_state_key("state-789")
        assert key == "bifrost:mcp:state:state-789"


# ==================== Factory Function Tests ====================


class TestCreateBifrostAuthProvider:
    """Tests for the create_bifrost_auth_provider factory function."""

    def test_creates_provider_with_base_url(self):
        """Should create provider with specified base URL."""
        provider = create_bifrost_auth_provider("https://factory.example.com")
        assert isinstance(provider, BifrostAuthProvider)
        assert provider.base_url == "https://factory.example.com"

    @patch("src.config.get_settings")
    def test_creates_provider_with_defaults(self, mock_get_settings):
        """Should create provider with default settings when no base_url provided."""
        mock_settings = MagicMock()
        mock_settings.public_url = "https://default.example.com"
        mock_get_settings.return_value = mock_settings

        provider = create_bifrost_auth_provider()
        assert isinstance(provider, BifrostAuthProvider)
        assert provider.base_url == "https://default.example.com"


async def test_browser_impersonation_cannot_grant_independent_mcp_session(auth_provider):
    from starlette.requests import Request
    from shared.browser_impersonation import IMPERSONATION_COOKIE_NAME

    request = Request({
        "type": "http", "method": "GET", "path": "/mcp/callback",
        "query_string": b"internal_state=example",
        "headers": [(b"cookie", f"{IMPERSONATION_COOKIE_NAME}=support-session".encode())],
    })
    with patch("src.core.cache.get_shared_redis", new_callable=AsyncMock) as redis:
        response = await auth_provider._callback(request)
    assert response.status_code == 403
    redis.assert_not_awaited()


async def test_browser_support_token_cannot_authenticate_mcp(auth_provider, regular_user_payload):
    token = create_access_token({
        **regular_user_payload,
        "impersonated_by_user_id": str(uuid4()),
        "impersonation_session_id": str(uuid4()),
    })
    with patch.object(auth_provider, "_check_mcp_access", new_callable=AsyncMock) as access:
        assert await auth_provider.verify_token(token) is None
    access.assert_not_awaited()


async def test_legacy_human_token_cannot_authenticate_mcp(auth_provider, regular_user_access_token):
    """Only the v1 human claim schema can establish a new MCP session."""
    with patch.object(auth_provider, "_check_mcp_access", new_callable=AsyncMock) as access:
        assert await auth_provider.verify_token(regular_user_access_token) is None
    access.assert_not_awaited()


def _unsigned_assertion(issuer: str, audience: str, subject: str) -> str:
    payload = base64.urlsafe_b64encode(
        json.dumps({"iss": issuer, "aud": audience, "sub": subject}).encode()
    ).rstrip(b"=").decode()
    return f"header.{payload}.signature"


async def test_token_exchange_mints_a_revision_bound_access_only_workload_token(
    async_engine, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The actual ``/token`` handler calls the shared minter and never issues refresh state."""
    from src.core.security import decode_token
    from src.core.rate_limit import auth_limiter
    from src.services.authorization.tokens import authenticate_workload_token, parse_workload_claims
    from src.services import workload_federation

    issuer = "https://issuer.example"
    audience = "https://bifrost.example"
    subject = "immutable-external-subject"
    assertion = _unsigned_assertion(issuer, audience, subject)

    async def verified(_profile, _assertion: str) -> dict[str, object]:
        return {"iss": issuer, "aud": audience, "sub": subject, "exp": 2_000_000_000, "iat": 1}

    monkeypatch.setattr(workload_federation, "verify_profile_assertion", verified)
    monkeypatch.setattr(auth_limiter, "check", AsyncMock())

    async with committed_world(async_engine) as world:
        identity = await world.person(await world.organization())
        identity.identity_kind = "custom"
        credential = FederatedCredential(
            identity_id=identity.id,
            name="External",
            issuer=issuer,
            audience=audience,
            subject=subject,
            subject_token_type="urn:ietf:params:oauth:token-type:id_token",
        )
        world.session.add(credential)
        await world.session.flush()
        await world.session.commit()

        request = MagicMock()
        request.headers = {}
        request.client = None
        request.form = AsyncMock(return_value={
            "grant_type": "urn:ietf:params:oauth:grant-type:token-exchange",
            "subject_token": assertion,
            "subject_token_type": "urn:ietf:params:oauth:token-type:id_token",
        })
        first = await BifrostAuthProvider(base_url="http://test")._token(request)
        body = json.loads(first.body)
        payload = decode_token(body["access_token"], expected_type="access")
        assert payload is not None
        claims = parse_workload_claims(payload)
        assert claims is not None
        assert body.get("refresh_token") is None
        assert claims.fed.id == credential.id
        assert claims.fed.rev == credential.revision

        # A configuration edit after assertion validation changes the revision;
        # the old mint/credential cannot survive either the epoch or liveness check.
        credential.token_ttl_seconds = 301
        credential.revision += 1
        await world.session.commit()
        stale = await authenticate_workload_token(world.session, claims)

        replacement = await BifrostAuthProvider(base_url="http://test")._token(request)
        replacement_payload = decode_token(json.loads(replacement.body)["access_token"], expected_type="access")
        assert replacement_payload is not None
        replacement_claims = parse_workload_claims(replacement_payload)
        assert replacement_claims is not None

        credential.enabled = False
        await world.session.commit()
        disabled = await BifrostAuthProvider(base_url="http://test")._token(request)
        revoked = await authenticate_workload_token(world.session, replacement_claims)

    assert first.status_code == 200
    assert stale.principal is None
    assert replacement.status_code == 200
    assert disabled.status_code == 400
    assert json.loads(disabled.body)["error"] == "invalid_grant"
    assert revoked.principal is None
