"""E2E: webhook receivers answer the OPTIONS validation handshake.

Senders such as GoTo notification channels and CloudEvents (Azure Event Grid)
send OPTIONS to the webhook URL before they register it. Before the hooks
router handled OPTIONS, the request fell through to the root ASGI mount and
returned 404, so those senders refused every Bifrost webhook URL.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.orm.events import Event


@pytest.fixture
def generic_source(e2e_client, platform_admin, request):
    resp = e2e_client.post(
        "/api/events/sources",
        headers=platform_admin.headers,
        json={
            "name": f"handshake-e2e-{uuid.uuid4().hex[:8]}",
            "source_type": "webhook",
            "webhook": {
                "adapter_name": "generic",
                "rate_limit_per_minute": 1,
                "rate_limit_window_seconds": request.param,
            },
        },
    )
    assert resp.status_code == 201, resp.text
    source = resp.json()
    yield source
    e2e_client.delete(
        f"/api/events/sources/{source['id']}",
        headers=platform_admin.headers,
    )


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("generic_source", "allowed_rate"),
    [(60, "1"), (120, None)],
    indirect=["generic_source"],
)
async def test_options_handshake_uses_source_rate_without_creating_an_event(
    e2e_client,
    generic_source,
    db_session: AsyncSession,
    allowed_rate: str | None,
):
    source_id = generic_source["id"]

    plain = e2e_client.options(f"/api/hooks/{source_id}")
    assert plain.status_code == 200, plain.text
    assert "POST" in plain.headers["allow"]

    cloudevents = e2e_client.options(
        f"/api/hooks/{source_id}",
        headers={"WebHook-Request-Origin": "eventemitter.example.com"},
    )
    assert cloudevents.status_code == 200, cloudevents.text
    expected_origin = "eventemitter.example.com" if allowed_rate is not None else None
    assert cloudevents.headers.get("webhook-allowed-origin") == expected_origin
    assert cloudevents.headers.get("webhook-allowed-rate") == allowed_rate

    events = (
        await db_session.execute(
            select(Event).where(Event.event_source_id == uuid.UUID(source_id))
        )
    ).scalars().all()
    assert events == []


@pytest.mark.e2e
def test_options_handshake_refuses_unknown_source(e2e_client):
    response = e2e_client.options(f"/api/hooks/{uuid.uuid4()}")

    assert response.status_code == 404
    assert "webhook-allowed-origin" not in response.headers
