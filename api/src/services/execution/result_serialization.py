"""Check that a child result can be persisted as JSONB."""

import json
import math
import re
from typing import Any

# An even number of preceding backslashes leaves the NUL escape active.
_JSON_NUL_ESCAPE = re.compile(r"(?<!\\)(?:\\\\)*\\u0000")


class SerializationError(ValueError):
    """A workflow result cannot be stored."""


def _reject_non_finite_keys(value: Any, visited: set[int]) -> None:
    if not isinstance(value, (dict, list, tuple)) or id(value) in visited:
        return
    visited.add(id(value))
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, float) and not math.isfinite(key):
                raise SerializationError(
                    "SerializationError: Workflow result contains a non-finite dictionary key."
                )
            _reject_non_finite_keys(item, visited)
    else:
        for item in value:
            _reject_non_finite_keys(item, visited)


def validate_workflow_result(value: Any) -> None:
    """Validate the persisted representation while preserving the result in transit."""
    try:
        # Detect non-finite keys before JSON turns them into strings.
        _reject_non_finite_keys(value, set())
        # Match the repository's round trip, including last-wins JSON keys.
        normalized = json.loads(json.dumps(value, default=str))
    except SerializationError:
        raise
    except RecursionError:
        raise SerializationError("SerializationError: Workflow result is nested too deeply.") from None
    except Exception as exc:
        if isinstance(exc, ValueError) and exc.args == ("Circular reference detected",):
            raise SerializationError("SerializationError: Workflow result contains a circular reference.") from None
        # A user-defined __str__ can raise with arbitrary result content.
        raise SerializationError("SerializationError: Workflow result could not be encoded as JSON.") from None

    try:
        encoded = json.dumps(normalized, allow_nan=False)
    except ValueError:
        raise SerializationError("SerializationError: Workflow result contains a non-finite number.") from None
    if _JSON_NUL_ESCAPE.search(encoded):
        raise SerializationError("SerializationError: Workflow result contains a NUL character.")
