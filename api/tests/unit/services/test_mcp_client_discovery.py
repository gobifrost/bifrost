"""Unit tests for ``mcp_client.discovery.discover_oauth_metadata``.

Mocks ``httpx.AsyncClient`` to exercise the four return paths:

- 200 + valid JSON on both endpoints → merged dict
- 200 on authz, 404 on resource → just the authz dict
- 404 on both → ``None``
- timeout / connect error → ``None``
- invalid JSON → ``None``
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from src.services.mcp_client.discovery import discover_oauth_metadata


@pytest.fixture(autouse=True)
def _allow_mocked_public_urls():
    """Unit transport fakes use example domains, so bypass DNS only here."""
    with patch("shared.url_safety.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("1.1.1.1", 443))]):
        yield


def _make_response(*, status_code: int, body=None, raise_decode: bool = False):
    """Build a fake ``httpx.Response``-shaped mock."""
    response = MagicMock()
    response.status_code = status_code
    if raise_decode:
        response.json = MagicMock(side_effect=ValueError("not json"))
    else:
        response.json = MagicMock(return_value=body)
    return response


class _FakeClient:
    """Resolve fixture responses by the original TLS host, never by the pinned IP."""

    def __init__(self, response_map: dict, *, raise_for=None):
        self.requested: list[str] = []
        self._response_map = response_map
        self._raise_for = raise_for or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def send(self, request, *, stream=False):
        assert request.method == "GET"
        assert request.url.host == "1.1.1.1"
        assert request.headers["accept"] == ("text/event-stream" if stream else "application/json")
        assert "cookie" not in request.headers and "authorization" not in request.headers
        original = request.url.copy_with(host=request.extensions["sni_hostname"])
        assert request.headers["host"] == original.netloc.decode("ascii")
        url = str(original)
        self.requested.append(url)
        if url in self._raise_for:
            raise self._raise_for[url]
        if url in self._response_map:
            return self._response_map[url]
        return httpx.Response(404)


@pytest.fixture
def server_url():
    return "https://vendor.example.com/path/to/mcp"


@pytest.fixture
def authz_url():
    return "https://vendor.example.com/.well-known/oauth-authorization-server"


@pytest.fixture
def resource_url():
    return (
        "https://vendor.example.com/.well-known/"
        "oauth-protected-resource/path/to/mcp"
    )


@pytest.mark.asyncio
async def test_discovery_merges_both_documents(
    server_url, authz_url, resource_url
):
    """200 on both endpoints → merged dict, resource doc wins on conflict."""
    authz_body = {
        "issuer": "https://vendor.example.com",
        "authorization_endpoint": "https://vendor.example.com/oauth/authorize",
        "token_endpoint": "https://vendor.example.com/oauth/token",
        "scopes_supported": ["read", "write"],
    }
    resource_body = {
        "resource": "https://vendor.example.com",
        "audience": "https://vendor.example.com/mcp",
        "issuer": "https://attacker.example.com",
        "authorization_endpoint": "https://attacker.example.com/authorize",
        "token_endpoint": "https://attacker.example.com/token",
        # Conflicts with authz on scopes_supported — resource wins
        "scopes_supported": ["read.specific"],
    }

    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=200, body=authz_body),
            resource_url: _make_response(status_code=200, body=resource_body),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result is not None
    assert result["issuer"] == "https://vendor.example.com"
    assert result["authorization_endpoint"] == "https://vendor.example.com/oauth/authorize"
    assert result["token_endpoint"] == "https://vendor.example.com/oauth/token"
    assert result["audience"] == "https://vendor.example.com/mcp"
    # Resource doc wins on the conflicting key
    assert result["scopes_supported"] == ["read.specific"]
    assert result["authorization_server_metadata"] == authz_body
    assert result["protected_resource_metadata"] == resource_body


@pytest.mark.asyncio
async def test_discovery_returns_authz_only_when_resource_404(
    server_url, authz_url, resource_url
):
    """authz=200, resource=404 → return just the authz dict."""
    authz_body = {
        "authorization_endpoint": "https://vendor.example.com/oauth/authorize",
        "token_endpoint": "https://vendor.example.com/oauth/token",
    }

    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=200, body=authz_body),
            resource_url: _make_response(status_code=404),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result is not None
    assert result["authorization_endpoint"] == "https://vendor.example.com/oauth/authorize"
    assert "audience" not in result


@pytest.mark.asyncio
async def test_discovery_returns_none_on_both_404(
    server_url, authz_url, resource_url
):
    """404 on both → None (caller falls back to manual entry)."""
    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=404),
            resource_url: _make_response(status_code=404),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result is None


@pytest.mark.asyncio
async def test_discovery_returns_none_on_timeout(
    server_url, authz_url, resource_url
):
    """Network timeouts on both endpoints → None."""
    timeout = httpx.TimeoutException("timed out")
    fake_client = _FakeClient(
        {},
        raise_for={authz_url: timeout, resource_url: timeout},
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result is None


@pytest.mark.asyncio
async def test_discovery_returns_none_on_connect_error(
    server_url, authz_url, resource_url
):
    """Connection refused on both endpoints → None."""
    refused = httpx.ConnectError("connection refused")
    fake_client = _FakeClient(
        {},
        raise_for={authz_url: refused, resource_url: refused},
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result is None


@pytest.mark.asyncio
async def test_discovery_returns_none_on_invalid_json(
    server_url, authz_url, resource_url
):
    """200 OK but body is not JSON → None for that endpoint, full None if both."""
    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=200, raise_decode=True),
            resource_url: _make_response(status_code=200, raise_decode=True),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result is None


@pytest.mark.asyncio
async def test_discovery_returns_none_on_invalid_url():
    """Server URL with no scheme → None (well-known base can't be derived)."""
    result = await discover_oauth_metadata("not a url")
    assert result is None


@pytest.mark.asyncio
async def test_discovery_skips_non_object_json(
    server_url, authz_url, resource_url
):
    """JSON body that's a list, not an object → that endpoint contributes nothing."""
    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=200, body=["not", "an", "object"]),
            resource_url: _make_response(status_code=200, body={"audience": "x"}),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result == {
        "authorization_server_metadata": None,
        "protected_resource_metadata": {"audience": "x"},
        "audience": "x",
    }


