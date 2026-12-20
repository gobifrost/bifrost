"""Unit tests for the webhook OPTIONS validation handshake in the hooks router."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.routers.hooks import (
    router,
    validate_webhook,
    validation_handshake_headers,
)


def _webhook_source(
    *,
    rate_limit_enabled: bool = True,
    rate_limit_per_minute: int | None = 60,
    rate_limit_window_seconds: int = 60,
):
    ws = MagicMock()
    ws.rate_limit_enabled = rate_limit_enabled
    ws.rate_limit_per_minute = rate_limit_per_minute
    ws.rate_limit_window_seconds = rate_limit_window_seconds
    return ws


def _request(headers: dict[str, str] | None = None) -> MagicMock:
    req = MagicMock()
    req.headers = {k.lower(): v for k, v in (headers or {}).items()}
    return req


def test_options_is_routed_for_webhook_sources():
    """OPTIONS must match the hooks router, not fall through to the root mount."""
    methods = {
        method
        for route in router.routes
        if getattr(route, "path", None) == "/api/hooks/{source_id}"
        for method in getattr(route, "methods", set())
    }
    assert "OPTIONS" in methods
    assert "POST" in methods


def test_plain_options_gets_allow_only():
    headers = validation_handshake_headers(_webhook_source(), None)

    assert headers == {"Allow": "GET, POST, PUT, PATCH, DELETE, OPTIONS"}


def test_cloudevents_origin_is_echoed_with_the_source_rate():
    headers = validation_handshake_headers(
        _webhook_source(rate_limit_per_minute=30, rate_limit_window_seconds=120),
        "eventemitter.example.com",
    )

    assert headers["WebHook-Allowed-Origin"] == "eventemitter.example.com"
    assert headers["WebHook-Allowed-Rate"] == "15"


def test_unlimited_source_allows_any_rate():
    headers = validation_handshake_headers(
        _webhook_source(rate_limit_enabled=False), "eventemitter.example.com"
    )

    assert headers["WebHook-Allowed-Rate"] == "*"


@pytest.mark.parametrize(
    ("limit", "window", "allowed_rate"),
    [(1, 60, "1"), (1, 61, None), (0, 60, None), (1, 0, None)],
)
def test_cloudevents_consent_requires_a_representable_rate(limit, window, allowed_rate):
    headers = validation_handshake_headers(
        _webhook_source(rate_limit_per_minute=limit, rate_limit_window_seconds=window),
        "eventemitter.example.com",
    )

    assert "POST" in headers["Allow"]
    assert headers.get("WebHook-Allowed-Rate") == allowed_rate
    expected_origin = "eventemitter.example.com" if allowed_rate is not None else None
    assert headers.get("WebHook-Allowed-Origin") == expected_origin


@pytest.mark.asyncio
async def test_unknown_source_gets_404_without_processing():
    with (
        patch("src.routers.hooks.resolve_webhook_source", return_value=None),
        patch("src.routers.hooks.EventProcessor") as processor,
    ):
        response = await validate_webhook(str(uuid4()), _request(), AsyncMock())

    assert response.status_code == 404
    processor.assert_not_called()


@pytest.mark.asyncio
async def test_active_source_grants_the_handshake_without_processing():
    resolved = (MagicMock(), _webhook_source())
    with (
        patch("src.routers.hooks.resolve_webhook_source", return_value=resolved),
        patch("src.routers.hooks.EventProcessor") as processor,
    ):
        response = await validate_webhook(
            str(uuid4()),
            _request({"WebHook-Request-Origin": "eventemitter.example.com"}),
            AsyncMock(),
        )

    assert response.status_code == 200
    assert response.headers["webhook-allowed-origin"] == "eventemitter.example.com"
    assert response.headers["webhook-allowed-rate"] == "60"
    assert "POST" in response.headers["allow"]
    processor.assert_not_called()
