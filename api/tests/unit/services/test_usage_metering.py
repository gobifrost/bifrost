from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.models.orm.organizations import Organization
from src.models.orm.solutions import Solution


class _Redis:
    def __init__(self):
        self.keys: set[str] = set()

    async def set(self, key, _value, *, nx, ex):
        assert nx is True and ex == 86_400
        if key in self.keys:
            return False
        self.keys.add(key)
        return True

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_app_open_is_deduplicated_per_app_session():
    from src.services.usage_metering import record_app_open

    redis = _Redis()
    recorded = AsyncMock()
    with (
        patch("src.services.usage_metering._get_redis", return_value=redis),
        patch("src.services.usage_metering.record_resource_activity", recorded),
    ):
        app_id = uuid4()
        await record_app_open(AsyncMock(), app_id, None, None, uuid4(), session_id="tab-session")
        await record_app_open(AsyncMock(), app_id, None, None, uuid4(), session_id="tab-session")

    recorded.assert_awaited_once()


@pytest.mark.asyncio
async def test_solution_activity_uses_install_org_and_drops_conflicting_metadata(
    db_session,
):
    from src.services.usage_metering import resolve_metering_organization_id

    install_org_id, conflicting_org_id, solution_id = uuid4(), uuid4(), uuid4()
    db_session.add_all(
        [
            Organization(id=install_org_id, name="Install org", created_by="test"),
            Organization(id=conflicting_org_id, name="Other org", created_by="test"),
            Solution(
                id=solution_id,
                slug="metering-test-solution",
                name="Metering test solution",
                organization_id=install_org_id,
            ),
        ]
    )
    await db_session.commit()

    assert await resolve_metering_organization_id(
        db_session, organization_id=None, solution_id=solution_id
    ) == (True, install_org_id)
    assert await resolve_metering_organization_id(
        db_session, organization_id=conflicting_org_id, solution_id=solution_id
    ) == (False, None)
