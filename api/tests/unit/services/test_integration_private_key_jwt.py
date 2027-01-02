"""Private-key JWT integration OAuth contracts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from shared.sdk_integrations import build_oauth_data
from src.core.security import decrypt_secret, encrypt_secret
from src.models.contracts.oauth import UpdateOAuthConnectionRequest
from src.services.oauth_provider import (
    OAuthProviderClient,
    apply_private_key_update,
    certificate_expiry,
    certificate_thumbprint,
    refresh_oauth_token_http,
    validate_private_key_jwt_configuration,
)


def _key_and_certificate() -> tuple[str, str, object]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_key = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(timezone.utc) - timedelta(minutes=1))
        .not_valid_after(datetime.now(timezone.utc) + timedelta(days=1))
        .sign(key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
        .decode()
    )
    return private_key, certificate, key.public_key()


def _context(private_key: str, certificate: str) -> dict:
    return {
        "token_id": None,
        "provider_id": "provider-id",
        "provider_name": "integration",
        "oauth_flow_type": "client_credentials",
        "client_id": "client-id",
        "encrypted_client_secret": b"",
        "token_endpoint_auth_method": "private_key_jwt",
        "encrypted_private_key": encrypt_secret(private_key).encode(),
        "certificate": certificate,
        "signing_algorithm": "PS256",
        "key_id": "configured-kid",
        "assertion_audience": "https://auth0.example.test/custom-audience",
        "token_url": "https://idp.example.test/token",
        "token_url_defaults": {},
        "scopes": ["read"],
        "audience": "https://resource.example.test/api",
        "encrypted_refresh_token": None,
        "context_error": None,
    }


def test_private_key_jwt_rejects_encrypted_or_undersized_rsa_keys():
    small_key = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    small_pem = small_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    with pytest.raises(ValueError, match="at least 2048"):
        validate_private_key_jwt_configuration(small_pem, None, "RS256")

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    encrypted_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(b"passphrase"),
    ).decode()
    with pytest.raises(ValueError, match="unencrypted"):
        validate_private_key_jwt_configuration(encrypted_pem, None, "RS256")


@pytest.mark.parametrize("flow", ["authorization_code", "refresh_token"])
def test_private_key_jwt_requires_client_credentials_grant(flow):
    from src.models.contracts.oauth import CreateOAuthConnectionRequest

    with pytest.raises(ValueError, match="only for client_credentials"):
        CreateOAuthConnectionRequest(
            integration_id="integration-id",
            client_id="client-id",
            oauth_flow_type=flow,
            token_endpoint_auth_method="private_key_jwt",
            token_url="https://issuer.example/token",
        )


@pytest.mark.asyncio
async def test_private_key_jwt_uses_ps256_certificate_thumbprint_and_fresh_assertions():
    private_key, certificate, public_key = _key_and_certificate()
    captured: dict[str, object] = {}

    class FakeClient:
        async def get_client_credentials_token(self, **kwargs):
            captured.update(kwargs)
            return True, {
                "access_token": "fresh-access-token",
                "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
            }

    with patch("src.services.oauth_provider.OAuthProviderClient", return_value=FakeClient()):
        outcome = await refresh_oauth_token_http(_context(private_key, certificate))

    assert outcome["success"] is True
    assert captured["audience"] == "https://resource.example.test/api"
    factory = captured["client_assertion_factory"]
    assertion_one = factory()
    assertion_two = factory()
    one_claims = jwt.decode(
        assertion_one,
        public_key,
        algorithms=["PS256"],
        audience="https://auth0.example.test/custom-audience",
    )
    two_claims = jwt.decode(
        assertion_two,
        public_key,
        algorithms=["PS256"],
        audience="https://auth0.example.test/custom-audience",
    )
    header = jwt.get_unverified_header(assertion_one)
    assert header["kid"] == "configured-kid"
    assert header["x5t#S256"] == certificate_thumbprint(certificate)
    assert one_claims["iss"] == one_claims["sub"] == "client-id"
    assert one_claims["jti"] != two_claims["jti"]
    assert one_claims["exp"] - one_claims["iat"] == 60


@pytest.mark.asyncio
async def test_client_request_factory_mints_a_new_assertion_on_each_retry():
    client = OAuthProviderClient(max_retries=2)
    assertions: list[str] = []
    sequence = count()

    class Response:
        def __init__(self, status: int):
            self.status = status

        async def json(self):
            return (
                {"access_token": "fresh", "expires_in": 60}
                if self.status == 200
                else {"error_description": "retry"}
            )

    class ResponseContext:
        def __init__(self, response):
            self.response = response

        async def __aenter__(self):
            return self.response

        async def __aexit__(self, *_args):
            return False

    statuses = iter([500, 200])

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def post(self, _url, *, data, headers, allow_redirects):
            assert allow_redirects is False
            assertions.append(data["client_assertion"])
            assert data["scope"] == "read"
            assert data["audience"] == "resource-audience"
            assert headers["Content-Type"] == "application/x-www-form-urlencoded"
            return ResponseContext(Response(next(statuses)))

    with (
        patch("src.services.oauth_provider.aiohttp.ClientSession", return_value=Session()),
        patch("src.services.oauth_provider.asyncio.sleep", new=AsyncMock()),
    ):
        success, result = await client.get_client_credentials_token(
            token_url="https://idp.example.test/token",
            client_id="client-id",
            client_assertion_factory=lambda: str(next(sequence)),
            scopes="read",
            audience="resource-audience",
        )
    assert success is True
    assert result["access_token"] == "fresh"
    assert assertions == ["0", "1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("malformed_response", [False, True])
async def test_private_key_jwt_provider_echo_is_not_returned_or_logged(caplog, malformed_response):
    echoed_assertion = "assertion-that-must-not-leak"

    class Response:
        status = 400

        async def json(self):
            if malformed_response:
                raise ValueError(echoed_assertion)
            return {"error_description": echoed_assertion}

    class ResponseContext:
        async def __aenter__(self):
            return Response()

        async def __aexit__(self, *_args):
            return False

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def post(self, *_args, **_kwargs):
            return ResponseContext()

    with patch("src.services.oauth_provider.aiohttp.ClientSession", return_value=Session()):
        success, result = await OAuthProviderClient().get_client_credentials_token(
            token_url="https://idp.example.test/token",
            client_id="client-id",
            client_assertion_factory=lambda: echoed_assertion,
        )
    assert success is False
    assert result["error_description"] == (
        "Client assertion token request failed"
        if malformed_response else "Token endpoint rejected client assertion"
    )
    assert echoed_assertion not in caplog.text


@pytest.mark.asyncio
async def test_sdk_auto_refresh_returns_only_access_credentials_not_private_key():
    private_key, certificate, _ = _key_and_certificate()
    provider = SimpleNamespace(
        provider_name="private-jwt",
        client_id="client-id",
        token_url="https://idp.example.test/{entity_id}/token",
        token_url_defaults={},
        oauth_flow_type="client_credentials",
        token_endpoint_auth_method="private_key_jwt",
        encrypted_client_secret=b"",
        encrypted_private_key=encrypt_secret(private_key).encode(),
        certificate=certificate,
        signing_algorithm="RS256",
        key_id=None,
        assertion_audience=None,
        authorization_url=None,
        scopes=["read"],
        audience=None,
    )
    client = AsyncMock()
    client.get_client_credentials_token.return_value = (
        True,
        {"access_token": "fresh", "expires_at": datetime.now(timezone.utc)},
    )
    with patch("src.services.oauth_provider.OAuthProviderClient", return_value=client):
        data = await build_oauth_data(
            provider,
            None,
            "tenant",
            lambda *, url, entity_id, defaults: url.replace("{entity_id}", entity_id),
            decrypt_secret,
            can_read_secrets=True,
        )
    assert data["access_token"] == "fresh"
    assert "private_key" not in data
    assert private_key not in repr(data)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "expired,allowed,external,expected",
    [
        (True, True, False, "fresh"),
        (False, True, False, "stored"),
        (True, False, False, "[SECRET]"),
        (True, True, True, "stored"),
    ],
)
async def test_only_an_authorized_internal_read_can_replace_an_expired_app_token(
    expired, allowed, external, expected,
):
    private_key, certificate, _ = _key_and_certificate()
    provider = SimpleNamespace(**_context(private_key, certificate), authorization_url=None)
    token = SimpleNamespace(
        organization_id=None,
        encrypted_access_token=encrypt_secret("stored").encode(),
        encrypted_refresh_token=encrypt_secret("obsolete").encode(),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=-1 if expired else 1),
    )
    fetch = AsyncMock(return_value=(True, {"access_token": "fresh"}))
    with patch.object(OAuthProviderClient, "get_client_credentials_token", fetch):
        data = await build_oauth_data(
            provider, token, None, None, decrypt_secret,
            can_read_secrets=allowed, external=external,
        )
    assert data["access_token"] == expected
    assert data["refresh_token"] is None and data["client_secret"] is None
    assert fetch.await_count == int(expected == "fresh")


@pytest.mark.parametrize("old_audience", ["", None, "https://resource.example.test"])
def test_noop_private_key_jwt_edit_preserves_existing_tokens_and_key(old_audience):
    private_key, certificate, _ = _key_and_certificate()
    encrypted_key = encrypt_secret(private_key).encode()
    provider = SimpleNamespace(
        id="provider-id",
        oauth_flow_type="client_credentials",
        client_id="client-id",
        encrypted_client_secret=b"",
        token_endpoint_auth_method="private_key_jwt",
        encrypted_private_key=encrypted_key,
        certificate=certificate,
        signing_algorithm="RS256",
        key_id="key-1",
        assertion_audience="https://issuer.example.test/token",
        token_url="https://issuer.example.test/token",
        scopes=["read"],
        audience=old_audience,
        status="completed",
        status_message=None,
    )
    request = UpdateOAuthConnectionRequest(
        oauth_flow_type="client_credentials",
        client_id="client-id",
        token_endpoint_auth_method="private_key_jwt",
        certificate=certificate,
        signing_algorithm="RS256",
        key_id="key-1",
        assertion_audience="https://issuer.example.test/token",
        token_url="https://issuer.example.test/token",
        scopes=["read"],
        audience=old_audience or None,
    )

    changed = apply_private_key_update(provider, request, uses_key=True)

    assert changed is False
    assert provider.encrypted_private_key == encrypted_key
    assert provider.status == "completed"


def test_private_key_jwt_auth_edit_invalidates_existing_tokens():
    private_key, _certificate, _ = _key_and_certificate()
    provider = SimpleNamespace(
        id="provider-id",
        oauth_flow_type="client_credentials",
        client_id="client-id",
        encrypted_client_secret=b"",
        token_endpoint_auth_method="private_key_jwt",
        encrypted_private_key=encrypt_secret(private_key).encode(),
        certificate=None,
        signing_algorithm="RS256",
        key_id="old-key",
        assertion_audience=None,
        token_url="https://issuer.example.test/token",
        scopes=[],
        audience=None,
        status="completed",
        status_message=None,
    )

    changed = apply_private_key_update(
        provider, UpdateOAuthConnectionRequest(key_id="new-key"), uses_key=True
    )

    assert changed is True
    assert provider.key_id == "new-key"


def test_certificate_must_match_and_contain_no_other_pem():
    key, certificate, _ = _key_and_certificate()
    other_key, _, _ = _key_and_certificate()
    with pytest.raises(ValueError, match="does not match"):
        validate_private_key_jwt_configuration(other_key, certificate, "RS256")
    with pytest.raises(ValueError, match="single public"):
        validate_private_key_jwt_configuration(key, certificate + key, "RS256")
    assert certificate_expiry(certificate) == x509.load_pem_x509_certificate(certificate.encode()).not_valid_after_utc


@pytest.mark.asyncio
@pytest.mark.parametrize("auth_fields", [
    {"token_endpoint_auth_method": "private_key_jwt"},
    {},
    {"token_endpoint_auth_method": "client_secret_post", "encrypted_client_secret": "YQ=="},
])
async def test_workspace_import_preserves_an_existing_private_key(auth_fields):
    from uuid import uuid4

    from shared.export_import import _import_oauth_provider
    from src.models.contracts.export_import import ImportResult, OAuthProviderExportItem

    rotation = {"object_id": "app", "pending": {"encrypted": "pending-key"}}
    provider = SimpleNamespace(organization_id=None, encrypted_private_key=b"retained-encrypted-key",
                               certificate_rotation=rotation, certificate="active",
                               client_id="local", token_url="https://issuer.example/token")
    integration = SimpleNamespace(id=uuid4(), name="JWT integration")
    db = AsyncMock()
    db.scalar.return_value = provider
    item = OAuthProviderExportItem(
        provider_name="jwt-integration", client_id="client-id",
        **{"encrypted_client_secret": "", **auth_fields},
    )
    result = ImportResult(entity_type="integrations")
    with (
        patch("shared.export_import._resolve_org_id", new=AsyncMock(return_value=None)),
        patch("shared.export_import.require_permission"),
    ):
        await _import_oauth_provider(db, object(), integration, item, None, result)
    assert "kept the managed Entra certificate" in result.warnings[0]
    assert provider.encrypted_private_key == b"retained-encrypted-key"
    assert provider.certificate_rotation == rotation
    assert provider.certificate == "active"
    assert provider.client_id == "local" and provider.token_url == "https://issuer.example/token"


@pytest.mark.asyncio
async def test_entra_rotation_verifies_before_switch_and_retires_only_known_key(monkeypatch):
    from uuid import uuid4
    from src.services import oauth_certificates as certs
    from src.core.security import decrypt_secret

    private, pem, public = _key_and_certificate()
    old_id, new_id, object_id = (str(uuid4()) for _ in range(3))
    now = datetime.now(timezone.utc)
    provider = SimpleNamespace(
        id=uuid4(), provider_name="Inventory", provider_metadata={}, certificate=pem,
        encrypted_private_key=encrypt_secret(private).encode(), client_id=str(uuid4()),
        token_url=f"https://login.microsoftonline.com/{uuid4()}/oauth2/v2.0/token",
        oauth_flow_type="client_credentials", token_endpoint_auth_method="private_key_jwt",
        key_id=None, assertion_audience=None, signing_algorithm="PS256",
        scopes=["api://inventory/.default"], audience=None,
        certificate_rotation={"object_id": object_id, "key_id": old_id},
    )
    tokens = AsyncMock(side_effect=[
        (True, {"access_token": "test"}), (False, {"error": "rejected"}),
        (True, {"access_token": "test"}), (True, {"access_token": "test"}),
    ])
    monkeypatch.setattr(OAuthProviderClient, "get_client_credentials_token", tokens)
    import httpx
    post = AsyncMock(side_effect=[
        httpx.Response(200, json={"keyId": new_id}, request=httpx.Request("POST", "https://example.test")),
        httpx.Response(204, request=httpx.Request("POST", "https://example.test")),
    ])
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert await certs.prepare_replacement(provider, now)
    assert not await certs.prepare_replacement(provider, now)
    assert certs.renewal_status(provider).status == "registering"
    await certs.rotate(provider, now, first_attempt=True)
    assert provider.certificate == pem
    assert post.call_args.args[0].endswith(f"/applications/{object_id}/addKey")
    body = post.call_args.kwargs["json"]
    assert body["keyCredential"]["usage"] == "Verify"
    assert jwt.decode(body["proof"], public, algorithms=["RS256"],
                      audience="00000002-0000-0000-c000-000000000000")["iss"] == object_id
    assert tokens.call_args.kwargs["scopes"] == certs.GRAPH_SCOPE
    pending = provider.certificate_rotation["pending"]
    with pytest.raises(ValueError, match="verification failed"):
        await certs.rotate(provider, now)
    assert provider.certificate == pem and provider.certificate_rotation["pending"] == pending
    # Propagation may complete after the old certificate expires. The registered
    # replacement can still prove itself against the actual resource.
    now += timedelta(days=2)
    await certs.rotate(provider, now)
    assert provider.certificate == pending["certificate"]
    validate_private_key_jwt_configuration(decrypt_secret(provider.encrypted_private_key.decode()),
                                           provider.certificate, "PS256")
    assert tokens.call_args.kwargs["scopes"] == "api://inventory/.default"
    await certs.rotate(provider, now + timedelta(hours=23))
    assert post.await_count == 1
    await certs.rotate(provider, now + timedelta(days=1))
    assert post.call_args.args[0].endswith("/removeKey")
    assert post.call_args.kwargs["json"]["keyId"] == old_id
    assert provider.certificate_rotation == {
        "object_id": object_id, "key_id": new_id, "last_renewed_at": now.isoformat(),
    }
    provider.token_url = "https://example.test/token"
    with pytest.raises(ValueError, match="Microsoft Entra"):
        await certs.rotate(provider, now)


@pytest.mark.asyncio
async def test_managed_certificate_setup_verifies_token_and_preserves_pending_on_edit(monkeypatch):
    from uuid import uuid4
    from fastapi import HTTPException
    from src.services import oauth_certificates as certs

    private, pem, _ = _key_and_certificate()
    provider = SimpleNamespace(
        id=uuid4(), provider_name="Inventory", provider_metadata={}, certificate=pem,
        encrypted_private_key=encrypt_secret(private).encode(), client_id=str(uuid4()),
        token_url=f"https://login.microsoftonline.com/{uuid4()}/oauth2/v2.0/token",
        oauth_flow_type="client_credentials", token_endpoint_auth_method="private_key_jwt",
        key_id=None, assertion_audience=None, signing_algorithm="PS256",
        scopes=[certs.GRAPH_SCOPE], audience=None, certificate_rotation=None,
    )
    request = UpdateOAuthConnectionRequest(entra_object_id=uuid4())
    token = AsyncMock(side_effect=[(False, {}), (True, {"access_token": "verified"}),
                                   (True, {"access_token": "verified"})])
    monkeypatch.setattr(OAuthProviderClient, "get_client_credentials_token", token)
    with pytest.raises(HTTPException, match="verification failed"):
        await certs.configure_certificate(provider, request)
    assert provider.certificate_rotation is None
    result = await certs.configure_certificate(provider, request)
    assert result and result["access_token"] == "verified"
    assert provider.certificate_rotation["object_id"] == str(request.entra_object_id)
    renewal = certs.renewal_status(provider)
    assert renewal and renewal.status == "scheduled" and renewal.renew_at
    provider.certificate_rotation["pending"] = {"encrypted": "pending"}
    await certs.configure_certificate(provider, request)
    renewal = certs.renewal_status(provider)
    assert renewal and renewal.status == "verifying"
    assert "encrypted" not in renewal.model_dump_json()
    await certs.configure_certificate(provider, UpdateOAuthConnectionRequest(entra_object_id=None))
    assert provider.certificate_rotation is None


@pytest.mark.asyncio
async def test_entra_lookup_after_verification_and_manual_retry(monkeypatch):
    from uuid import uuid4
    import httpx
    from fastapi import HTTPException
    from src.services import oauth_certificates as certs

    client_id, object_id = uuid4(), uuid4()
    provider = SimpleNamespace(
        client_id=str(client_id), token_url=f"https://login.microsoftonline.com/{uuid4()}/oauth2/v2.0/token",
        certificate=_key_and_certificate()[1], encrypted_private_key=b"encrypted", provider_metadata={},
        oauth_flow_type="client_credentials", token_endpoint_auth_method="private_key_jwt",
        signing_algorithm="PS256", audience=None, key_id=None, assertion_audience=None,
        scopes=["api://inventory/.default"], certificate_rotation=None,
    )
    exchange = AsyncMock(side_effect=[{"access_token": value} for value in
                                      ("resource", "graph", "resource", "graph", "resource")])
    monkeypatch.setattr(certs, "exchange", exchange)
    url = f"https://graph.microsoft.com/v1.0/applications(appId='{client_id}')"
    get = AsyncMock(side_effect=[
        httpx.Response(403, request=httpx.Request("GET", url)),
        httpx.Response(200, json={"id": str(object_id)}, request=httpx.Request("GET", url)),
    ])
    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    auto = UpdateOAuthConnectionRequest(entra_object_id="auto")
    with pytest.raises(HTTPException) as error:
        await certs.configure_certificate(provider, auto)
    assert error.value.detail == {"code": "entra_object_id_required"}
    assert provider.certificate_rotation is None
    assert await certs.configure_certificate(provider, auto) == {"access_token": "resource"}
    get.assert_called_with(url, params={"$select": "id"}, headers={"Authorization": "Bearer graph"})
    assert provider.certificate_rotation == {"object_id": str(object_id)}
    await certs.configure_certificate(provider, UpdateOAuthConnectionRequest(entra_object_id=object_id))
    assert get.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("old_expired", [False, True])
async def test_lost_registration_response_without_graph_read_verifies_staged_key(monkeypatch, old_expired):
    from uuid import uuid4

    import httpx

    from src.services import oauth_certificates as certs

    private, pem, _ = _key_and_certificate()
    old_id = str(uuid4())
    provider = SimpleNamespace(
        provider_metadata={}, certificate=pem, encrypted_private_key=encrypt_secret(private).encode(),
        client_id=str(uuid4()), token_url=f"https://login.microsoftonline.com/{uuid4()}/oauth2/v2.0/token",
        oauth_flow_type="client_credentials", token_endpoint_auth_method="private_key_jwt",
        key_id=None, assertion_audience=None, signing_algorithm="PS256",
        scopes=["api://inventory/.default"], audience=None,
        certificate_rotation={"object_id": str(uuid4()), "key_id": old_id},
    )
    now = datetime.now(timezone.utc)
    assert await certs.prepare_replacement(provider, now)
    staged = provider.certificate_rotation["registering"]
    if old_expired:
        now += timedelta(days=2)
    read = AsyncMock(side_effect=httpx.HTTPStatusError(
        "Forbidden", request=httpx.Request("GET", "https://graph.microsoft.com"),
        response=httpx.Response(403),
    ))
    post = AsyncMock()
    monkeypatch.setattr(certs, "_read_registration", read)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    accepted = False

    async def exchange(_provider, encrypted, certificate, scopes):
        if certificate == pem:
            assert scopes == [certs.GRAPH_SCOPE]
            return {"access_token": "graph"}
        assert (encrypted, certificate, scopes) == (staged["encrypted"], staged["certificate"], provider.scopes)
        if not accepted:
            raise ValueError("Candidate not yet accepted")
        return {"access_token": "verified"}

    monkeypatch.setattr(certs, "exchange", exchange)
    with pytest.raises(ValueError, match="Candidate not yet accepted"):
        await certs.rotate(provider, now)
    assert provider.certificate == pem
    assert provider.certificate_rotation["registering"] == staged
    accepted = True
    await certs.rotate(provider, now)
    post.assert_not_awaited()
    assert provider.certificate == staged["certificate"]
    assert provider.encrypted_private_key == staged["encrypted"].encode()
    assert provider.certificate_rotation["retire_id"] == old_id
    assert "key_id" not in provider.certificate_rotation
    assert "registering" not in provider.certificate_rotation
    assert certs.renewal_status(provider).status == "scheduled"


@pytest.mark.asyncio
async def test_retry_requires_a_complete_listing_of_this_apps_certificates(monkeypatch):
    from uuid import uuid4

    import httpx

    from src.services import oauth_certificates as certs

    encrypted, pem = certs.generate_pair()
    object_id = str(uuid4())
    provider = SimpleNamespace(
        encrypted_private_key=encrypted.encode(),
        certificate=pem,
        certificate_rotation={"object_id": object_id},
    )
    monkeypatch.setattr(certs, "exchange", AsyncMock(return_value={"access_token": "verified"}))
    post = AsyncMock()
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    # A successful read without the public key bytes cannot disprove an earlier write.
    monkeypatch.setattr(certs, "_read_registration", AsyncMock(return_value={
        "id": object_id, "keyCredentials": [{"keyId": str(uuid4()), "key": None}],
    }))
    with pytest.raises(ValueError, match="confirm the active certificate"):
        await certs.graph_action(provider, "addKey", {"keyCredential": {"key": "candidate"}}, reconcile=True)
    post.assert_not_awaited()


def test_manual_replacement_clears_pending_work_for_the_previous_certificate():
    original, certificate, _ = _key_and_certificate()
    replacement, new_certificate, _ = _key_and_certificate()
    provider = SimpleNamespace(
        token_endpoint_auth_method="private_key_jwt", signing_algorithm="PS256",
        encrypted_private_key=encrypt_secret(original).encode(), certificate=certificate,
        certificate_rotation={"object_id": "app", "key_id": "old", "pending": {"key_id": "pending"}},
    )
    assert apply_private_key_update(
        provider, UpdateOAuthConnectionRequest(private_key=replacement, certificate=new_certificate),
        uses_key=True,
    )
    assert provider.certificate_rotation == {"object_id": "app"}
    assert provider.certificate == new_certificate
    assert decrypt_secret(provider.encrypted_private_key.decode()) == replacement
