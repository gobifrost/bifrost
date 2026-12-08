"""Encode workflow results for durable storage and delivery."""

import json
from dataclasses import dataclass
from typing import Any, Self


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

    # Search the encoded text in C first. On a match, inspect the decoded
    # strings so escaped backslashes and overwritten JSON keys are harmless.
    if r"\u0000" in encoded and _contains_nul(normalized):
        raise SerializationError("SerializationError: Workflow result contains a NUL character.")
    return EncodedWorkflowResult(encoded, normalized, type(value).__name__)


def _contains_nul(value: Any) -> bool:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str) and "\x00" in item:
            return True
        if isinstance(item, dict):
            if any("\x00" in key for key in item):
                return True
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return False
