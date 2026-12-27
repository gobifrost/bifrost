"""Lazy SDK proxies for calling exports from installed Solutions.

The proxies contain only an address. They never discover an installation or
load Solution code during import/bind; the platform authorizes and resolves
the target when a proxied function is awaited.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
from typing import Any

from ._context import register_secret
from .secret_string import SecretString

_MAX_FRAME_BYTES = 16 * 1024 * 1024
_invocation_socket_path: str | None = None


def _install_invocation_socket(path: str) -> None:
    """Install the trusted private launcher socket for this child process."""
    if not isinstance(path, str) or not path:
        raise ValueError("Solution invocation socket path must be a non-empty string")
    global _invocation_socket_path
    _invocation_socket_path = path


def _register_wrapped_secrets(value: Any, seen: set[int] | None = None) -> None:
    """Register explicit wrappers without inspecting ordinary strings."""
    if isinstance(value, SecretString):
        register_secret(value.get_secret_value())
        return
    if not isinstance(value, (dict, list, tuple, set)):
        return
    seen = seen if seen is not None else set()
    value_id = id(value)
    if value_id in seen:
        return
    seen.add(value_id)
    values = value.values() if isinstance(value, dict) else value
    for item in values:
        _register_wrapped_secrets(item, seen)


async def _invoke(payload: dict[str, Any]) -> Any:
    """Invoke one export through the launcher-owned Unix socket."""
    path = _invocation_socket_path
    if path is None:
        raise RuntimeError("Solution invocation runtime is unavailable")

    try:
        body = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise TypeError("Solution invocation arguments must be JSON serializable") from exc
    if len(body) > _MAX_FRAME_BYTES:
        raise ValueError("Solution invocation request exceeds 16 MiB")

    try:
        reader, writer = await asyncio.open_unix_connection(path)
    except OSError as exc:
        raise RuntimeError("Solution invocation runtime is unavailable") from exc

    try:
        writer.write(len(body).to_bytes(4, "big") + body)
        await writer.drain()
        response_size = int.from_bytes(await reader.readexactly(4), "big")
        if response_size > _MAX_FRAME_BYTES:
            raise RuntimeError("Solution invocation response exceeds 16 MiB")
        response = json.loads((await reader.readexactly(response_size)).decode("utf-8"))
    except (asyncio.IncompleteReadError, ConnectionError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Solution invocation runtime returned an invalid response") from exc
    finally:
        writer.close()
        await writer.wait_closed()

    if not isinstance(response, dict) or not isinstance(response.get("success"), bool):
        raise RuntimeError("Solution invocation runtime returned an invalid response")
    if response["success"]:
        if "result" not in response:
            raise RuntimeError("Solution invocation runtime returned an invalid response")
        return response["result"]

    error = response.get("error")
    if not isinstance(error, str) or not error:
        error = "Solution invocation failed"
    raise RuntimeError(error)


@dataclass(frozen=True, slots=True)
class _SolutionTarget:
    """One server-resolved Solution address, represented without I/O."""

    slug: str | None = None
    module_name: str | None = None
    installation_id: str | None = None

    def __post_init__(self) -> None:
        if (self.slug is None) == (self.module_name is None):
            raise ValueError("a Solution target requires exactly one of slug or module_name")

    def payload(self) -> dict[str, str]:
        if self.slug is not None:
            target = {"slug": self.slug}
        else:
            assert self.module_name is not None
            target = {"module_name": self.module_name}
        if self.installation_id is not None:
            target["installation_id"] = self.installation_id
        return target


class _SolutionFunctionProxy:
    """Awaitable address of one exported function."""

    def __init__(self, target: _SolutionTarget, module: str, function: str) -> None:
        self._target = target
        self._module = module
        self._function = function

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        _register_wrapped_secrets(args)
        _register_wrapped_secrets(kwargs)
        payload: dict[str, Any] = {
            **self._target.payload(),
            "module": self._module,
            "function": self._function,
            "args": list(args),
            "kwargs": dict(kwargs),
        }
        return await _invoke(payload)


class SolutionModuleProxy:
    """Addressable exports from one module in an installed Solution."""

    def __init__(
        self,
        module: str,
        *,
        slug: str | None = None,
        module_name: str | None = None,
        installation_id: str | None = None,
    ) -> None:
        self._target = _SolutionTarget(
            slug=slug,
            module_name=module_name,
            installation_id=installation_id,
        )
        self._module = _require_identifier(module, "module")

    def __getattr__(self, function: str) -> _SolutionFunctionProxy:
        if function.startswith("_"):
            raise AttributeError(function)
        return _SolutionFunctionProxy(self._target, self._module, _require_identifier(function, "function"))


class BoundSolution:
    """A lazily bound Solution installation."""

    def __init__(self, slug: str, installation_id: str | None = None) -> None:
        self.slug = _require_slug(slug)
        self.installation_id = installation_id

    def __getattr__(self, module: str) -> SolutionModuleProxy:
        if module.startswith("_"):
            raise AttributeError(module)
        return SolutionModuleProxy(module, slug=self.slug, installation_id=self.installation_id)


def _require_slug(value: str) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError("Solution slug must be a non-empty string")
    return value


def _require_identifier(value: str, kind: str) -> str:
    if not isinstance(value, str) or not value or value.startswith("_"):
        raise AttributeError(f"Solution {kind} must be a public non-empty identifier")
    return value


class solutions:
    """Bind an installed Solution for lazy exported-function invocation."""

    @staticmethod
    async def bind(slug: str, *, installation_id: str | None = None) -> BoundSolution:
        """Return a lazy proxy for ``slug`` without making an HTTP request."""
        if installation_id is not None and not isinstance(installation_id, str):
            raise TypeError("installation_id must be a string when provided")
        return BoundSolution(slug, installation_id=installation_id)


__all__ = ["BoundSolution", "SecretString", "SolutionModuleProxy", "solutions"]
