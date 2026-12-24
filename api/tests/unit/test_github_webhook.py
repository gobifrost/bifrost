import asyncio
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request

from shared.github_git_app import GitHubWebhookDelivery
from src.services import github_webhook as webhook


@pytest.mark.asyncio
@pytest.mark.parametrize("length", [None, b"4", b"6"])
async def test_body_limit_applies_before_buffering_excess_chunks(monkeypatch, length):
    monkeypatch.setattr(webhook, "MAX_BODY_BYTES", 5)
    receive = AsyncMock(side_effect=[
        {"type": "http.request", "body": b"abc", "more_body": True},
        {"type": "http.request", "body": b"def", "more_body": True},
    ])
    headers = [(b"content-length", length)] if length else []
    with pytest.raises(HTTPException) as error:
        await webhook.read_body(Request({"type": "http", "headers": headers}, receive))
    assert error.value.status_code == 413
    assert receive.await_count == (0 if length == b"6" else 2)


@pytest.mark.asyncio
async def test_duplicate_dispatch_and_failure_recovery(monkeypatch):
    source = uuid4()
    delivery = GitHubWebhookDelivery(42, 7, 91, {source}, {})
    verify = AsyncMock(return_value=delivery)
    monkeypatch.setattr(webhook, "verify_github_webhook", verify)
    signature = b"sha256=" + uuid4().hex.encode() * 2
    started = asyncio.Event()
    finish = asyncio.Event()

    async def dispatch(*args, **kwargs):
        started.set()
        await finish.wait()

    handle = AsyncMock(side_effect=dispatch)
    monkeypatch.setattr(webhook, "handle_github_event", handle)

    async def send():
        headers = [(b"x-github-event", b"push"), (b"x-hub-signature-256", signature),
                   (b"x-github-delivery", str(uuid4()).encode())]
        request = Request({"type": "http", "headers": headers},
                          AsyncMock(return_value={"type": "http.request", "body": b"{}"}))
        await webhook.receive(request, AsyncMock())

    handle.side_effect = RuntimeError("dispatch failed")
    with pytest.raises(RuntimeError, match="dispatch failed"):
        await asyncio.wait_for(send(), timeout=3)
    handle.side_effect = dispatch
    first = asyncio.create_task(send())
    try:
        await asyncio.wait_for(started.wait(), timeout=3)
        await asyncio.wait_for(send(), timeout=3)
    finally:
        finish.set()
        await first
    await send()
    assert verify.await_count == 4
    assert handle.await_count == 2
    assert handle.await_args.kwargs["allowed_source_ids"] == {source}


@pytest.mark.asyncio
async def test_webhook_rate_limit_precedes_dispatch(monkeypatch):
    from types import SimpleNamespace

    import httpx
    from fastapi import FastAPI

    from src.core import rate_limit
    from src.core.cache.keys import rate_limit_key
    from src.routers.github import webhook_router

    app = FastAPI()
    app.include_router(webhook_router)
    monkeypatch.setattr(rate_limit, "get_settings", lambda: SimpleNamespace(is_testing=False))
    redis = await webhook.get_shared_redis()
    address = "192.0.2.77"
    key = rate_limit_key("github-webhook", address)
    await redis.set(key, "1200", ex=60)
    try:
        transport = httpx.ASGITransport(app=app, client=(address, 443))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/api/github/webhook", content=b"{}")
        assert response.status_code == 429
        assert 0 < int(response.headers["Retry-After"]) <= 60
    finally:
        await redis.delete(key, f"bifrost:rate_limit_hits:{address}")
