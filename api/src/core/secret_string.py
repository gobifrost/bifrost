"""
SecretString: a str subclass that masks itself in display/logging contexts.

Used for config values of type SECRET. Works transparently as a string
for HTTP headers, f-strings, concatenation, etc. Only masks in:
- repr() / str() / print() — display and logging
- % formatting — logging.info("key=%s", secret)

Note: json.dumps bypasses __str__ for str subclasses (uses C-level buffer).
Secret protection in JSON serialization is handled by:
- redact_secrets() — deep scrub before persistence
- remove_circular_refs() in engine.py — converts SecretString to [REDACTED]
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

REDACTED = "[REDACTED]"
_MIN_SECRET_LENGTH = 4


class SecretString(str):
    """A string that masks itself in repr/logging but works normally as a value."""

    def __repr__(self) -> str:
        return f"'{REDACTED}'"

    def __str__(self) -> str:
        return REDACTED

    def __format__(self, format_spec: str) -> str:
        return super().__str__().__format__(format_spec)

    def get_secret_value(self) -> str:
        """Get the actual secret value."""
        return super().__str__()


def redact_secrets(obj: Any, secret_values: set[str]) -> Any:
    """
    Deep-walk a JSON-serializable object, replacing secret substrings with [REDACTED].

    Args:
        obj: Any JSON-serializable object (dict, list, str, int, etc.)
        secret_values: Set of plaintext secret values to redact.
                       Secrets shorter than 4 characters are skipped.

    Returns:
        A new object with all secret substrings replaced. Original is not mutated.
    """
    # Filter out short secrets to avoid false positives
    effective_secrets = tuple(s for s in secret_values if len(s) >= _MIN_SECRET_LENGTH)

    if not effective_secrets:
        return obj

    return _redact_recursive(obj, effective_secrets)


def redact_stream_text(text: str, secret_values: set[str]) -> str:
    """Scrub plain text and the escaped representations printed by containers."""
    spellings = {
        escaped
        for secret in secret_values
        for escaped in (
            json.dumps(secret)[1:-1],
            json.dumps(secret, ensure_ascii=False)[1:-1],
            repr(secret)[1:-1],
        )
    }
    return _redact_text(
        text, tuple(secret for secret in secret_values | spellings if len(secret) >= _MIN_SECRET_LENGTH),
    )


def _redact_text(value: str, secrets: tuple[str, ...]) -> str:
    # Locate matches in the original text so masking one never hides another.
    spans: list[tuple[int, int]] = []
    for secret in secrets:
        start = value.find(secret)
        while start != -1:
            end = start + len(secret)
            following = value.find(secret, start + 1)
            while following != -1 and following < end:
                end = following + len(secret)
                following = value.find(secret, following + 1)
            spans.append((start, end))
            start = following

    if not spans:
        return value

    spans.sort()
    active_start, active_end = spans[0]
    pieces = [value[:active_start], REDACTED]
    for start, end in spans[1:]:
        if start < active_end:
            active_end = max(active_end, end)
            continue
        pieces.extend((value[active_end:start], REDACTED))
        active_end = end
    pieces.append(value[active_end:])
    return "".join(pieces)


def _redact_recursive(obj: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(obj, SecretString):
        return REDACTED
    if isinstance(obj, str):
        return _redact_text(obj, secrets)
    if isinstance(obj, bytes):
        text = obj.decode("utf-8", errors="surrogateescape")
        return _redact_text(text, secrets).encode("utf-8", errors="surrogateescape")
    if isinstance(obj, dict):
        redacted = {}
        key_index = 0
        for key, value in obj.items():
            if isinstance(key, str) and _redact_recursive(key, secrets) != key:
                key_index += 1
                key = f"[REDACTED_KEY_{key_index}]"
                while key in obj:
                    key_index += 1
                    key = f"[REDACTED_KEY_{key_index}]"
            redacted[key] = _redact_recursive(value, secrets)
        return redacted
    if isinstance(obj, (list, tuple)):
        redacted = [_redact_recursive(item, secrets) for item in obj]
        return redacted if isinstance(obj, list) else tuple(redacted)
    if isinstance(obj, set):
        return {_redact_recursive(item, secrets) for item in obj}
    # Handle Pydantic models — convert to dict and recurse
    try:
        from pydantic import BaseModel
        if isinstance(obj, BaseModel):
            return _redact_recursive(obj.model_dump(), secrets)
    except ImportError as e:
        # Pydantic is a hard dep but guard for unusual envs (e.g. minimal CLI bundles)
        logger.debug(f"pydantic unavailable for redact recursion: {e}")
    # int, float, bool, None — pass through
    return obj
