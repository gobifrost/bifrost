"""Portable, non-secret connection fields shared by OAuth and MCP."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated
from urllib.parse import quote, urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

FieldKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
FieldValue = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
FieldValues = dict[FieldKey, FieldValue]
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class ConnectionField(BaseModel):
    """One value referenced by a connection's URL or OAuth scope."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    key: FieldKey
    label: str = Field(min_length=1, max_length=128)
    managed: bool = True
    source_integration: str | None = Field(default=None, min_length=1, max_length=255)


class ConnectionFieldSource(BaseModel):
    """Non-sensitive provenance for one resolved connection field.

    This deliberately omits the resolved value. Administrative connection
    inspection may show where a field was supplied without disclosing a
    person-specific value or a value from another connection.
    """

    key: str
    label: str
    managed: bool
    source: str



def _unique_fields(fields: list[ConnectionField]) -> list[ConnectionField]:
    if len({field.key for field in fields}) != len(fields):
        raise ValueError("Connection field keys must be unique")
    return fields


ConnectionFields = Annotated[list[ConnectionField], Field(max_length=32), AfterValidator(_unique_fields)]


def render_scope(template: str, values: dict[str, str]) -> str:
    """Substitute only a single URL component per field, including in resource scopes."""
    def replace(match: re.Match[str]) -> str:
        key = match[1]
        value = values.get(key, "").strip()
        if not value or value in {".", ".."} or any(c in value for c in "/\\%"):
            raise ValueError(f"Missing or invalid connection field: {key}")
        return quote(value, safe="")

    result = _PLACEHOLDER.sub(replace, template)
    if "{" in result or "}" in result:
        raise ValueError("Malformed connection field placeholder")
    return result


def render_url(template: str, values: dict[str, str]) -> str:
    """The template author fixes the destination. Substitution is limited to path and query."""
    parsed = urlsplit(template)
    if not parsed.hostname or parsed.scheme not in {"http", "https"} or parsed.username is not None:
        raise ValueError("A connection URL must have an HTTP(S) destination")
    if any(c in parsed.netloc for c in "{}\\") or parsed.fragment:
        raise ValueError("Only the URL path and query may contain connection fields")
    return render_scope(template, values)


def destination_fingerprint(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()
