"""Client addresses come from the TCP peer and trusted proxy hops only."""

from ipaddress import ip_network
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI, WebSocket
from pydantic import ValidationError
from starlette.requests import Request
from starlette.testclient import TestClient

from src.config import Settings
from src.core.client_address import client_address, resolve_client_address
from src.core.rate_limit import rate_limit

CLOUDFLARE = (ip_network("173.245.48.0/20"),)


@pytest.mark.parametrize(
    ("peer", "lines", "extra", "expected"),
    [
        # A public peer is the client; its forwarding header is ignored.
        ("198.51.100.20", ["10.0.0.1"], (), "198.51.100.20"),
        # A private proxy appended the real peer to a forged entry.
        ("10.0.0.9", ["forged, 203.0.113.9"], (), "203.0.113.9"),
        ("10.0.0.9", ["1.1.1.1, 203.0.113.9"], (), "203.0.113.9"),
        # Two private hops are skipped.
        ("10.0.0.9", ["198.51.100.7, 10.0.0.5"], (), "198.51.100.7"),
        # An all-internal chain resolves to its leftmost entry.
        ("10.0.0.9", ["192.168.1.20, 10.0.0.5"], (), "192.168.1.20"),
        # A garbage entry stops the walk at the last trusted hop.
        ("10.0.0.9", ["198.51.100.7, garbage, 10.0.0.5"], (), "10.0.0.5"),
        ("10.0.0.9", ["198.51.100.7, garbage"], (), "10.0.0.9"),
        ("10.0.0.9", ["198.51.100.7,"], (), "10.0.0.9"),
        # No header: the trusted peer itself.
        ("10.0.0.9", [], (), "10.0.0.9"),
        # Ports and IPv6 brackets are stripped.
        ("10.0.0.9", ["198.51.100.7:5678"], (), "198.51.100.7"),
        ("::1", ["[2001:db8::7]:443"], (), "2001:db8::7"),
        ("::1", ["2001:db8::7, [::1]:443"], (), "2001:db8::7"),
        ("fd00::1", ["2001:db8::8"], (), "2001:db8::8"),
        ("::ffff:10.0.0.9", ["203.0.113.9"], (), "203.0.113.9"),
        # CGNAT (mesh proxies) and link-local peers are trusted.
        ("100.100.1.1", ["203.0.113.9"], (), "203.0.113.9"),
        ("169.254.1.1", ["203.0.113.9"], (), "203.0.113.9"),
        # A public proxy is trusted only when configured.
        ("173.245.48.1", ["forged, 198.51.100.7"], (), "173.245.48.1"),
        ("10.0.0.9", ["198.51.100.7, 173.245.48.1"], CLOUDFLARE, "198.51.100.7"),
        ("10.0.0.9", ["198.51.100.7, 173.245.48.1"], (), "173.245.48.1"),
        # Multiple header lines are one list, in order.
        ("10.0.0.9", ["forged", "198.51.100.7, 10.0.0.5"], (), "198.51.100.7"),
        ("10.0.0.9", ["198.51.100.7", "10.0.0.5"], (), "198.51.100.7"),
        # A peer that is not an IP address is never trusted.
        ("testclient", ["203.0.113.9"], (), "testclient"),
    ],
)
def test_resolve_client_address(peer, lines, extra, expected):
    assert resolve_client_address(peer, lines, extra) == expected


def test_clients_behind_one_proxy_are_distinct():
    assert resolve_client_address("10.0.0.9", ["198.51.100.1"]) != resolve_client_address(
        "10.0.0.9", ["198.51.100.2"]
    )


def test_connection_without_peer_has_no_address():
    request = Request({"type": "http", "headers": [(b"x-forwarded-for", b"203.0.113.9")], "client": None})
    assert client_address(request) is None


def _request(peer: str, forwarded_for: str) -> Request:
    return Request({
        "type": "http",
        "headers": [(b"x-forwarded-for", forwarded_for.encode())],
        "client": (peer, 443),
    })


@pytest.mark.parametrize(
    ("peer", "forwarded_for", "expected", "warns"),
    [
        # Public proxy in front of the bundled proxy, not listed as trusted.
        ("10.0.0.9", "198.51.100.7, 104.16.0.1", "104.16.0.1", True),
        # Public proxy connecting to the API directly.
        ("104.16.0.1", "198.51.100.7", "104.16.0.1", True),
        # Ordinary users behind private proxies.
        ("10.0.0.9", "198.51.100.7, 10.0.0.5", "198.51.100.7", False),
        ("10.0.0.9", "198.51.100.7", "198.51.100.7", False),
    ],
)
def test_untrusted_forwarder_warning(monkeypatch, caplog, peer, forwarded_for, expected, warns):
    import src.core.client_address as module

    monkeypatch.setattr(module, "_last_untrusted_forwarder_warning", None)
    with caplog.at_level("WARNING", logger=module.__name__):
        assert client_address(_request(peer, forwarded_for)) == expected
    warnings = [r for r in caplog.records if "BIFROST_TRUSTED_PROXY_CIDRS" in r.getMessage()]
    assert len(warnings) == (1 if warns else 0)


