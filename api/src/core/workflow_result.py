"""Encode workflow results for durable storage and delivery."""

import json
import re
from dataclasses import dataclass
from typing import Any, Self


_HIGH_SURROGATE = r"ud[89ab][0-9a-f]{2}"
_LOW_SURROGATE = r"ud[c-f][0-9a-f]{2}"
_UNSTORABLE_ESCAPE = re.compile(
    rf"""
    \\ (?<!\\\\) (?:\\\\)*+  # Start at the first backslash and skip pairs.
    (?:
        u0000
        | {_HIGH_SURROGATE} (?!\\{_LOW_SURROGATE})
        | (?<!\\{_HIGH_SURROGATE}\\) {_LOW_SURROGATE}
        | \\{_HIGH_SURROGATE}\\{_LOW_SURROGATE}  # Escaped high, unpaired low.
    )
    """,
    re.VERBOSE,
)
_UNSTORABLE_CHARACTER = re.compile(r"[\x00\ud800-\udfff]")


class SerializationError(ValueError):
    """A workflow result cannot be encoded or stored."""

    @classmethod
    def from_json_error(cls, exc: Exception) -> Self:
        reason = "could not be encoded as JSON"
        if isinstance(exc, RecursionError):
            reason = "contains a circular reference or is nested too deeply"
        elif isinstance(exc, ValueError) and exc.args and isinstance(exc.args[0], str):
            if exc.args[0] == "Circular reference detected":
                reason = "contains a circular reference"
            elif exc.args[0].startswith("Out of range float values are not JSON compliant"):
                reason = "contains a non-finite number"
        # A user-defined __str__ can raise with arbitrary result data.
        return cls(f"SerializationError: Workflow result {reason}.")


@dataclass(frozen=True)
class EncodedWorkflowResult:
    json_text: str
    value: Any
    python_type: str


def encode_workflow_result(value: Any) -> EncodedWorkflowResult:
    try:
        encoded = json.dumps(value, default=str, allow_nan=False)
        normalized = json.loads(encoded)
    except Exception as exc:
        raise SerializationError.from_json_error(exc) from None

    # Inspect the decoded value only when a suspect escape could survive
    # last-wins normalization of duplicate JSON keys.
    if (
        (r"\u0000" in encoded or r"\ud" in encoded)
        and _UNSTORABLE_ESCAPE.search(encoded)
        and (reason := _unstorable_character(normalized))
    ):
        raise SerializationError(f"SerializationError: Workflow result contains {reason}.")
    return EncodedWorkflowResult(encoded, normalized, type(value).__name__)


def _unstorable_character(value: Any) -> str | None:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if match := _UNSTORABLE_CHARACTER.search(item):
                return "a NUL character" if match[0] == "\x00" else "an unpaired Unicode surrogate"
        elif isinstance(item, dict):
            pending.extend(item)
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return None