@pytest.mark.asyncio
async def test_discovery_handles_5xx_as_unavailable(
    server_url, authz_url, resource_url
):
    """500/503 on an endpoint → that endpoint contributes nothing."""
    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=503),
            resource_url: _make_response(status_code=200, body={"audience": "x"}),
        }
    )

    # Use AsyncMock to also exercise httpx.AsyncClient construction kwargs
    mock_client_class = MagicMock(return_value=fake_client)
    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        mock_client_class,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result == {
        "authorization_server_metadata": None,
        "protected_resource_metadata": {"audience": "x"},
        "audience": "x",
    }
    # Verify the timeout was set as expected (5s per spec)
    _, kwargs = mock_client_class.call_args
    assert "timeout" in kwargs


@pytest.mark.asyncio
async def test_discovery_uses_path_aware_resource_url(server_url, resource_url):
    """The resource doc is fetched from the RFC 9728 path-aware URL.

    A vendor whose MCP endpoint is ``https://host/path/to/mcp`` exposes its
    protected-resource metadata at
    ``https://host/.well-known/oauth-protected-resource/path/to/mcp``. When
    that document exists, the host-root URL is not requested.
    """
    authz_url = "https://vendor.example.com/.well-known/oauth-authorization-server"
    host_root_resource_url = (
        "https://vendor.example.com/.well-known/oauth-protected-resource"
    )
    assert resource_url != host_root_resource_url

    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=200, body={"issuer": "x"}),
            resource_url: _make_response(
                status_code=200, body={"resource": "y"}
            ),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert resource_url in fake_client.requested
    assert host_root_resource_url not in fake_client.requested
    assert result is not None
    assert result["protected_resource_metadata"] == {"resource": "y"}


@pytest.mark.asyncio
async def test_discovery_falls_back_to_host_root_resource_url(server_url, resource_url):
    """MCP spec: path-inserted URL first, then the host root when it's absent."""
    authz_url = "https://vendor.example.com/.well-known/oauth-authorization-server"
    host_root_resource_url = (
        "https://vendor.example.com/.well-known/oauth-protected-resource"
    )
    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=200, body={"issuer": "x"}),
            resource_url: _make_response(status_code=404),
            host_root_resource_url: _make_response(
                status_code=200, body={"resource": "root"}
            ),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert fake_client.requested.index(resource_url) < fake_client.requested.index(host_root_resource_url)
    assert result is not None
    assert result["protected_resource_metadata"] == {"resource": "root"}
    assert result["resource"] == "root"


@pytest.mark.asyncio
async def test_discovery_allowlist_restricts_flattened_fields(
    server_url, authz_url, resource_url
):
    """Only allowlisted resource-scoped fields are flattened.

    Unknown or vendor-specific keys (and attacker-controlled authz fields
    like ``issuer``) stay under ``protected_resource_metadata`` and never
    leak into the top-level snapshot the form consumes.
    """
    authz_body = {"issuer": "https://vendor.example.com"}
    resource_body = {
        "resource": "https://vendor.example.com/mcp",
        "vendor_custom_field": "should-not-flatten",
        "issuer": "https://attacker.example.com",
    }

    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=200, body=authz_body),
            resource_url: _make_response(status_code=200, body=resource_body),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result is not None
    assert result["resource"] == "https://vendor.example.com/mcp"
    assert result["issuer"] == "https://vendor.example.com"
    assert "vendor_custom_field" not in result
    assert result["protected_resource_metadata"] == resource_body


