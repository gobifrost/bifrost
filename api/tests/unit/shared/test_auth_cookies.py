"""Large browser credentials retain exactly the bearer JWT and cookie policy."""

from datetime import timedelta
from http.cookies import SimpleCookie
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Request, Response, WebSocket

from shared.auth_cookies import (
    clear_auth_cookies,
    has_same_origin_websocket_handshake,
    read_access_cookie,
    read_frame_asset_cookie,
    read_frame_socket_cookie,
    set_auth_cookies,
    set_frame_transport_cookies,
    set_trusted_device_cookie,
    trusted_device_cookie_name,
)
from src.core.security import create_access_token, create_refresh_token, decode_token


def _cookies(response: Response) -> dict[str, str]:
    jar: SimpleCookie = SimpleCookie()
    for header in response.headers.getlist("set-cookie"):
        jar.load(header)
    return {name: morsel.value for name, morsel in jar.items() if morsel.value}


def test_production_websocket_origin_requires_https(monkeypatch) -> None:
    monkeypatch.setattr("shared.auth_cookies.get_settings", lambda: SimpleNamespace(is_production=True))

    async def receive():
        return {"type": "websocket.connect"}

    async def send(_message):
        pass

    def socket(origin: bytes) -> WebSocket:
        return WebSocket({"type": "websocket", "path": "/ws/connect", "headers": [
            (b"origin", origin), (b"host", b"example.com"),
        ]}, receive, send)

    assert has_same_origin_websocket_handshake(socket(b"https://example.com"))
    assert not has_same_origin_websocket_handshake(socket(b"http://example.com"))


def test_production_trusted_device_cookie_is_account_and_auth_scoped(monkeypatch) -> None:
    monkeypatch.setattr(
        "shared.auth_cookies.get_settings",
        lambda: SimpleNamespace(is_production=True, mfa_trusted_device_days=7),
    )
    user_id = uuid4()
    response = Response()
    set_trusted_device_cookie(response, user_id, "test-proof")

    name = trusted_device_cookie_name(user_id)
    headers = response.headers.getlist("set-cookie")
    assert len(headers) == 2
    paths: set[str] = set()
    for header in headers:
        cookies: SimpleCookie = SimpleCookie()
        cookies.load(header)
        assert list(cookies) == [name]
        assert cookies[name].value == "test-proof"
        assert cookies[name]["secure"] and cookies[name]["httponly"]
        assert cookies[name]["samesite"] == "lax"
        assert int(cookies[name]["max-age"]) == 7 * 86_400
        paths.add(cookies[name]["path"])
    assert paths == {"/auth", "/api/auth"}


@pytest.mark.parametrize("size", [50, 3900, 9000])
def test_cookie_transport_round_trips_exact_token_with_bounded_headers(size: int) -> None:
    token = create_access_token({"sub": str(uuid4()), "padding": "x" * size}, timedelta(seconds=4900))
    refresh, _ = create_refresh_token({"sub": str(uuid4())}, timedelta(days=2))
    response = Response()
    set_auth_cookies(response, token, refresh)
    cookies = _cookies(response)

    assert read_access_cookie(cookies) == token
    for header in response.headers.getlist("set-cookie"):
        assert len(header.encode()) < 4096
        if header.startswith("access_token"):
            assert "HttpOnly" in header and "SameSite=lax" in header
    access: SimpleCookie = SimpleCookie()
    access.load(response.headers.getlist("set-cookie")[1])
    lifetime = int(access["access_token"]["max-age"])
    payload = decode_token(token)
    assert payload is not None
    assert 4897 <= lifetime <= 4900


def test_csrf_cookie_last_as_long_as_the_refresh_session() -> None:
    token = create_access_token({"sub": str(uuid4())}, timedelta(minutes=30))
    refresh, _ = create_refresh_token({"sub": str(uuid4())}, timedelta(days=2))
    response = Response()
    set_auth_cookies(response, token, refresh)

    cookies: SimpleCookie = SimpleCookie()
    for header in response.headers.getlist("set-cookie"):
        cookies.load(header)

    assert cookies["csrf_token"]["max-age"] == cookies["refresh_token"]["max-age"]
    assert int(cookies["csrf_token"]["max-age"]) > int(cookies["access_token"]["max-age"])
    assert cookies["csrf_token"]["samesite"] == "strict"


