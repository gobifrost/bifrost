"""Storage shared by the App and Form embed-secret routers.

Nothing here authorizes. Each router checks its own permissions and loads the
row within its owning App or Form before calling in.
"""

import secrets

from sqlalchemy.ext.asyncio import AsyncSession

from src.core.security import encrypt_secret
from src.models.contracts.applications import (
    EmbedSecretCreate,
    EmbedSecretCreatedResponse,
    EmbedSecretResponse,
    EmbedSecretUpdate,
)
from src.models.orm.app_embed_secrets import AppEmbedSecret
from src.models.orm.form_embed_secrets import FormEmbedSecret

EmbedSecret = AppEmbedSecret | FormEmbedSecret


def describe_embed_secret(record: EmbedSecret) -> EmbedSecretResponse:
    """Metadata only; the stored secret is never part of it."""
    return EmbedSecretResponse(
        id=str(record.id),
        name=record.name,
        is_active=record.is_active,
        signed_field=record.signed_field,
        created_at=record.created_at,
    )


async def store_embed_secret(
    db: AsyncSession, record: EmbedSecret, body: EmbedSecretCreate
) -> EmbedSecretCreatedResponse:
    """Save a new ``record`` and return its raw secret, the only time it is shown.

    The caller sets the owner and creator on ``record``.
    """
    raw_secret = body.secret or secrets.token_urlsafe(32)
    record.name = body.name
    record.secret_encrypted = encrypt_secret(raw_secret)
    record.signed_field = body.signed_field
    db.add(record)
    await db.commit()
    await db.refresh(record)

    return EmbedSecretCreatedResponse(
        id=str(record.id),
        name=record.name,
        is_active=record.is_active,
        signed_field=record.signed_field,
        created_at=record.created_at,
        raw_secret=raw_secret,
    )


async def change_embed_secret(
    db: AsyncSession, record: EmbedSecret, body: EmbedSecretUpdate
) -> EmbedSecretResponse:
    """Apply the fields ``body`` sets; an explicit null ``signed_field`` clears it."""
    if body.is_active is not None:
        record.is_active = body.is_active
    if body.name is not None:
        record.name = body.name
    if "signed_field" in body.model_fields_set:
        record.signed_field = body.signed_field

    await db.commit()
    await db.refresh(record)
    return describe_embed_secret(record)
