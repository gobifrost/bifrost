"""Server-held RSA credentials and Microsoft Entra self-service rollover."""

import asyncio
import base64
from datetime import UTC, datetime, timedelta
import re
from uuid import UUID, uuid4

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

from src.core.cache.redis_client import get_redis
from src.core.security import decrypt_secret, encrypt_secret
from src.models.contracts.oauth import (
    CertificateDraft,
    CreateOAuthConnectionRequest,
    UpdateOAuthConnectionRequest,
)
from src.models.orm.oauth import OAuthProvider
from src.services.oauth_provider import (
    certificate_expiry,
    refresh_oauth_token_http,
    validate_private_key_jwt_configuration,
)

Request = CreateOAuthConnectionRequest | UpdateOAuthConnectionRequest
GRAPH_SCOPE = "https://graph.microsoft.com/.default"
LEAD = timedelta(days=30)


def generate_pair() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "Bifrost OAuth")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    return (
        encrypt_secret(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            ).decode()
        ),
        cert.public_bytes(serialization.Encoding.PEM).decode(),
    )


async def create_draft(user_id: UUID) -> CertificateDraft:
    encrypted, certificate = await asyncio.to_thread(generate_pair)
    draft = CertificateDraft(draft_id=uuid4(), certificate=certificate)
    async with get_redis() as cache:
        await cache.set(
            f"oauth:certificate:{user_id}:{draft.draft_id}", encrypted, ex=1800
        )
    return draft


