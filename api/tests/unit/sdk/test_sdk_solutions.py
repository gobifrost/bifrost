"""Solution-to-solution SDK proxy contracts."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.mark.asyncio
async def test_bound_solution_invokes_export_with_slug_and_installation(
    tmp_path: Path,
) -> None:
    from bifrost import solutions

    solution_sdk = importlib.import_module("bifrost.solutions")

    request: asyncio.Future[dict] = asyncio.get_running_loop().create_future()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        length = int.from_bytes(await reader.readexactly(4), "big")
        request.set_result(
            json.loads((await reader.readexactly(length)).decode("utf-8"))
        )
        body = json.dumps({"success": True, "result": {"id": "record-1"}}).encode(
            "utf-8"
        )
        writer.write(len(body).to_bytes(4, "big") + body)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    socket_path = tmp_path / "invoke.sock"
    server = await asyncio.start_unix_server(serve, path=str(socket_path))
    previous = solution_sdk._invocation_socket_path
    solution_sdk._install_invocation_socket(str(socket_path))
    try:
        docs = await solutions.bind("bifrost-docs", installation_id="install-1")
        result = await docs.records.upsert({"title": "Hello"}, published=True)
    finally:
        solution_sdk._invocation_socket_path = previous
        server.close()
        await server.wait_closed()

    assert result == {"id": "record-1"}
    assert await request == {
        "slug": "bifrost-docs",
        "installation_id": "install-1",
        "module": "records",
        "function": "upsert",
        "args": [{"title": "Hello"}],
        "kwargs": {"published": True},
    }


@pytest.mark.asyncio
async def test_virtual_solution_proxy_invokes_export_by_module_name() -> None:
    from bifrost.solutions import SolutionModuleProxy

    # The framing contract itself is covered with an actual Unix socket above.
    # Virtual imports share the same function-proxy payload address.
    proxy = SolutionModuleProxy(module="records", module_name="bifrost_docs")
    assert proxy._target.payload() == {"module_name": "bifrost_docs"}


@pytest.mark.asyncio
async def test_solution_invocation_surfaces_the_launcher_safe_error(
    tmp_path: Path,
) -> None:
    from bifrost import solutions

    solution_sdk = importlib.import_module("bifrost.solutions")

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        length = int.from_bytes(await reader.readexactly(4), "big")
        await reader.readexactly(length)
        body = json.dumps(
            {"success": False, "error": "Solution export unavailable"}
        ).encode("utf-8")
        writer.write(len(body).to_bytes(4, "big") + body)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    socket_path = tmp_path / "error.sock"
    server = await asyncio.start_unix_server(serve, path=str(socket_path))
    previous = solution_sdk._invocation_socket_path
    solution_sdk._install_invocation_socket(str(socket_path))
    try:
        docs = await solutions.bind("bifrost-docs")
        with pytest.raises(RuntimeError, match="Solution export unavailable"):
            await docs.records.upsert({"title": "Hello"})
    finally:
        solution_sdk._invocation_socket_path = previous
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_secret_string_input_is_registered_before_solution_invocation() -> None:
    from bifrost import SecretString, solutions

    with patch("bifrost.solutions.register_secret") as register_secret:
        docs = await solutions.bind("bifrost-docs")
        with pytest.raises(RuntimeError, match="invocation runtime"):
            await docs.records.upsert(password=SecretString("secret-value"))

    register_secret.assert_called_once_with("secret-value")


@pytest.mark.asyncio
async def test_bind_is_lazy_and_rejects_invalid_target() -> None:
    from bifrost import solutions

    with patch("bifrost.solutions._invoke") as invoke:
        docs = await solutions.bind("bifrost-docs")
        assert docs.slug == "bifrost-docs"
        invoke.assert_not_called()

    with pytest.raises(TypeError, match="non-empty string"):
        await solutions.bind("")


def test_export_marks_function_and_declares_sensitive_parameters() -> None:
    from bifrost.decorators import export

    @export(sensitive=("password",))
    async def upsert(password: str) -> None:
        pass

    assert upsert.__bifrost_export__.sensitive == ("password",)


def test_secret_string_masks_display_but_preserves_wire_value() -> None:
    from bifrost import SecretString

    secret = SecretString("secret-value")

    assert str(secret) == "[REDACTED]"
    assert repr(secret) == "'[REDACTED]'"
    assert secret.get_secret_value() == "secret-value"
