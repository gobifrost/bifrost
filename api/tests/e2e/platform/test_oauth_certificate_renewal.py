"""Exercise certificate setup and scheduled rollover with Microsoft Graph stubbed."""

import base64
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from fastapi import HTTPException
from sqlalchemy import delete

from src.core.cache.redis_client import get_redis
from src.core.database import get_db_context
from src.jobs.platform.system_maintenance import OAuthRefreshPayload, run_oauth_refresh
from src.jobs.schedulers import oauth_token_refresh
from src.models.contracts.oauth import UpdateOAuthConnectionRequest
from src.models.orm.integrations import Integration
from src.models.orm.oauth import OAuthProvider
from src.services import notification_service, oauth_certificates
from src.services.oauth_provider import certificate_expiry


@pytest.mark.asyncio
async def test_only_the_draft_creator_can_use_the_cached_signing_key():
    owner = uuid4()
    draft = await oauth_certificates.create_draft(owner)
    try:
        request = UpdateOAuthConnectionRequest(
            token_endpoint_auth_method="private_key_jwt",
            certificate_draft_id=draft.draft_id,
            certificate=draft.certificate,
        )
        with pytest.raises(HTTPException) as denied:
            await oauth_certificates.resolve_draft(request, uuid4())
        assert denied.value.status_code == 422
        assert request.private_key is None

        await oauth_certificates.resolve_draft(request, owner)
        assert request.private_key is not None
    finally:
        async with get_redis() as cache:
            await cache.delete(f"oauth:certificate:{owner}:{draft.draft_id}")


@pytest.mark.asyncio
async def test_automatic_sweep_recovers_registered_certificate_after_graph_timeout(monkeypatch):
    """A lost addKey response must not orphan a key or replace the live key early."""
    encrypted, certificate = oauth_certificates.generate_pair()
    # Put the original credential in the renewal window without changing the clock.
    expires = certificate_expiry(certificate)
    assert expires
    monkeypatch.setattr(oauth_certificates, "LEAD", expires - datetime.now(UTC) + timedelta(minutes=1))

    integration_id, provider_id = uuid4(), uuid4()
    object_id, key_id = str(uuid4()), str(uuid4())
    name = f"Inventory {integration_id}"
    async with get_db_context() as db:
        db.add(Integration(id=integration_id, name=name, authentication_method="oauth"))
        await db.flush()
        db.add(OAuthProvider(
            id=provider_id,
            integration_id=integration_id,
            provider_name=name,
            client_id=str(uuid4()),
            token_url=f"https://login.microsoftonline.com/{uuid4()}/oauth2/v2.0/token",
            oauth_flow_type="client_credentials",
            token_endpoint_auth_method="private_key_jwt",
            signing_algorithm="PS256",
            encrypted_client_secret=b"",
            encrypted_private_key=encrypted.encode(),
            certificate=certificate,
            certificate_rotation={"object_id": object_id},
            scopes=[oauth_certificates.GRAPH_SCOPE],
        ))

    async def saved_provider():
        async with get_db_context() as db:
            provider = await db.get(OAuthProvider, provider_id)
            assert provider
            return provider

    original = x509.load_pem_x509_certificate(certificate.encode())
    existing = {
        "keyId": str(uuid4()),
        "key": base64.b64encode(original.public_bytes(serialization.Encoding.DER)).decode(),
    }
    registered = []

    async def register(_client, url, *, headers, json):
        assert url.endswith(f"/applications/{object_id}/addKey")
        registered.append({"keyId": key_id, "key": json["keyCredential"]["key"]})
        raise httpx.ReadTimeout("Response lost")

    async def read_keys(_client, url, *, params, headers):
        assert "keyCredentials" in params["$select"]
        return httpx.Response(
            200, request=httpx.Request("GET", url),
            json={"id": object_id, "keyCredentials": [existing, *registered]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", register)
    monkeypatch.setattr(httpx.AsyncClient, "get", read_keys)
    monkeypatch.setattr(oauth_token_refresh, "run_refresh_job", AsyncMock(side_effect=lambda **kwargs: {}))
    exchange = AsyncMock(return_value={"access_token": "test"})
    monkeypatch.setattr(oauth_certificates, "exchange", exchange)
    notifications = AsyncMock()
    notifications.create_notification.side_effect = RuntimeError("Notification service unavailable")
    monkeypatch.setattr(notification_service, "get_notification_service", lambda: notifications)
    context = SimpleNamespace(report=AsyncMock(), log=AsyncMock(), requested_by_email=None)

    try:
        result = await run_oauth_refresh(context, OAuthRefreshPayload())
        assert result["certificate_renewal_failed"] == 1
        failed = await saved_provider()
        assert failed.certificate == certificate
        assert failed.encrypted_private_key == encrypted.encode()
        assert failed.certificate_rotation["error"]
        assert failed.certificate_rotation["notification_pending"] is True
        assert failed.certificate_rotation["registering"]["encrypted"]
        notifications.create_notification.assert_awaited_once()

        await run_oauth_refresh(context, OAuthRefreshPayload())
        pending = await saved_provider()
        assert pending.certificate == certificate
        assert "error" not in pending.certificate_rotation
        assert "notification_pending" not in pending.certificate_rotation
        assert pending.certificate_rotation["pending"]["key_id"] == key_id
        assert len(registered) == 1

        await run_oauth_refresh(context, OAuthRefreshPayload())
        activated = await saved_provider()
        assert activated.encrypted_private_key != encrypted.encode()
        assert activated.certificate_rotation["key_id"] == key_id
        assert activated.certificate_rotation["last_renewed_at"]
        assert "pending" not in activated.certificate_rotation
        actual = x509.load_pem_x509_certificate(activated.certificate.encode())
        assert base64.b64encode(actual.public_bytes(serialization.Encoding.DER)).decode() == registered[0]["key"]
        assert exchange.await_args.args[2] == activated.certificate
        assert len(registered) == 1
    finally:
        async with get_db_context() as db:
            await db.execute(delete(OAuthProvider).where(OAuthProvider.id == provider_id))
            await db.execute(delete(Integration).where(Integration.id == integration_id))