def test_missing_changed_or_mixed_fragments_never_resolve() -> None:
    token = create_access_token({"padding": "a" * 9000})
    refresh, _ = create_refresh_token({"sub": str(uuid4())})
    response = Response()
    set_auth_cookies(response, token, refresh)
    cookies = _cookies(response)
    assert read_access_cookie(cookies) == token
    missing = dict(cookies)
    missing.pop("access_token.1")
    assert read_access_cookie(missing) is None
    changed = {**cookies, "access_token.0": "changed"}
    assert read_access_cookie(changed) is None
    assert read_access_cookie({"access_token": "chunks.99999999." + "0" * 64}) is None
    # Orphaned fragments cannot authenticate after logout clears the manifest.
    assert read_access_cookie({name: value for name, value in cookies.items() if name != "access_token"}) is None


def test_logout_removes_received_cookie_fragments_and_manifest() -> None:
    refresh, _ = create_refresh_token({"sub": str(uuid4())})
    issued = Response()
    set_auth_cookies(issued, create_access_token({"padding": "a" * 4500}), refresh)
    response = Response()
    clear_auth_cookies(response, _cookies(issued))
    headers = response.headers.getlist("set-cookie")
    for name in ("access_token", "access_token.0", "access_token.1", "refresh_token", "csrf_token"):
        assert any(header.startswith(name + "=") and "Max-Age=0" in header for header in headers)


def test_arbitrary_fragment_cookie_names_cannot_amplify_logout_headers() -> None:
    response = Response()
    clear_auth_cookies(response, {f"access_token.{index}": "x" for index in range(500)})
    assert len(response.headers.getlist("set-cookie")) == 4


def test_rotation_to_fewer_chunks_never_reads_old_unreferenced_fragments() -> None:
    refresh, _ = create_refresh_token({"sub": str(uuid4())})
    old = Response()
    set_auth_cookies(old, create_access_token({"padding": "a" * 15000}), refresh)
    cookies = _cookies(old)
    fresh_token = create_access_token({"padding": "b" * 4500})
    fresh = Response()
    set_auth_cookies(fresh, fresh_token, refresh)
    cookies.update(_cookies(fresh))
    assert "access_token.3" in cookies  # Leftover cookie from the older generation.
    assert read_access_cookie(cookies) == fresh_token
    short = create_access_token({"sub": str(uuid4())})
    response = Response()
    set_auth_cookies(response, short, refresh)
    cookies.update(_cookies(response))
    assert read_access_cookie(cookies) == short


def test_frame_transport_requires_the_document_and_socket_session_to_match(monkeypatch) -> None:
    from src.core.auth import select_websocket_auth_token

    monkeypatch.setattr("shared.auth_cookies.get_settings", lambda: SimpleNamespace(is_production=True))
    session_id = str(uuid4())
    token = create_access_token({"sub": str(uuid4()), "sid": session_id})
    issued = Response()
    set_frame_transport_cookies(issued, token)
    cookie = b"; ".join(header.split(";", 1)[0].encode() for header in issued.headers.getlist("set-cookie"))

    def asset(frame_session: str) -> Request:
        return Request({
            "type": "http",
            "method": "GET",
            "path": "/api/applications/app-id/dist/main.js",
            "headers": [
                (b"cookie", cookie),
                (b"referer", f"https://example.com/embedded/apps/app?__bf_frame_session={frame_session}".encode()),
                (b"sec-fetch-site", b"same-origin"),
                (b"sec-fetch-dest", b"script"),
            ],
        })

    async def receive():
        return {"type": "websocket.connect"}

    async def send(_message):
        raise AssertionError("Credential selection does not send WebSocket messages")

    def socket(frame_session: str, origin: bytes = b"https://example.com") -> WebSocket:
        return WebSocket({
            "type": "websocket",
            "path": "/ws/connect",
            "query_string": f"frame={frame_session}".encode(),
            "headers": [(b"cookie", cookie), (b"origin", origin), (b"host", b"example.com")],
        }, receive, send)

    assert read_frame_asset_cookie(asset(session_id)) == (True, token)
    assert read_frame_asset_cookie(asset(str(uuid4()))) == (True, None)
    assert read_frame_socket_cookie(socket(session_id)) == token
    assert read_frame_socket_cookie(socket(str(uuid4()))) is None
    assert read_frame_socket_cookie(socket(session_id, b"https://parent.example.com")) is None
    assert select_websocket_auth_token(socket(session_id)) == token
    assert select_websocket_auth_token(socket(session_id, b"http://example.com")) is None
