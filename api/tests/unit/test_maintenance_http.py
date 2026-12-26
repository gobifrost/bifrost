"""Drain must spare a live tool and terminate its transport after the reply."""
import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

from src.core import maintenance_http as http


async def test_drain_closes_idle_mcp_after_delivering_the_response(monkeypatch):
    @asynccontextmanager
    async def session():
        yield AsyncMock()

    monkeypatch.setattr(http, "get_dispatch_db_context", session)
    monkeypatch.setattr(http, "admit_sync", AsyncMock())
    sent = AsyncMock()
    delivered = asyncio.Event()

    async def tool(scope, receive, send):
        await receive()
        http.close_idle_transports()
        await asyncio.sleep(0)
        await send({"type": "http.response.start", "status": 200})
        await send({"type": "http.response.body", "body": b"result"})
        delivered.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(http.serve_mcp(
        tool, {"type": "http"}, AsyncMock(return_value={"type": "http.request"}), sent
    ))
    await asyncio.wait_for(delivered.wait(), 2)
    http.close_idle_transports()
    await asyncio.wait_for(task, 2)
    sent.assert_awaited_with({"type": "http.response.body", "body": b"result"})


async def test_idle_mcp_upload_receives_retryable_shutdown(monkeypatch):
    @asynccontextmanager
    async def session():
        yield AsyncMock()

    monkeypatch.setattr(http, "get_dispatch_db_context", session)
    monkeypatch.setattr(http, "admit_sync", AsyncMock())
    waiting = asyncio.Event()
    sent = AsyncMock()

    async def idle(scope, receive, send):
        waiting.set()
        await asyncio.Event().wait()

    task = asyncio.create_task(http.serve_mcp(idle, {"type": "http"}, AsyncMock(), sent))
    await asyncio.wait_for(waiting.wait(), 2)
    http.close_idle_transports()
    await asyncio.wait_for(task, 2)
    start = sent.await_args_list[0].args[0]
    assert start["status"] == 503
    assert (b"connection", b"close") in start["headers"]
