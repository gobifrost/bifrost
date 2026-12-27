"""App and Form embed secrets are stored and changed the same way."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.core.security import decrypt_secret
from src.models.contracts.applications import EmbedSecretCreate, EmbedSecretUpdate
from src.models.orm.app_embed_secrets import AppEmbedSecret
from src.models.orm.form_embed_secrets import FormEmbedSecret
from src.services.embed_secrets import change_embed_secret, store_embed_secret


def _app_secret(**fields):
    return AppEmbedSecret(application_id=uuid4(), created_by=uuid4(), **fields)


def _form_secret(**fields):
    return FormEmbedSecret(form_id=uuid4(), created_by=uuid4(), **fields)


def _db():
    """A session whose refresh loads the defaults the database would fill in."""

    async def refresh(record):
        record.id = record.id or uuid4()
        record.is_active = True if record.is_active is None else record.is_active
        record.created_at = record.created_at or datetime.now(timezone.utc)

    return MagicMock(commit=AsyncMock(), refresh=AsyncMock(side_effect=refresh))


@pytest.mark.parametrize("new_record", [_app_secret, _form_secret])
@pytest.mark.parametrize("supplied", ["shared-with-halo", None])
async def test_stored_secret_is_encrypted_and_returned_once(new_record, supplied):
    db, record = _db(), new_record()

    created = await store_embed_secret(
        db, record, EmbedSecretCreate(name="Halo", secret=supplied, signed_field="agent_id")
    )

    db.add.assert_called_once_with(record)
    db.commit.assert_awaited_once()
    if supplied is not None:
        assert created.raw_secret == supplied
    assert len(created.raw_secret) >= 16
    assert created.raw_secret not in record.secret_encrypted
    assert decrypt_secret(record.secret_encrypted) == created.raw_secret
    assert (created.id, created.name, created.is_active, created.signed_field) == (
        str(record.id), "Halo", True, "agent_id",
    )


@pytest.mark.parametrize("new_record", [_app_secret, _form_secret])
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"is_active": False}, ("Halo", False, "agent_id")),
        ({"name": "Halo Production"}, ("Halo Production", True, "agent_id")),
        ({"signed_field": None}, ("Halo", True, None)),
    ],
)
async def test_change_applies_only_the_fields_that_were_sent(new_record, body, expected):
    db = _db()
    record = new_record(
        id=uuid4(), name="Halo", is_active=True, signed_field="agent_id",
        secret_encrypted="sealed", created_at=datetime.now(timezone.utc),
    )

    changed = await change_embed_secret(db, record, EmbedSecretUpdate.model_validate(body))

    db.commit.assert_awaited_once()
    assert (changed.name, changed.is_active, changed.signed_field) == expected
    assert record.secret_encrypted == "sealed"
