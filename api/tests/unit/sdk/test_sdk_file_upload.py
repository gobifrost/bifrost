"""Public upload transport and metadata contracts."""

import hashlib
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from bifrost import files

file_sdk = importlib.import_module("bifrost.files")


@pytest.fixture
def storage(monkeypatch):
    requests = []
    payload = b""

    async def put(request):
        nonlocal payload
        requests.append(request)
        payload = await request.aread()
        return httpx.Response(201)

    make_client = httpx.AsyncClient
    monkeypatch.setattr(
        file_sdk.httpx, "AsyncClient",
        lambda **options: make_client(transport=httpx.MockTransport(put), **options),
    )
    engine_request = AsyncMock(side_effect=[
        httpx.Response(200, json={
            "url": "/s3/object?signature=test",
            "headers": {"x-ms-blob-type": "BlockBlob", "content-type": "application/pdf"},
        }),
        httpx.Response(204),
    ])
    monkeypatch.setattr(file_sdk, "get_client", lambda: SimpleNamespace(
        api_url="https://platform.test", engine_request=engine_request
    ))
    return SimpleNamespace(requests=requests, payload=lambda: payload, engine=engine_request)


async def stream(*chunks):
    for chunk in chunks:
        yield chunk


@pytest.mark.asyncio
async def test_stream_upload_passes_provider_headers_and_finalizes_metadata(storage, monkeypatch):
    solution = "docs"
    monkeypatch.setattr(file_sdk, "_solution_query", lambda: f"?solution={solution}")

    async def source():
        nonlocal solution
        solution = "different"
        yield b"AA"
        yield b""
        yield b"BBB"

    result = await files.upload("report.pdf", source(), size=5)
    request, = storage.requests
    assert str(request.url) == "https://platform.test/s3/object?signature=test"
    assert request.headers["x-ms-blob-type"] == "BlockBlob"
    assert request.headers["content-type"] == "application/pdf"
    assert request.headers["content-length"] == "5"
    assert "authorization" not in request.headers
    assert "transfer-encoding" not in request.headers
    assert storage.payload() == b"AABBB"
    assert result == {
        "path": "report.pdf", "size_bytes": 5, "content_type": "application/pdf",
        "sha256": hashlib.sha256(b"AABBB").hexdigest(),
    }
    signed, completed = storage.engine.await_args_list
    assert signed.args == ("POST", "/api/files/signed-url?solution=docs")
    assert completed.args == ("POST", "/api/files/complete-upload")
    assert completed.kwargs["params"] == "solution=docs"
    assert completed.kwargs["json"] == {**result, "location": "workspace", "scope": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"", b"sample"])
async def test_bytes_upload_infers_size(storage, body):
    result = await files.upload("data.bin", body)
    assert result["size_bytes"] == len(body)
    assert storage.payload() == body


@pytest.mark.asyncio
@pytest.mark.parametrize(("chunks", "size", "digest", "message"), [
    ((b"AA",), 3, None, "before the expected byte count"),
    ((b"AA", b"B"), 2, None, "exceeded the expected byte count"),
    ((b"AA",), 2, "0" * 64, "expected SHA-256"),
])
async def test_invalid_stream_does_not_finalize(storage, chunks, size, digest, message):
    with pytest.raises(ValueError, match=message):
        await files.upload("data.bin", stream(*chunks), size=size, sha256=digest)
    storage.engine.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_only_upload_forwards_signed_condition(storage):
    storage.engine.side_effect = [
        httpx.Response(200, json={"url": "/s3/new", "headers": {"If-None-Match": "*"}}),
        httpx.Response(204),
    ]
    await files.upload("new", b"contents", create_only=True)
    assert storage.engine.await_args_list[0].kwargs["json"]["create_only"] is True
    assert storage.requests[0].headers["If-None-Match"] == "*"
