"""Client attribution uses Uvicorn's trusted-peer boundary for HTTP and WS."""

from types import SimpleNamespace

import pytest
from starlette.requests import Request
from starlette.websockets import WebSocket
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from src.core.rate_limit import get_client_ip
from src.routers.hooks import _get_client_ip
from src.routers.websocket import _websocket_actor


@pytest.mark.asyncio
@pytest.mark.parametrize("scope_type", ["http", "websocket"])
@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        ("198.51.100.5", "203.0.113.9", "198.51.100.5"),
        ("10.20.0.2", "203.0.113.9", "203.0.113.9"),
        ("10.20.0.2", "192.0.2.7, 203.0.113.9", "203.0.113.9"),
        ("10.20.0.2", "203.0.113.8, 10.20.0.3", "203.0.113.8"),
    ],
)
async def test_verified_address(scope_type, peer, forwarded, expected):
    observed = []

    async def app(scope, receive, send):
        connection = Request(scope) if scope_type == "http" else WebSocket(scope, receive, send)
        observed.append(get_client_ip(connection))
        if scope_type == "http":
            observed.append(_get_client_ip(connection))
        else:
            user = SimpleNamespace(
                user_id=None, organization_id=None, email=None, name=None,
                impersonated_by_user_id=None, impersonation_session_id=None,
            )
            observed.append(_websocket_actor(connection, user).ip_address)

    middleware = ProxyHeadersMiddleware(app, trusted_hosts="10.20.0.0/24")
    scope = {
        "type": scope_type,
        "client": (peer, 1234),
        "headers": [(b"x-forwarded-for", forwarded.encode())],
        "scheme": "http" if scope_type == "http" else "ws",
    }
    await middleware(scope, None, None)
    assert observed == [expected, expected]


def test_missing_client_is_unknown_for_limiter_and_absent_for_webhooks():
    request = Request({"type": "http", "headers": [], "client": None})
    assert get_client_ip(request) == "unknown"
    assert _get_client_ip(request) is None


@pytest.mark.asyncio
async def test_empty_trust_list_keeps_loopback_socket_identity():
    observed = []

    async def app(scope, receive, send):
        observed.append(get_client_ip(Request(scope)))

    middleware = ProxyHeadersMiddleware(app, trusted_hosts="")
    await middleware(
        {"type": "http", "client": ("127.0.0.1", 1234),
         "headers": [(b"x-forwarded-for", b"203.0.113.9")], "scheme": "http"},
        None, None,
    )
    assert observed == ["127.0.0.1"]


def test_authorized_http_and_websocket_through_configured_proxy():
    """Ordinary authenticated traffic retains the verified client address."""
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route, WebSocketRoute
    from starlette.testclient import TestClient

    async def http_endpoint(request):
        assert request.headers["authorization"] == "Bearer fixture"
        return JSONResponse({"client": get_client_ip(request)})

    async def websocket_endpoint(websocket):
        assert websocket.headers["authorization"] == "Bearer fixture"
        await websocket.accept()
        await websocket.send_text(get_client_ip(websocket))
        await websocket.close()

    app = Starlette(routes=[Route("/", http_endpoint), WebSocketRoute("/ws", websocket_endpoint)])
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="127.0.0.1")
    with TestClient(app, client=("127.0.0.1", 1234)) as client:
        for address in ("203.0.113.8", "203.0.113.9"):
            headers = {"authorization": "Bearer fixture", "x-forwarded-for": address}
            assert client.get("/", headers=headers).json() == {"client": address}
            with client.websocket_connect("/ws", headers=headers) as websocket:
                assert websocket.receive_text() == address
