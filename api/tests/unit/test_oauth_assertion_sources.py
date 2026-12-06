"""Tests for deployment-owned OAuth workload assertion sources."""

import base64
import json
from pathlib import Path
from urllib.parse import parse_qs
from uuid import uuid4

import httpx
import pytest

from shared import oauth_assertion_sources as sources


CLIENT_ID = "attendance-client"
SCOPE = "reports.read reports.write"
ORG_ID = "33333333-3333-4333-8333-333333333333"
TOKEN_ENDPOINT = "https://issuer.example.test/oauth/token?region=west"


def _profile(
    *,
    file: str = "current.jwt",
    targets: list[dict[str, str]] | None = None,
    endpoint: str = TOKEN_ENDPOINT,
    scope: str | None = SCOPE,
    resource_url: str | None = "https://mcp.example.test/resource",
) -> dict[str, object]:
    source: dict[str, object] = {
        "id": "attendance",
        "name": "Attendance Identity",
        "file": file,
        "client_id": CLIENT_ID,
        "token_endpoint": endpoint,
        "allowed_targets": targets or [
            {"organization_id": ORG_ID, "kind": "integration"},
            {"organization_id": "GLOBAL", "kind": "mcp"},
        ],
    }
    if scope is not None:
        source["scope"] = scope
    if resource_url is not None:
        source["resource_url"] = resource_url
    return source


@pytest.fixture
def credential_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("BIFROST_OAUTH_ASSERTION_DIRECTORY", str(tmp_path))
    (tmp_path / "current.jwt").write_text("first-assertion", encoding="utf-8")
    return tmp_path


def test_profile_exposes_only_safe_metadata_and_enforces_targets() -> None:
    source = sources.parse_assertion_source(_profile())

    assert source.id == "attendance"
    assert source.name == "Attendance Identity"
    assert source.client_id == CLIENT_ID
    assert source.token_endpoint == TOKEN_ENDPOINT
    assert source.scope == SCOPE
    assert source.resource_url == "https://mcp.example.test/resource"
    assert source.allows(ORG_ID, "integration")
    assert source.allows(uuid4(), "integration") is False
    assert source.allows(None, "mcp")
    assert source.allows("GLOBAL", "mcp")
    assert source.allows(None, "integration") is False
    assert "current.jwt" not in repr(source)


def test_discovery_returns_no_sources_when_the_mount_is_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BIFROST_OAUTH_ASSERTION_DIRECTORY", raising=False)

    monkeypatch.delenv("AZURE_FEDERATED_TOKEN_FILE", raising=False)
    assert sources.discover_mounted_assertions() == []


@pytest.mark.parametrize(
    ("file", "endpoint"),
    [
        ("../outside.jwt", TOKEN_ENDPOINT),
        ("/outside.jwt", TOKEN_ENDPOINT),
        (".", TOKEN_ENDPOINT),
        ("current.jwt", "http://issuer.example.test/oauth/token"),
        ("current.jwt", "https://user:secret@issuer.example.test/oauth/token"),
        ("current.jwt", "https://issuer.example.test/oauth/token#fragment"),
        ("current.jwt", "https://issuer.example.test:mistyped/oauth/token"),
        ("current.jwt", "https:///oauth/token"),
        ("current.jwt", "https://issuer.example.test/oauth/invalid token"),
        ("current.jwt", TOKEN_ENDPOINT + "&q=" + "a" * 500),
    ],
)
def test_parse_source_rejects_untrusted_file_or_endpoint(file: str, endpoint: str) -> None:
    with pytest.raises(sources.AssertionConfigurationError):
        sources.parse_assertion_source(_profile(file=file, endpoint=endpoint))


@pytest.mark.parametrize(
    "resource_url",
    [
        None,
        "http://mcp.example.test/resource",
        "https://user:password@mcp.example.test/resource",
        "https://mcp.example.test/resource#fragment",
    ],
)
def test_parse_source_requires_a_safe_pinned_resource_url_for_mcp(resource_url: str | None) -> None:
    with pytest.raises(sources.AssertionConfigurationError):
        sources.parse_assertion_source(_profile(resource_url=resource_url))


def test_parse_source_allows_integration_only_source_without_resource_url() -> None:
    source = sources.parse_assertion_source(_profile(
        targets=[{"organization_id": ORG_ID, "kind": "integration"}], resource_url=None,
    ))
    assert source.resource_url is None


