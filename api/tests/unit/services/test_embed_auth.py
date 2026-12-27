"""Unit tests for HMAC embed verification."""

import base64
import hashlib
import hmac as hmac_module

from src.services.embed_auth import (
    compute_embed_hmac,
    compute_signed_field_hmac,
    verified_embed_context,
)


def _base64_hmac(value: str, secret: str) -> str:
    digest = hmac_module.new(secret.encode(), value.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


class TestComputeEmbedHmac:
    def test_unescaped_payload_keeps_its_existing_digest(self):
        """Signers whose fields contain no delimiters see no change."""
        assert (
            compute_embed_hmac({"agent_id": "42", "name": "Bob"}, "example-secret")
            == "31aa5b62ae3966268751d609e7f7aa6bb9d6bdeea6bbe5725c6ae33d7d77d1a0"
        )

    def test_equals_sign_in_value_is_unchanged(self):
        assert (
            compute_embed_hmac({"agent_id": "42", "redirect": "a=b"}, "example-secret")
            == "19f442d316aaac3ad4a9b1511614c719622a7f324fc58497a794abcd7f5c743f"
        )

    def test_params_are_sorted_by_key(self):
        result = compute_embed_hmac({"ticket_id": "1001", "agent_id": "42"}, "my-secret")
        expected = hmac_module.new(
            b"my-secret", b"agent_id=42&ticket_id=1001", hashlib.sha256
        ).hexdigest()
        assert result == expected

    def test_empty_params(self):
        expected = hmac_module.new(b"my-secret", b"", hashlib.sha256).hexdigest()
        assert compute_embed_hmac({}, "my-secret") == expected

    def test_ampersand_in_value_cannot_forge_a_separate_field(self):
        secret = "example-secret"
        assert compute_embed_hmac({"name": "x&tier=gold"}, secret) != compute_embed_hmac(
            {"name": "x", "tier": "gold"}, secret
        )

    def test_escaping_rule(self):
        result = compute_embed_hmac({"a=b%": "c&d%e=f"}, "my-secret")
        expected = hmac_module.new(
            b"my-secret", b"a%3Db%25=c%26d%25e=f", hashlib.sha256
        ).hexdigest()
        assert result == expected

    def test_signed_field_hmac_is_base64_of_raw_value(self):
        assert compute_signed_field_hmac("42", "s") == _base64_hmac("42", "s")


class TestAllFields:
    def test_valid_signature_returns_every_field(self):
        secret = "test-secret"
        params = {"agent_id": "42", "ticket_id": "1001"}
        signed = {**params, "hmac": compute_embed_hmac(params, secret)}
        assert verified_embed_context(signed, secret, None) == params

    def test_invalid_signature(self):
        params = {"agent_id": "42", "hmac": "invalid-garbage"}
        assert verified_embed_context(params, "test-secret", None) is None

    def test_non_ascii_signature_is_rejected(self):
        params = {"agent_id": "42", "hmac": "é"}
        assert verified_embed_context(params, "test-secret", None) is None

    def test_tampered_field(self):
        secret = "test-secret"
        valid = compute_embed_hmac({"agent_id": "42"}, secret)
        assert verified_embed_context({"agent_id": "99", "hmac": valid}, secret, None) is None

    def test_split_field_does_not_verify_with_joined_signature(self):
        secret = "test-secret"
        valid = compute_embed_hmac({"name": "x&tier=gold"}, secret)
        forged = {"name": "x", "tier": "gold", "hmac": valid}
        assert verified_embed_context(forged, secret, None) is None

    def test_missing_signature(self):
        assert verified_embed_context({"agent_id": "42"}, "test-secret", None) is None

    def test_one_field_signature_rejected(self):
        secret = "shared"
        params = {"agent_id": "42", "hmac": _base64_hmac("42", secret)}
        assert verified_embed_context(params, secret, None) is None


class TestOneField:
    def test_agent_id_signature_promotes_only_that_field(self):
        secret = "halo-shared"
        params = {
            "agent_id": "42",
            "customer": "Fabrikam",
            "hmac": _base64_hmac("42", secret),
        }
        assert verified_embed_context(params, secret, "agent_id") == {"agent_id": "42"}

    def test_any_named_field(self):
        secret = "shared"
        params = {"ticket_id": "1001", "agent_id": "7", "hmac": _base64_hmac("1001", secret)}
        assert verified_embed_context(params, secret, "ticket_id") == {"ticket_id": "1001"}

    def test_tampered_field(self):
        secret = "halo-shared"
        params = {"agent_id": "99", "hmac": _base64_hmac("42", secret)}
        assert verified_embed_context(params, secret, "agent_id") is None

    def test_signature_over_another_field_rejected(self):
        secret = "shared"
        params = {"agent_id": "42", "ticket_id": "1001", "hmac": _base64_hmac("42", secret)}
        assert verified_embed_context(params, secret, "ticket_id") is None

    def test_missing_field(self):
        assert verified_embed_context({"hmac": "anything"}, "s", "agent_id") is None

    def test_missing_signature(self):
        assert verified_embed_context({"agent_id": "42"}, "s", "agent_id") is None

    def test_all_fields_signature_rejected(self):
        secret = "shared"
        params = {"agent_id": "42"}
        signed = {**params, "hmac": compute_embed_hmac(params, secret)}
        assert verified_embed_context(signed, secret, "agent_id") is None
