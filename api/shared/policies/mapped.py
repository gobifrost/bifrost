"""Types shared by policy evaluation and native document-column compilation."""

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

TIMESTAMP_FIELDS = frozenset({"created_at", "updated_at"})
UUID_FIELDS = frozenset({"table_id"})
STRING_FIELDS = frozenset({"id", "created_by", "updated_by"})
MAPPED_ROW_FIELDS = TIMESTAMP_FIELDS | UUID_FIELDS | STRING_FIELDS


def mapped_field(node: Any) -> str | None:
    if isinstance(node, dict) and set(node) == {"row"} and node["row"] in MAPPED_ROW_FIELDS:
        return node["row"]
    return None


def field_family(field: str) -> str:
    if field in TIMESTAMP_FIELDS:
        return "timestamp"
    if field in UUID_FIELDS:
        return "uuid"
    return "string"


def normalize_mapped(field: str, value: Any) -> Any:
    """Return a typed value, or None for null and incompatible operands.

    Timestamp strings require an explicit UTC offset; naive values do not
    identify an instant independently of the database session timezone.
    """
    if value is None:
        return None
    family = field_family(field)
    if family == "timestamp":
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            return None
        try:
            return value.astimezone(timezone.utc)
        except OverflowError:
            return None
    if family == "uuid":
        try:
            return UUID(str(value)) if isinstance(value, (str, UUID)) else None
        except ValueError:
            return None
    return str(value) if isinstance(value, (str, UUID)) else None
