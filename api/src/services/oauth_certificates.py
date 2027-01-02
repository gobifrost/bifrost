"""Server-held RSA credentials and Microsoft Entra self-service rollover."""

import asyncio
import base64
import logging
from datetime import UTC, datetime, timedelta
import re
from typing import Literal
from uuid import UUID, uuid4

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException

from src.core.cache.redis_client import get_redis
from src.core.security import decrypt_secret, encrypt_secret
from src.models.contracts.integrations import OAuthCertificateRenewal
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

logger = logging.getLogger(__name__)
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


def renewal_status(provider: OAuthProvider) -> OAuthCertificateRenewal | None:
    state = provider.certificate_rotation
    if not state:
        return None
    expires = certificate_expiry(provider.certificate)
    error = state.get("error")
    if not expires:
        error = "Upload a valid certificate to resume renewal."
    status: Literal["scheduled", "registering", "verifying", "failed"]
    if error:
        status = "failed"
    elif state.get("pending"):
        status = "verifying"
    elif state.get("registering"):
        status = "registering"
    else:
        status = "scheduled"
    last_renewed = state.get("last_renewed_at")
    return OAuthCertificateRenewal(
        status=status,
        renew_at=expires - LEAD if expires else None,
        last_renewed_at=datetime.fromisoformat(last_renewed) if last_renewed else None,
        error=error,
    )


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
    provider: OAuthProvider, encrypted: str, certificate: str | None, scopes: list[str]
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
            "audience": provider.audience,
            "certificate": certificate,
            "signing_algorithm": provider.signing_algorithm,
            "key_id": provider.key_id,
            "assertion_audience": provider.assertion_audience,
        }
    )
    if not result["success"]:
        raise ValueError(
            "Client verification failed. Check the client ID, registered public key, token URL and scope."
        )
    result["expires_at"] = result["expires_at"] or datetime.now(UTC) + timedelta(
        hours=1
    )
    return result


def _graph_response(response: httpx.Response) -> dict:
    response.raise_for_status()
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("Microsoft Graph returned an invalid response.")
    return body


async def _read_registration(
    provider: OAuthProvider, token: dict, *, include_keys: bool = False
) -> dict:
    client_id = UUID(provider.client_id)
    async with httpx.AsyncClient(timeout=5) as client:
        response = await client.get(
            f"https://graph.microsoft.com/v1.0/applications(appId='{client_id}')",
            params={"$select": "id,keyCredentials" if include_keys else "id"},
            headers={"Authorization": f"Bearer {token['access_token']}"},
        )
        return _graph_response(response)


async def lookup_object_id(provider: OAuthProvider, verified: dict) -> str:
    """Resolve only this registration. No directory permission is requested."""
    assert provider.encrypted_private_key and provider.certificate
    try:
        token = verified if provider.scopes == [GRAPH_SCOPE] else await exchange(
            provider, provider.encrypted_private_key.decode(), provider.certificate, [GRAPH_SCOPE]
        )
        registration = await _read_registration(provider, token)
        return str(UUID(str(registration["id"])))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise HTTPException(422, {"code": "entra_object_id_required"}) from None


