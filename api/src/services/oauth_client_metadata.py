"""Bifrost public OAuth client identities and exact browser callback URLs."""
from uuid import UUID

from src.config import get_settings


def public_origin() -> str:
    return get_settings().public_url.rstrip("/")


def personal_callback_uri(integration_id: UUID) -> str:
    return f"{public_origin()}/oauth/personal/{integration_id}"


def integration_client_id(integration_id: UUID) -> str:
    return f"{public_origin()}/api/integrations/{integration_id}/personal/oauth/client-metadata.json"


def client_document(client_id: str, redirect_uri: str) -> dict[str, object]:
    return {
        "client_id": client_id,
        "client_name": "Bifrost",
        "client_uri": public_origin(),
        "redirect_uris": [redirect_uri],
        "token_endpoint_auth_method": "none",
        "response_types": ["code"],
        "grant_types": ["authorization_code", "refresh_token"],
    }
