"""Install one synthetic, user-bound grant without contacting an OAuth provider."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from shared.connection_fields import destination_fingerprint
from src.core.security import encrypt_secret
from src.models.orm import Integration, OAuthProvider, OAuthToken


async def create_personal_integration(
    e2e_client, headers, db_session, *, name: str, user_id: UUID
) -> UUID:
    created = e2e_client.post(
        "/api/integrations",
        headers=headers,
        json={"name": name},
    )
    assert created.status_code == 201, created.text
    integration_id = UUID(created.json()["id"])
    integration = await db_session.get(Integration, integration_id)
    assert integration is not None
    integration.allow_personal_connections = True
    integration.connection_fields = []
    provider = OAuthProvider(
        provider_name=f"{name}-provider",
        oauth_flow_type="authorization_code",
        client_id="e2e-personal-client",
        encrypted_client_secret=encrypt_secret("e2e-personal-secret").encode(),
        authorization_url="https://personal.example.test/authorize",
        token_url="https://personal.example.test/token",
        scopes=["tickets.read"],
        integration_id=integration_id,
    )
    db_session.add(provider)
    await db_session.flush()
    fingerprint = destination_fingerprint(
        provider.authorization_url,
        provider.token_url,
        provider.client_id,
        "",
        *provider.scopes,
    )
    db_session.add(
        OAuthToken(
            provider_id=provider.id,
            organization_id=None,
            user_id=user_id,
            encrypted_access_token=encrypt_secret("personal-access-token").encode(),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            scopes=provider.scopes,
            status="completed",
            personal_destination=fingerprint,
            personal_field_values={},
        )
    )
    await db_session.commit()
    return integration_id
