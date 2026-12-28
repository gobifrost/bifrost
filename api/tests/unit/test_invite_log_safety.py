import logging

from uvicorn.logging import AccessFormatter

from src.core.log_safety import WebSocketQueryFilter
from src.routers.users import _extract_invite_token


def test_invite_token_accepts_fragment_and_legacy_query():
    assert _extract_invite_token("https://example.test/accept-invite#token=new") == "new"
    assert _extract_invite_token("https://example.test/accept-invite?token=old") == "old"


def test_websocket_handshake_log_removes_query():
    record = logging.LogRecord("uvicorn.error", logging.INFO, "", 0,
        '%s - "WebSocket %s" [accepted]',
        ("client", "/ws/execution/example?channels=a&token=secret"), None)
    assert WebSocketQueryFilter().filter(record)
    assert record.getMessage() == 'client - "WebSocket /ws/execution/example?[redacted]" [accepted]'


def test_websocket_http_access_log_removes_query_and_preserves_other_requests():
    log_filter = WebSocketQueryFilter()
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("client", "GET", "/ws/connect?token=secret", "1.1", 404), None,
    )
    assert log_filter.filter(record)
    formatted = AccessFormatter("%(message)s", use_colors=False).format(record)
    assert "secret" not in formatted
    assert "/ws/connect?[redacted]" in formatted
    ordinary = logging.LogRecord(
        "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
        ("client", "GET", "/api/health", "1.1", 200), None,
    )
    assert log_filter.filter(ordinary)
    assert ordinary.args == ("client", "GET", "/api/health", "1.1", 200)
    assert "/api/health" in AccessFormatter("%(message)s", use_colors=False).format(ordinary)
