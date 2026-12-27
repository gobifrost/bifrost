"""HMAC verification for embedded app and form authentication.

Each stored secret names the query fields its signature covers with the
``signed_field`` column:

* ``None`` (All Fields) — hex-encoded HMAC-SHA256 over every query parameter
  except ``hmac``. Parameters are sorted by key and written as ``key=value``
  joined with ``&``. Before joining, ``%`` becomes ``%25`` and ``&`` becomes
  ``%26`` in keys and values, and ``=`` becomes ``%3D`` in keys, so a
  delimiter inside a value cannot be read as a separate field.
* a field name (One Field) — base64-encoded HMAC-SHA256 over the raw UTF-8
  value of that field only. Other query parameters are not covered by the
  signature and never enter the verified context.
"""

import base64
import hashlib
import hmac as hmac_module


def _escape_value(text: str) -> str:
    return text.replace("%", "%25").replace("&", "%26")


def _escape_key(text: str) -> str:
    return _escape_value(text).replace("=", "%3D")


def compute_embed_hmac(params: dict[str, str], secret: str) -> str:
    """Compute the All Fields signature over the given query parameters.

    Args:
        params: Query parameters (excluding the ``hmac`` key).
        secret: Shared secret.

    Returns:
        Hex-encoded HMAC-SHA256 digest.
    """
    message = "&".join(
        f"{_escape_key(key)}={_escape_value(value)}"
        for key, value in sorted(params.items())
    )
    return hmac_module.new(
        secret.encode(), message.encode(), hashlib.sha256
    ).hexdigest()


def compute_signed_field_hmac(value: str, secret: str) -> str:
    """Compute the One Field signature over a single field's raw value.

    Returns:
        Base64-encoded HMAC-SHA256 digest.
    """
    digest = hmac_module.new(secret.encode(), value.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def _digests_match(expected: str, received: str) -> bool:
    return hmac_module.compare_digest(expected.encode(), received.encode())


def verified_embed_context(
    query_params: dict[str, str], secret: str, signed_field: str | None
) -> dict[str, str] | None:
    """Verify an embed signature and return only the fields it covers.

    With ``signed_field=None`` the signature covers every query field except
    ``hmac``. With a field name it covers only that field; additional query
    fields remain untrusted and therefore cannot enter an embed context.

    Returns:
        The signature-covered query fields, or ``None`` when verification fails.
    """
    received_hmac = query_params.get("hmac")
    if not received_hmac:
        return None

    if signed_field is None:
        signed = {key: value for key, value in query_params.items() if key != "hmac"}
        expected = compute_embed_hmac(signed, secret)
        return signed if _digests_match(expected, received_hmac) else None

    value = query_params.get(signed_field)
    if not value:
        return None
    expected = compute_signed_field_hmac(value, secret)
    return {signed_field: value} if _digests_match(expected, received_hmac) else None