def test_discovers_only_the_injected_aks_token_and_safe_hints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BIFROST_OAUTH_ASSERTION_DIRECTORY", raising=False)
    monkeypatch.setenv("AZURE_FEDERATED_TOKEN_FILE", str(tmp_path / "azure-token"))
    monkeypatch.setenv("AZURE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setenv("AZURE_TENANT_ID", ORG_ID)
    monkeypatch.setenv("AZURE_AUTHORITY_HOST", "https://login.microsoftonline.com/")
    rotated = tmp_path / "..projection"
    rotated.mkdir()
    claims = {
        "iss": "https://issuer.example.test",
        "sub": "system:serviceaccount:bifrost:api",
        "aud": ["api://bifrost", "api://token-exchange"],
    }
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    token = f"header.{payload}.signature"
    (rotated / "token").write_text(token)
    (tmp_path / "azure-token").symlink_to("..projection/token")
    (tmp_path / "other-token").write_text(token)

    assert sources.discover_mounted_assertions() == [
        sources.MountedAssertion(
            file="azure-token", issuer=claims["iss"], subject=claims["sub"],
            client_id_hint=CLIENT_ID,
            token_endpoint_hint=f"https://login.microsoftonline.com/{ORG_ID}/oauth2/v2.0/token",
            audience=claims["aud"],
        ),
    ]
    assert sources.is_mounted_assertion("other-token") is False


@pytest.mark.asyncio
async def test_exchange_rereads_rotated_projected_file_and_posts_exact_form(
    credential_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = credential_root / "..2026_01"
    second = credential_root / "..2026_02"
    first.mkdir()
    second.mkdir()
    (first / "current.jwt").write_text("first-assertion", encoding="utf-8")
    (second / "current.jwt").write_text("second-assertion", encoding="utf-8")
    (credential_root / "current.jwt").unlink()
    (credential_root / "..data").symlink_to(first.name)
    (credential_root / "current.jwt").symlink_to("..data/current.jwt")

    requests: list[httpx.Request] = []
    client_options: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"access_token": "provider-access-token", "expires_in": 3600},
            request=request,
        )

    real_client = httpx.AsyncClient

    def client(**kwargs: object) -> httpx.AsyncClient:
        client_options.append(kwargs)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(sources.httpx, "AsyncClient", client)
    source = sources.parse_assertion_source(_profile())

    first_token = await sources.exchange_assertion(source)
    (credential_root / "..data").unlink()
    (credential_root / "..data").symlink_to(second.name)
    second_token = await sources.exchange_assertion(source)

    assert first_token["access_token"] == "provider-access-token"
    assert second_token["expires_at"] > first_token["expires_at"]
    assert client_options == [{"follow_redirects": False, "timeout": 10.0}] * 2
    assert [request.url for request in requests] == [httpx.URL(TOKEN_ENDPOINT)] * 2
    forms = [parse_qs(request.content.decode()) for request in requests]
    assert [form["client_assertion"] for form in forms] == [
        ["first-assertion"], ["second-assertion"],
    ]
    for form in forms:
        assert form == {
            "grant_type": ["client_credentials"],
            "client_id": [CLIENT_ID],
            "scope": [SCOPE],
            "client_assertion_type": [
                "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
            ],
            "client_assertion": form["client_assertion"],
        }
        assert "client_secret" not in form


@pytest.mark.asyncio
async def test_exchange_omits_optional_scope(
    credential_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        assert "scope" not in parse_qs(request.content.decode())
        return httpx.Response(200, json={"access_token": "provider-token", "expires_in": 3600})

    def client(**kwargs: object) -> httpx.AsyncClient:
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(sources.httpx, "AsyncClient", client)
    await sources.exchange_assertion(sources.parse_assertion_source(_profile(scope=None)))


@pytest.mark.asyncio
async def test_exchange_rejects_missing_file(
    credential_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = sources.parse_assertion_source(_profile())
    (credential_root / "current.jwt").unlink()

    class UnexpectedClient:
        def __init__(self, **kwargs: object) -> None:
            raise AssertionError("the assertion file must be validated before HTTP")

    monkeypatch.setattr(sources.httpx, "AsyncClient", UnexpectedClient)

    with pytest.raises(sources.AssertionSourceError) as error:
        await sources.exchange_assertion(source)

    assert str(error.value) == "Assertion credential is unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize("unsafe_kind", ["directory", "oversized", "escaping_symlink"])
async def test_exchange_rejects_nonregular_oversized_and_escaping_files(
    credential_root: Path, unsafe_kind: str,
) -> None:
    (credential_root / "current.jwt").unlink()
    if unsafe_kind == "directory":
        (credential_root / "current.jwt").mkdir()
    elif unsafe_kind == "oversized":
        (credential_root / "current.jwt").write_bytes(b"x" * (64 * 1024 + 1))
    else:
        outside = credential_root.parent / "outside.jwt"
        outside.write_text("outside-assertion", encoding="utf-8")
        (credential_root / "current.jwt").symlink_to(outside)
    source = sources.parse_assertion_source(_profile())

    with pytest.raises(sources.AssertionSourceError) as error:
        await sources.exchange_assertion(source)

    assert str(error.value) == "Assertion credential is unavailable"


@pytest.mark.asyncio
async def test_exchange_sanitizes_provider_failure_and_invalid_ttl(
    credential_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = sources.parse_assertion_source(_profile())
    dangerous_response = "provider detail containing first-assertion"

    def rejected(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text=dangerous_response, request=request)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        sources.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(rejected), **kwargs),
    )

    with pytest.raises(sources.AssertionSourceError) as rejected_error:
        await sources.exchange_assertion(source)

    assert str(rejected_error.value) == "Identity provider rejected the assertion"
    assert dangerous_response not in str(rejected_error.value)

    def no_ttl(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"access_token": "provider-access-token", "expires_in": 0}, request=request,
        )

    monkeypatch.setattr(
        sources.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(no_ttl), **kwargs),
    )

    with pytest.raises(sources.AssertionSourceError) as ttl_error:
        await sources.exchange_assertion(source)

    assert str(ttl_error.value) == "Identity provider token response is invalid"


@pytest.mark.asyncio
async def test_exchange_refuses_redirects(credential_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = sources.parse_assertion_source(_profile())
    destination = "https://evil.example/token"

    def redirected(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": destination}, request=request)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        sources.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=httpx.MockTransport(redirected), **kwargs),
    )

    with pytest.raises(sources.AssertionSourceError) as error:
        await sources.exchange_assertion(source)

    assert str(error.value) == "Identity provider token request was redirected"
    assert destination not in str(error.value)
