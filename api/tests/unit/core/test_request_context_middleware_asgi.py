"""The request-context middleware runs as plain ASGI, not BaseHTTPMiddleware.

``BaseHTTPMiddleware`` (``@app.middleware("http")``) runs the rest of the app
in another task and streams every response through a memory stream, which
costs measurable API CPU on every request. This middleware wraps every
request on the main app and on the worker-local SDK socket app.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware

from src.core.app_wiring import install_request_context_middleware
from src.core.request_context import get_request_session_id
from src.services.audit_context import current_actor, current_request_scope


def test_the_middleware_is_plain_asgi() -> None:
    app = FastAPI()
    install_request_context_middleware(app)

    [middleware] = app.user_middleware

    assert isinstance(middleware.cls, type)
    assert not issubclass(middleware.cls, BaseHTTPMiddleware)


async def test_a_non_http_scope_passes_through_without_request_context() -> None:
    seen: list[tuple[str, object]] = []

    async def downstream(scope, receive, send):
        seen.append((scope["type"], current_actor()))

    app = FastAPI()
    install_request_context_middleware(app)
    [(cls, args, kwargs)] = app.user_middleware
    wrapped = cls(downstream, *args, **kwargs)

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(_message):
        return None

    await wrapped({"type": "lifespan"}, receive, send)

    assert seen == [("lifespan", None)]


async def test_request_context_is_cleared_when_the_app_raises() -> None:
    app = FastAPI()
    install_request_context_middleware(app)

    @app.get("/__test__/raises")
    async def _raises():
        assert current_request_scope() is not None
        raise RuntimeError("handler failed")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        with pytest.raises(RuntimeError, match="handler failed"):
            await client.get(
                "/__test__/raises", headers={"x-bifrost-watch-session": "watch-1"}
            )

    assert current_actor() is None
    assert current_request_scope() is None
    assert get_request_session_id() is None
