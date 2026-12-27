"""Reject JSON strings PostgreSQL cannot represent in JSONB."""

import re
from typing import Any


_UNSTORABLE_CHARACTER = re.compile(
    r"[\x00]|[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]"
)


class UnstorableJsonText(ValueError):
    """JSON text contains a character PostgreSQL cannot store."""


def unstorable_jsonb_character(value: Any) -> str | None:
    """Inspect JSON keys and values without re-encoding an entire payload."""
    pending = [value]
    visited: set[int] = set()
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if match := _UNSTORABLE_CHARACTER.search(item):
                return "a NUL character" if match[0] == "\x00" else "an unpaired Unicode surrogate"
        elif isinstance(item, (dict, list, tuple)) and id(item) not in visited:
            visited.add(id(item))
            pending.extend(item)
            if isinstance(item, dict):
                pending.extend(item.values())
    return None


def validate_jsonb_text(value: Any, *, subject: str) -> None:
    if reason := unstorable_jsonb_character(value):
        raise UnstorableJsonText(f"{subject} contains {reason} and cannot be stored.")
