"""
E2E API test configuration.

Minimal fixtures - the E2E tests build their own state sequentially.
"""

import os
from uuid import UUID, uuid4

import pytest_asyncio
from sqlalchemy import delete

from src.models.orm.ai_models import AIModelAssignment


# API base URL - set by test.sh --e2e
# Default to api:8000 since tests run inside Docker network
API_BASE_URL = os.environ.get("TEST_API_URL", "http://api:8000")


def pytest_configure(config):
    """Register custom markers."""
    config.addinivalue_line(
        "markers", "e2e: mark test as end-to-end test"
    )


@pytest_asyncio.fixture
async def addressed_model(e2e_client, platform_admin, db_session):
    headers = platform_admin.headers
    assignments_path = "/api/admin/ai/assignments"
    previous = e2e_client.get(assignments_path, headers=headers)
    assert previous.is_success, previous.text
    previous_id = next(
        (entry["profile_id"] for entry in previous.json() if entry["assignment_key"] == "chat_default"),
        None,
    )
    connection = e2e_client.post("/api/admin/ai/connections", headers=headers, json={
        "name": f"Addressed Chat {uuid4().hex[:8]}",
        "provider": "openai_compatible",
        "api_key": "fixture-key",
        "endpoint": "http://scheduler-fixtures:8080/v1",
    })
    assert connection.status_code == 201, connection.text
    connection_id = connection.json()["id"]
    profile_id = None
    try:
        profile = e2e_client.post("/api/admin/ai/profiles", headers=headers, json={
            "name": f"Addressed Chat {uuid4().hex[:8]}",
            "connection_id": connection_id,
            "model": "fixture-addressed-chat",
            "capabilities": {"source": "manual", "tool_calling": True},
            "enabled_for_chat": True,
        })
        assert profile.status_code == 201, profile.text
        profile_id = profile.json()["id"]
        assigned = e2e_client.put(
            f"{assignments_path}/chat_default", headers=headers, json={"profile_id": profile_id},
        )
        assert assigned.is_success, assigned.text
        yield profile_id
    finally:
        if profile_id is not None:
            if previous_id is not None:
                e2e_client.put(
                    f"{assignments_path}/chat_default", headers=headers, json={"profile_id": previous_id},
                ).raise_for_status()
            # The first configured model also receives the other default assignments.
            await db_session.execute(
                delete(AIModelAssignment).where(AIModelAssignment.profile_id == UUID(profile_id))
            )
            await db_session.commit()
            e2e_client.delete(f"/api/admin/ai/profiles/{profile_id}", headers=headers).raise_for_status()
        e2e_client.delete(f"/api/admin/ai/connections/{connection_id}", headers=headers).raise_for_status()