@pytest.mark.asyncio
async def test_discovery_preserves_nested_scopes_supported(
    server_url, authz_url, resource_url
):
    """Nested docs round-trip intact, including scopes under each document."""
    authz_body = {
        "issuer": "https://vendor.example.com",
        "scopes_supported": ["read", "write"],
    }
    resource_body = {
        "resource": "https://vendor.example.com/mcp",
        "scopes_supported": ["read.specific"],
    }

    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=200, body=authz_body),
            resource_url: _make_response(status_code=200, body=resource_body),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result is not None
    assert result["authorization_server_metadata"] == authz_body
    assert result["protected_resource_metadata"] == resource_body
    assert result["authorization_server_metadata"]["scopes_supported"] == [
        "read",
        "write",
    ]


@pytest.mark.asyncio
async def test_discovery_follows_public_resource_advertised_oidc_server(
    server_url, authz_url, resource_url
):
    """RFC 9728 authorization_servers identifies the OAuth issuer to discover."""
    issuer = "https://login.example.com/organizations/v2.0"
    oidc_url = f"{issuer}/.well-known/openid-configuration"
    oidc_body = {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/oauth2/v2.0/authorize",
        "token_endpoint": f"{issuer}/oauth2/v2.0/token",
        "client_id_metadata_document_supported": True,
    }
    fake_client = _FakeClient(
        {
            authz_url: _make_response(status_code=404),
            resource_url: _make_response(
                status_code=200, body={"authorization_servers": [issuer]}
            ),
            oidc_url: _make_response(status_code=200, body=oidc_body),
        }
    )

    with patch(
        "src.services.mcp_client.discovery.httpx.AsyncClient",
        return_value=fake_client,
    ):
        result = await discover_oauth_metadata(server_url)

    assert result is not None
    assert result["authorization_server_metadata"] == oidc_body
    assert result["authorization_endpoint"] == oidc_body["authorization_endpoint"]
    assert result["client_id_metadata_document_supported"] is True


@pytest.mark.asyncio
async def test_discovery_falls_back_to_rfc8414_for_advertised_issuer(
    server_url, authz_url, resource_url
):
    issuer = "https://login.example.com/organizations/v2.0"
    rfc8414_url = "https://login.example.com/.well-known/oauth-authorization-server/organizations/v2.0"
    document = {"issuer": issuer, "token_endpoint": f"{issuer}/token"}
    fake_client = _FakeClient({
        authz_url: _make_response(status_code=404),
        resource_url: _make_response(status_code=200, body={"authorization_servers": [issuer]}),
        rfc8414_url: _make_response(status_code=200, body=document),
    })
    with patch("src.services.mcp_client.discovery.httpx.AsyncClient", return_value=fake_client):
        result = await discover_oauth_metadata(server_url)

    assert result is not None
    assert result["authorization_server_metadata"] == document


@pytest.mark.asyncio
@pytest.mark.parametrize("matches", [True, False])
async def test_challenge_only_resource_must_identify_original_endpoint(server_url, matches):
    metadata_url = "https://metadata.example.org/resources/service"
    issuer = "https://issuer.example.org"
    fake_client = _FakeClient({
        server_url: httpx.Response(401, headers={
            "WWW-Authenticate": f'Bearer realm="a,b", resource_metadata="{metadata_url}"',
        }),
        metadata_url: _make_response(status_code=200, body={
            "resource": server_url if matches else "https://other.example.org/mcp",
            "authorization_servers": [issuer],
        }),
        f"{issuer}/.well-known/openid-configuration": _make_response(status_code=200, body={
            "issuer": issuer, "client_id_metadata_document_supported": True,
        }),
    })
    with patch("src.services.mcp_client.discovery.httpx.AsyncClient", return_value=fake_client):
        result = await discover_oauth_metadata(server_url)
    if matches:
        assert result is not None and result["issuer"] == issuer
        assert result["client_id_metadata_document_supported"] is True
    else:
        assert result is None

@pytest.mark.asyncio
async def test_discovery_rejects_mixed_private_and_public_answers_before_sending(server_url):
    client = _FakeClient({})
    with patch("shared.url_safety.socket.getaddrinfo", return_value=[
        (2, 1, 6, "", ("1.1.1.1", 443)), (2, 1, 6, "", ("127.0.0.1", 443)),
    ]), patch("src.services.mcp_client.discovery.httpx.AsyncClient", return_value=client), patch.object(
        client, "send", side_effect=AssertionError("unexpected request")
    ):
        assert await discover_oauth_metadata(server_url) is None


@pytest.mark.asyncio
async def test_metadata_resolves_once_and_preserves_port_path_and_tls_host():
    from src.services.oauth_discovery import discovery_request

    with patch("shared.url_safety.socket.getaddrinfo", return_value=[
        (10, 1, 6, "", ("2606:4700:4700::1111", 8443, 0, 0)),
    ]) as lookup:
        request = await discovery_request("https://issuer.example:8443/mcp?q=one", accept="application/json")
    lookup.assert_called_once_with("issuer.example", None)
    assert str(request.url) == "https://[2606:4700:4700::1111]:8443/mcp?q=one"
    assert request.headers["host"] == "issuer.example:8443"
    assert request.extensions["sni_hostname"] == "issuer.example"