def test_untrusted_forwarder_warning_is_rate_limited(monkeypatch, caplog):
    import src.core.client_address as module

    monkeypatch.setattr(module, "_last_untrusted_forwarder_warning", None)
    with caplog.at_level("WARNING", logger=module.__name__):
        for _ in range(3):
            client_address(_request("10.0.0.9", "198.51.100.7, 104.16.0.1"))
    assert sum("BIFROST_TRUSTED_PROXY_CIDRS" in r.getMessage() for r in caplog.records) == 1


def test_trusted_proxy_cidrs_setting(monkeypatch):
    monkeypatch.setenv("BIFROST_TRUSTED_PROXY_CIDRS", " 173.245.48.0/20, 2400:cb00::/32 ,")
    assert Settings().trusted_proxy_cidrs == (ip_network("173.245.48.0/20"), ip_network("2400:cb00::/32"))
    monkeypatch.setenv("BIFROST_TRUSTED_PROXY_CIDRS", "173.245.48.0/20, not-a-cidr")
    with pytest.raises(ValidationError, match="not-a-cidr"):
        Settings()


class _CountingRedis:
    def __init__(self):
        self.counts: dict[str, int] = {}
        self.expire = AsyncMock()
        self.ttl = AsyncMock(return_value=60)
        pipeline = MagicMock()
        pipeline.execute = AsyncMock()
        self.pipeline = MagicMock(return_value=pipeline)

    async def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]


@pytest.mark.asyncio
async def test_rate_limit_buckets_clients_behind_a_proxy_separately():
    app = FastAPI()

    @app.post("/probe", dependencies=[Depends(rate_limit("probe", max_requests=1))])
    async def probe() -> dict:
        return {}

    redis = _CountingRedis()
    transport = httpx.ASGITransport(app=app, client=("10.0.0.9", 5000))
    with (
        patch("src.core.rate_limit.get_settings", return_value=SimpleNamespace(is_testing=False)),
        patch("src.core.rate_limit.get_shared_redis", AsyncMock(return_value=redis)),
    ):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            async def post(forwarded: str) -> int:
                response = await http.post("/probe", headers={"x-forwarded-for": forwarded})
                return response.status_code

            assert await post("198.51.100.1") == 200
            assert await post("198.51.100.2") == 200
            # A forged leftmost entry does not move a client to a new bucket.
            assert await post("192.0.2.77, 198.51.100.1") == 429


def test_websocket_actor_uses_trusted_proxy_hops():
    from src.routers import websocket as ws_mod

    app = FastAPI()
    user = SimpleNamespace(
        user_id=uuid4(), organization_id=None, email="a@example.test", name="A",
        impersonated_by_user_id=None, impersonation_session_id=None,
    )

    @app.websocket("/ws")
    async def endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text(ws_mod._websocket_actor(websocket, user).ip_address)
        await websocket.close()

    def address(forwarded: str) -> str:
        with TestClient(app, client=("10.0.0.9", 5000)) as http:
            with http.websocket_connect("/ws", headers={"x-forwarded-for": forwarded}) as ws:
                return ws.receive_text()

    assert address("forged, 198.51.100.1") == "198.51.100.1"
    assert address("198.51.100.2") == "198.51.100.2"


@pytest.mark.asyncio
async def test_webhook_source_ip_uses_trusted_proxy_hops():
    from src.routers.hooks import receive_webhook
    from src.services.webhooks.protocol import Rejected

    webhook_source = MagicMock(rate_limit_enabled=False)
    processor = MagicMock()
    processor.process_webhook = AsyncMock(return_value=Rejected(message="ok", status_code=200))
    source_id = str(uuid4())

    async def body() -> dict:
        return {"type": "http.request", "body": b"{}", "more_body": False}

    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": f"/api/hooks/{source_id}",
            "query_string": b"",
            "headers": [(b"x-forwarded-for", b"forged, 198.51.100.7, 10.0.0.5")],
            "client": ("10.0.0.9", 5000),
        },
        body,
    )
    with (
        patch("src.routers.hooks.resolve_webhook_source", AsyncMock(return_value=(MagicMock(), webhook_source))),
        patch("src.routers.hooks.EventProcessor", return_value=processor),
    ):
        await receive_webhook(source_id, request, AsyncMock())

    assert processor.process_webhook.await_args.args[2].client_ip == "198.51.100.7"