async def resolve_draft(request: Request, user_id: UUID) -> None:
    if not request.certificate_draft_id:
        return
    if (
        request.private_key
        or not request.certificate
        or request.token_endpoint_auth_method != "private_key_jwt"
    ):
        raise HTTPException(422, "Choose one certificate and its matching key.")
    async with get_redis() as cache:
        encrypted = await cache.get(
            f"oauth:certificate:{user_id}:{request.certificate_draft_id}"
        )
    if not encrypted:
        raise HTTPException(
            422, "Certificate setup expired. Generate and upload a new certificate."
        )
    key = decrypt_secret(encrypted)
    try:
        validate_private_key_jwt_configuration(
            key, request.certificate, request.signing_algorithm or "RS256"
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    request.private_key = key


def renewal_status(provider: OAuthProvider) -> str | None:
    state = provider.certificate_rotation
    if not state:
        return None
    if state.get("error"):
        return state["error"]
    if state.get("pending"):
        return "Verifying replacement certificate"
    expires = certificate_expiry(provider.certificate)
    if not expires:
        return "Renewal failed. Replace the certificate."
    return f"Automatic renewal · {(expires - LEAD):%b %d, %Y}"


def validate_entra(provider: OAuthProvider) -> None:
    match = re.fullmatch(
        r"https://login\.microsoftonline\.com/([a-fA-F0-9-]{36})/oauth2/v2\.0/token",
        provider.token_url or "",
    )
    if (
        not match
        or not provider.certificate
        or not provider.encrypted_private_key
        or provider.oauth_flow_type != "client_credentials"
        or provider.token_endpoint_auth_method != "private_key_jwt"
        or provider.signing_algorithm != "PS256"
        or provider.key_id
        or provider.assertion_audience
        or provider.audience
        or not provider.scopes
        or provider.provider_metadata.get("assertion_source_id")
    ):
        raise ValueError(
            "Use the Microsoft Entra defaults and a matching certificate for automatic renewal."
        )
    UUID(match[1])
    UUID(provider.client_id)


async def exchange(
    provider: OAuthProvider, encrypted: str, certificate: str, scopes: list[str]
) -> dict:
    result = await refresh_oauth_token_http(
        {
            "provider_id": provider.id,
            "provider_name": provider.provider_name,
            "oauth_flow_type": "client_credentials",
            "token_endpoint_auth_method": "private_key_jwt",
            "encrypted_client_secret": None,
            "encrypted_private_key": encrypted.encode(),
            "client_id": provider.client_id,
            "token_url": provider.token_url,
            "token_url_defaults": {},
            "scopes": scopes,
            "audience": None,
            "certificate": certificate,
            "signing_algorithm": "PS256",
        }
    )
    if not result["success"]:
        raise ValueError(
            "Certificate verification failed. Check the app registration and uploaded certificate."
        )
    result["expires_at"] = result["expires_at"] or datetime.now(UTC) + timedelta(
        hours=1
    )
    return result


async def lookup_object_id(provider: OAuthProvider, verified: dict) -> str:
    """Resolve only this registration. No directory permission is requested."""
    assert provider.encrypted_private_key and provider.certificate
    try:
        token = verified if provider.scopes == [GRAPH_SCOPE] else await exchange(
            provider, provider.encrypted_private_key.decode(), provider.certificate, [GRAPH_SCOPE]
        )
        client_id = UUID(provider.client_id)
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.get(
                f"https://graph.microsoft.com/v1.0/applications(appId='{client_id}')",
                params={"$select": "id"},
                headers={"Authorization": f"Bearer {token['access_token']}"},
            )
            response.raise_for_status()
            return str(UUID(str(response.json()["id"])))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(422, {"code": "entra_object_id_required"}) from None


async def configure_renewal(provider: OAuthProvider, request: Request) -> dict | None:
    state = provider.certificate_rotation or {}
    object_id = (
        str(request.entra_object_id)
        if request.entra_object_id
        else None
        if "entra_object_id" in request.model_fields_set
        else state.get("object_id")
    )
    if not object_id or provider.token_endpoint_auth_method != "private_key_jwt":
        provider.certificate_rotation = None
        return None
    try:
        validate_entra(provider)
        assert provider.encrypted_private_key and provider.certificate
        result = await exchange(
            provider,
            provider.encrypted_private_key.decode(),
            provider.certificate,
            provider.scopes,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if object_id == "auto":
        object_id = await lookup_object_id(provider, result)
    if request.private_key or state.get("object_id") != object_id:
        provider.certificate_rotation = {"object_id": object_id}
    return result


async def graph_action(provider: OAuthProvider, action: str, payload: dict) -> dict:
    from src.services.oauth_client_assertion import encode_rollover_proof

    assert (
        provider.certificate_rotation
        and provider.certificate
        and provider.encrypted_private_key
    )
    encrypted = provider.encrypted_private_key.decode()
    token = await exchange(provider, encrypted, provider.certificate, [GRAPH_SCOPE])
    cert = x509.load_pem_x509_certificate(provider.certificate.encode())
    # Graph's proof uses the legacy x5t identifier. The signature is RSA/SHA-256.
    thumbprint = (
        base64.urlsafe_b64encode(cert.fingerprint(hashes.SHA1())).rstrip(b"=").decode()
    )
    object_id = str(UUID(provider.certificate_rotation["object_id"]))
    proof = encode_rollover_proof(object_id, decrypt_secret(encrypted), thumbprint)
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            f"https://graph.microsoft.com/v1.0/applications/{object_id}/{action}",
            headers={"Authorization": f"Bearer {token['access_token']}"},
            json={**payload, "proof": proof},
        )
        response.raise_for_status()
        return response.json() if action == "addKey" else {}


async def rotate(provider: OAuthProvider, now: datetime) -> None:
    """Perform one durable step per sweep. Never replace a working key before verification."""
    state = dict(provider.certificate_rotation or {})
    validate_entra(provider)
    expires = certificate_expiry(provider.certificate)
    if not expires or expires <= now:
        raise ValueError("Expired certificate")
    if state.get("retire_id") and now >= datetime.fromisoformat(state["retire_after"]):
        await graph_action(provider, "removeKey", {"keyId": state.pop("retire_id")})
        state.pop("retire_after")
    elif state.get("pending"):
        pending = state["pending"]
        await exchange(
            provider, pending["encrypted"], pending["certificate"], provider.scopes
        )
        if state.get("key_id"):
            state.update(
                retire_id=state["key_id"],
                retire_after=(now + timedelta(days=1)).isoformat(),
            )
        provider.encrypted_private_key = pending["encrypted"].encode()
        provider.certificate = pending["certificate"]
        state["key_id"] = pending["key_id"]
        state.pop("pending")
    elif expires - now <= LEAD:
        encrypted, pem = await asyncio.to_thread(generate_pair)
        der = x509.load_pem_x509_certificate(pem.encode()).public_bytes(
            serialization.Encoding.DER
        )
        result = await graph_action(
            provider,
            "addKey",
            {
                "keyCredential": {
                    "type": "AsymmetricX509Cert",
                    "usage": "Verify",
                    "key": base64.b64encode(der).decode(),
                    "displayName": "Bifrost OAuth",
                },
                "passwordCredential": None,
            },
        )
        state["pending"] = {
            "key_id": str(UUID(result["keyId"])),
            "certificate": pem,
            "encrypted": encrypted,
        }
    else:
        return
    state.pop("error", None)
    provider.certificate_rotation = state


async def renew_certificates() -> int:
    from sqlalchemy import select
    from src.core.database import get_db_context
    from src.models.orm.integrations import Integration

    eligible = (
        select(OAuthProvider)
        .join(Integration, Integration.id == OAuthProvider.integration_id)
        .where(
            Integration.is_deleted.is_(False),
            OAuthProvider.certificate_rotation.isnot(None),
        )
    )
    async with get_db_context() as db:
        ids = list(
            (await db.scalars(eligible.with_only_columns(OAuthProvider.id))).all()
        )
    failures = 0
    for provider_id in ids:
        async with get_db_context() as db:
            provider = await db.scalar(
                eligible.where(OAuthProvider.id == provider_id).with_for_update(
                    of=OAuthProvider, skip_locked=True
                )
            )
            if not provider:
                continue
            try:
                await rotate(provider, datetime.now(UTC))
            except (ValueError, KeyError, httpx.HTTPError):
                failures += 1
                state = provider.certificate_rotation or {}
                step = (
                    "verify the new certificate"
                    if state.get("pending")
                    else (
                        "retire the old certificate"
                        if state.get("retire_id")
                        else "register a replacement"
                    )
                )
                if not state.get("error"):
                    from src.models.contracts.notifications import (
                        NotificationCategory,
                        NotificationCreate,
                        NotificationStatus,
                    )
                    from src.services.notification_service import (
                        get_notification_service,
                    )

                    await get_notification_service().create_notification(
                        user_id="system",
                        for_admins=True,
                        initial_status=NotificationStatus.FAILED,
                        request=NotificationCreate(
                            category=NotificationCategory.SYSTEM,
                            title="Certificate Renewal Failed",
                            description=f"{provider.provider_name} could not {step}. Check the Entra app registration.",
                            metadata={
                                "action_url": f"/integrations/{provider.integration_id}"
                            },
                        ),
                    )
                provider.certificate_rotation = {
                    **state,
                    "error": f"Renewal failed. Could not {step}. Check the Entra app registration.",
                }
    return failures
