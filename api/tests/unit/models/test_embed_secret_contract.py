"""Contract tests for embed secret signed-field input and output."""

from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from src.models.contracts.applications import (
    EmbedSecretCreate,
    EmbedSecretResponse,
    EmbedSecretUpdate,
)


def test_create_defaults_to_all_fields():
    assert EmbedSecretCreate(name="n").signed_field is None


def test_create_accepts_a_field_name():
    assert EmbedSecretCreate(name="n", signed_field="ticket_id").signed_field == "ticket_id"


@pytest.mark.parametrize("value", ["", " agent_id", "agent_id ", "hmac", "x" * 256])
def test_create_rejects_invalid_field_names(value):
    with pytest.raises(ValidationError):
        EmbedSecretCreate(name="n", signed_field=value)


@pytest.mark.parametrize(
    ("scheme", "expected"), [("shopify", None), ("halopsa", "agent_id")]
)
def test_legacy_scheme_maps_to_signed_field(scheme, expected):
    assert EmbedSecretCreate(name="n", hmac_scheme=scheme).signed_field == expected


def test_legacy_scheme_agreeing_with_signed_field_is_accepted():
    body = EmbedSecretCreate(name="n", hmac_scheme="halopsa", signed_field="agent_id")
    assert body.signed_field == "agent_id"


@pytest.mark.parametrize(
    ("scheme", "signed_field"),
    [("halopsa", "ticket_id"), ("halopsa", None), ("shopify", "agent_id")],
)
def test_conflicting_legacy_scheme_is_rejected(scheme, signed_field):
    with pytest.raises(ValidationError, match="conflicts"):
        EmbedSecretCreate(name="n", hmac_scheme=scheme, signed_field=signed_field)


def test_update_leaves_signing_unchanged_when_omitted():
    assert "signed_field" not in EmbedSecretUpdate(name="n").model_fields_set


def test_update_explicit_null_selects_all_fields():
    body = EmbedSecretUpdate.model_validate({"signed_field": None})
    assert "signed_field" in body.model_fields_set
    assert body.signed_field is None


def test_update_legacy_scheme_sets_signed_field():
    body = EmbedSecretUpdate.model_validate({"hmac_scheme": "halopsa"})
    assert "signed_field" in body.model_fields_set
    assert body.signed_field == "agent_id"


@pytest.mark.parametrize(
    ("signed_field", "scheme"), [(None, "shopify"), ("agent_id", "halopsa"), ("ticket_id", "halopsa")]
)
def test_response_derives_legacy_scheme(signed_field, scheme):
    response = EmbedSecretResponse(
        id="1",
        name="n",
        is_active=True,
        signed_field=signed_field,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    dumped = response.model_dump()
    assert dumped["signed_field"] == signed_field
    assert dumped["hmac_scheme"] == scheme