async def configure_certificate(provider: OAuthProvider, request: Request) -> dict | None:
    state = provider.certificate_rotation or {}
    object_id = (
        str(request.entra_object_id)
        if request.entra_object_id
        else None
        if "entra_object_id" in request.model_fields_set
        else state.get("object_id")
    )
    if request.entra_object_id and provider.token_endpoint_auth_method != "private_key_jwt":
        raise HTTPException(422, "Automatic certificate renewal requires Private Key JWT.")
    if provider.token_endpoint_auth_method != "private_key_jwt":
        provider.certificate_rotation = None
        return None
    if not object_id:
        provider.certificate_rotation = None
        # A generic setup verifies only a credential supplied in this request.
        # Templated endpoints need an organization's mapping before they can be used.
        if not request.private_key or "{" in (provider.token_url or ""):
            return None
    try:
        if object_id:
            validate_entra(provider)
            expires = certificate_expiry(provider.certificate)
            if not expires or expires <= datetime.now(UTC):
                raise ValueError("Choose a valid, unexpired certificate for Microsoft Entra.")
        if not provider.encrypted_private_key or not provider.client_id or not provider.token_url:
            raise ValueError("Provide the client ID, token URL and private key.")
        result = await exchange(
            provider,
            provider.encrypted_private_key.decode(),
            provider.certificate,
            provider.scopes,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if not object_id:
        return result
    if object_id == "auto":
        object_id = await lookup_object_id(provider, result)
    if request.private_key or state.get("object_id") != object_id:
        provider.certificate_rotation = {"object_id": object_id}
    return result


def _graph_certificate(pem: str) -> str:
    der = x509.load_pem_x509_certificate(pem.encode()).public_bytes(serialization.Encoding.DER)
    return base64.b64encode(der).decode()


async def graph_action(
    provider: OAuthProvider,
    action: Literal["addKey", "removeKey"],
    payload: dict,
    *,
    reconcile: bool = False,
) -> dict:
    from src.services.oauth_client_assertion import encode_rollover_proof

    assert provider.certificate_rotation and provider.certificate and provider.encrypted_private_key
    encrypted = provider.encrypted_private_key.decode()
    token = await exchange(provider, encrypted, provider.certificate, [GRAPH_SCOPE])
    object_id = str(UUID(provider.certificate_rotation["object_id"]))
    if reconcile:
        # The preceding POST may have succeeded even though its response was lost.
        # Never repeat a write on an incomplete or unrelated credential listing.
        registration = await _read_registration(provider, token, include_keys=True)
        keys = registration["keyCredentials"]
        active = _graph_certificate(provider.certificate)
        if (
            registration["id"] != object_id
            or not isinstance(keys, list)
            or not all(isinstance(k, dict) and k.get("keyId") and k.get("key") for k in keys)
            or not any(k["key"] == active for k in keys)
        ):
            raise ValueError("Could not confirm the active certificate in Microsoft Graph.")
        if action == "addKey":
            for registered in keys:
                if registered.get("key") == payload["keyCredential"]["key"]:
                    return {"keyId": registered["keyId"]}
        elif not any(k["keyId"] == payload["keyId"] for k in keys):
            return {}

    cert = x509.load_pem_x509_certificate(provider.certificate.encode())
    # Graph's proof uses the legacy x5t identifier. The signature is RSA/SHA-256.
    thumbprint = base64.urlsafe_b64encode(cert.fingerprint(hashes.SHA1())).rstrip(b"=").decode()
    proof = encode_rollover_proof(object_id, decrypt_secret(encrypted), thumbprint)
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(
            f"https://graph.microsoft.com/v1.0/applications/{object_id}/{action}",
            headers={"Authorization": f"Bearer {token['access_token']}"},
            json={**payload, "proof": proof},
        )
        if action == "addKey":
            return _graph_response(response)
        response.raise_for_status()
        return {}


async def prepare_replacement(provider: OAuthProvider, now: datetime) -> bool:
    """Stage a single encrypted candidate before contacting Graph."""
    state = provider.certificate_rotation
    if not state or state.get("pending") or state.get("registering"):
        return False
    expires = certificate_expiry(provider.certificate)
    if not expires or not now < expires <= now + LEAD:
        return False
    validate_entra(provider)
    encrypted, pem = await asyncio.to_thread(generate_pair)
    provider.certificate_rotation = {
        **state, "registering": {"encrypted": encrypted, "certificate": pem}
    }
    return True


async def _activate_replacement(
    provider: OAuthProvider, state: dict, replacement: dict, now: datetime,
) -> None:
    """Prove the replacement works for the configured resource before switching."""
    await exchange(provider, replacement["encrypted"], replacement["certificate"], provider.scopes)
    previous_id = state.pop("key_id", None)
    if previous_id:
        state.update(retire_id=previous_id, retire_after=(now + timedelta(days=1)).isoformat())
    # A verified key whose Graph ID couldn't be recovered expires in place.
    # Never associate it with the previous key's ID or guess which key to remove.
    if replacement.get("key_id"):
        state["key_id"] = replacement["key_id"]
    provider.encrypted_private_key = replacement["encrypted"].encode()
    provider.certificate = replacement["certificate"]
    state["last_renewed_at"] = now.isoformat()


async def rotate(provider: OAuthProvider, now: datetime, *, first_attempt: bool = False) -> None:
    """Advance registration, verification or retirement for one connection."""
    state = dict(provider.certificate_rotation or {})
    validate_entra(provider)
    expires = certificate_expiry(provider.certificate)
    if state.get("pending"):
        # The replacement may still work if the previous key expired between sweeps.
        await _activate_replacement(provider, state, state.pop("pending"), now)
    elif state.get("registering"):
        candidate = state.pop("registering")
        try:
            if not expires or expires <= now:
                raise ValueError("Expired certificate")
            result = await graph_action(
                provider,
                "addKey",
                {
                    "keyCredential": {
                        "type": "AsymmetricX509Cert",
                        "usage": "Verify",
                        "key": _graph_certificate(candidate["certificate"]),
                        "displayName": "Bifrost OAuth",
                    },
                    "passwordCredential": None,
                },
                reconcile=not first_attempt,
            )
            key_id = str(UUID(str(result["keyId"])))
        except (ValueError, KeyError, httpx.HTTPError):
            if first_attempt:
                raise
            # addKey may have succeeded even if we lost its response. A tenant
            # can disallow registration reads, or the previous key may have
            # expired. In either case the token endpoint can still verify it.
            await _activate_replacement(provider, state, candidate, now)
        else:
            state["pending"] = {**candidate, "key_id": key_id}
    elif not expires or expires <= now:
        raise ValueError("Expired certificate")
    elif state.get("retire_id") and now >= datetime.fromisoformat(state["retire_after"]):
        await graph_action(
            provider, "removeKey", {"keyId": state.pop("retire_id")},
            reconcile=bool(state.get("error")),
        )
        state.pop("retire_after")
    else:
        return
    state.pop("error", None)
    state.pop("notification_pending", None)
    provider.certificate_rotation = state


def _failure_message(provider: OAuthProvider) -> str:
    state = provider.certificate_rotation or {}
    if state.get("pending"):
        return "Could not verify the replacement. Check the app permissions and API scope."
    expires = certificate_expiry(provider.certificate)
    if not expires or expires <= datetime.now(UTC):
        return "The active certificate has expired or is invalid. Upload a new certificate in Entra."
    if state.get("retire_id") and not state.get("registering"):
        return "The new certificate is active. Could not remove the old certificate in Entra."
    return "Could not register a replacement. Check the Entra app registration and certificate policy."


async def _notify_failure(provider: OAuthProvider, message: str) -> None:
    from src.models.contracts.notifications import (
        NotificationCategory,
        NotificationCreate,
        NotificationStatus,
    )
    from src.services.notification_service import get_notification_service

    await get_notification_service().create_notification(
        user_id="system",
        for_admins=True,
        initial_status=NotificationStatus.FAILED,
        request=NotificationCreate(
            category=NotificationCategory.SYSTEM,
            title="Certificate Renewal Failed",
            description=f"{provider.provider_name}: {message}",
            metadata={"action_url": f"/integrations/{provider.integration_id}"},
        ),
    )


async def renew_certificates() -> int:
    from sqlalchemy import select

    from src.core.database import get_db_context
    from src.models.orm.integrations import Integration

    eligible = (
        select(OAuthProvider)
        .join(Integration, Integration.id == OAuthProvider.integration_id)
        .where(Integration.is_deleted.is_(False), OAuthProvider.certificate_rotation.isnot(None))
    )
    # Read only the public certificate and due dates for the common no-op case.
    now = datetime.now(UTC)
    rotation = OAuthProvider.certificate_rotation
    async with get_db_context() as db:
        rows = await db.execute(
            eligible.with_only_columns(
                OAuthProvider.id,
                OAuthProvider.certificate,
                rotation["retire_after"].as_string().label("retire_after"),
                (rotation["pending"].isnot(None) | rotation["registering"].isnot(None)).label("in_progress"),
            )
        )
        ids = [
            row.id for row in rows
            if row.in_progress
            or (certificate_expiry(row.certificate) or now) <= now + LEAD
            or (row.retire_after and datetime.fromisoformat(row.retire_after) <= now)
        ]

    failures = 0
    for provider_id in ids:
        locked = (
            eligible.where(OAuthProvider.id == provider_id)
            .with_for_update(of=OAuthProvider, skip_locked=True)
            .execution_options(populate_existing=True)
        )
        async with get_db_context() as db:
            provider = await db.scalar(locked)
            if not provider:
                continue
            try:
                now = datetime.now(UTC)
                first_attempt = await prepare_replacement(provider, now)
                if first_attempt:
                    # A process crash after addKey must not lose the corresponding key.
                    candidate = (provider.certificate_rotation or {})["registering"]
                    await db.commit()
                    provider = await db.scalar(locked)
                    if not provider or (provider.certificate_rotation or {}).get("registering") != candidate:
                        continue
                await rotate(provider, now, first_attempt=first_attempt)
            except (ValueError, KeyError, httpx.HTTPError):
                assert provider
                failures += 1
                state = provider.certificate_rotation or {}
                message = _failure_message(provider)
                failed = {**state, "error": message}
                if message != state.get("error") or state.get("notification_pending"):
                    try:
                        await _notify_failure(provider, message)
                        failed.pop("notification_pending", None)
                    except Exception as exc:
                        # A notification outage must not roll back the credential checkpoint.
                        failed["notification_pending"] = True
                        logger.warning("Certificate renewal notification failed (%s)", type(exc).__name__)
                provider.certificate_rotation = failed
    return failures
