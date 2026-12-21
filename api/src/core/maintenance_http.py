"""Track response delivery across nested ASGI tasks, including stateless MCP requests."""
from anyio import CancelScope
from fastapi import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from src.core.database import get_dispatch_db_context
from src.services.maintenance import active_responses, admit_sync, request_token

_idle_transports: set[CancelScope] = set()


def close_idle_transports() -> None:
    for scope in tuple(_idle_transports):
        scope.cancel()


class ResponseTracker:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = object()
        reset = request_token.set(token)
        try:
            await self.app(scope, receive, send)
        finally:
            active_responses.discard(token)
            request_token.reset(reset)


async def serve_mcp(app: ASGIApp, scope: Scope, receive: Receive, send: Send) -> None:
    try:
        async with get_dispatch_db_context() as db:
            await admit_sync(db)
    except HTTPException as exc:
        await JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)(
            scope, receive, send
        )
        return

    # The SDK is stateless. A request waiting for its body, or lingering after
    # the final JSON response, can be disconnected without cancelling a tool.
    started = False
    with CancelScope() as transport:
        _idle_transports.add(transport)

        async def read() -> Message:
            message = await receive()
            if message["type"] == "http.request" and not message.get("more_body"):
                _idle_transports.discard(transport)
            return message

        async def write(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                _idle_transports.add(transport)

        try:
            await app(scope, read, write)
        finally:
            _idle_transports.discard(transport)
    if transport.cancelled_caught and not started:
        await JSONResponse(
            {"detail": "Instance is draining"}, status_code=503,
            headers={"Retry-After": "30", "Connection": "close"},
        )(scope, receive, send)
