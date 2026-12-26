"""Encode workflow results for durable storage and delivery."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Self

from shared.jsonb_text import unstorable_jsonb_character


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
RESULT_PYTHON_TYPE_KEY = "_result_python_type"


class SerializationError(ValueError):
    """A workflow result cannot be encoded or stored."""

    @classmethod
    def from_json_error(cls, exc: Exception, *, subject: str = "Workflow result") -> Self:
        reason = "could not be encoded as JSON"
        if isinstance(exc, RecursionError):
            reason = "contains a circular reference or is nested too deeply"
        elif isinstance(exc, ValueError) and exc.args and isinstance(exc.args[0], str):
            if exc.args[0] == "Circular reference detected":
                reason = "contains a circular reference"
            elif exc.args[0].startswith("Out of range float values are not JSON compliant"):
                reason = "contains a non-finite number"
        # A user-defined __str__ can raise with arbitrary result data.
        return cls(f"SerializationError: {subject} {reason}.")


@dataclass(frozen=True)
class EncodedWorkflowResult:
    """A result encoded once, for every place it is written to."""

    json_text: str
    # PostgreSQL refuses an unstorable escape even under a key that a later
    # duplicate overwrites, so the column gets the text without duplicates.
    jsonb_text: str
    python_type: str

    @cached_property
    def value(self) -> Any:
        """The result as a reader of the stored JSON gets it, decoded on demand."""
        return json.loads(self.jsonb_text)


def encode_workflow_result(
    value: Any, *, subject: str = "Workflow result", render: Callable[[Any], str] = str
) -> EncodedWorkflowResult:
    try:
        encoded = json.dumps(value, default=render, allow_nan=False)
    except Exception as exc:
        raise SerializationError.from_json_error(exc, subject=subject) from None

    stored = encoded
    # Decode only when a suspect escape could survive last-wins normalization
    # of duplicate JSON keys.
    if (r"\u0000" in encoded or r"\ud" in encoded) and _UNSTORABLE_ESCAPE.search(encoded):
        normalized = json.loads(encoded)
        if reason := unstorable_jsonb_character(normalized):
            raise SerializationError(f"SerializationError: {subject} contains {reason}.")
        stored = json.dumps(normalized)
    return EncodedWorkflowResult(encoded, stored, type(value).__name__)
