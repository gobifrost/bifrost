"""Daily usage-metering flush contracts."""

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import select


class _FakeRedis:
    """In-memory Redis stand-in for the atomic drain protocol."""

    def __init__(self, hashes: dict[str, dict[str, str]]):
        self.hashes = hashes
        self.fail_next_delete = False

    async def renamenx(self, source: str, destination: str) -> bool:
        if destination in self.hashes:
            return False
        if source not in self.hashes:
            return False
        self.hashes[destination] = self.hashes.pop(source)
        return True

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    async def hsetnx(self, key: str, field: str, value: str) -> bool:
        values = self.hashes.setdefault(key, {})
        if field in values:
            return False
        values[field] = value
        return True

    async def delete(self, *keys: str) -> None:
        if self.fail_next_delete:
            self.fail_next_delete = False
            raise RuntimeError("simulated acknowledgement outage")
        for key in keys:
            self.hashes.pop(key, None)


class _DbContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return False


@pytest.mark.asyncio
async def test_flush_keeps_identically_named_knowledge_namespaces_tenant_isolated(
    db_session,
):
    """Namespace activity has a scope key, so it cannot leak across tenants."""
    from src.jobs.schedulers.usage_metering_flush import (
        USAGE_METERING_ACTIVITY_KEY_PREFIX,
        flush_usage_metering_activity,
    )
    from src.models.orm.usage_metering import ResourceActivityDaily
    from src.services.usage_metering import encode_activity_field

    today = datetime.now(timezone.utc).date()
    org_one = uuid4()
    org_two = uuid4()
    first = encode_activity_field(
        resource_type="knowledge_namespace",
        resource_id="tickets",
        organization_id=org_one,
        solution_id=None,
    )
    second = encode_activity_field(
        resource_type="knowledge_namespace",
        resource_id="tickets",
        organization_id=org_two,
        solution_id=None,
    )
    key = f"{USAGE_METERING_ACTIVITY_KEY_PREFIX}{today.isoformat()}"
    redis = _FakeRedis(
        {
            key: {
                f"{first}|q": "2",
                f"{first}|m": "1",
                f"{second}|q": "3",
                f"{first}|a:{'a' * 64}": "1",
                f"{second}|a:{'b' * 64}": "1",
                f"{second}|a:{'c' * 64}": "1",
            }
        },
    )

    with (
        patch(
            "src.jobs.schedulers.usage_metering_flush._get_redis", return_value=redis
        ),
        patch(
            "src.jobs.schedulers.usage_metering_flush.get_db_context",
            return_value=_DbContext(db_session),
        ),
    ):
        assert await flush_usage_metering_activity() == 2

    rows = (
        (
            await db_session.execute(
                select(ResourceActivityDaily).where(
                    ResourceActivityDaily.resource_type == "knowledge_namespace",
                    ResourceActivityDaily.resource_id == "tickets",
                )
            )
        )
        .scalars()
        .all()
    )
    by_org = {row.organization_id: row for row in rows}
    assert by_org[org_one].query_count == 2
    assert by_org[org_one].matched_count == 1
    assert by_org[org_one].distinct_actor_count == 1
    assert by_org[org_two].query_count == 3
    assert by_org[org_two].matched_count == 0
    assert by_org[org_two].distinct_actor_count == 2


@pytest.mark.asyncio
async def test_flush_replays_staged_batch_once_after_acknowledgement_failure(
    db_session,
):
    """The DB receipt prevents counters from being applied twice after a crash."""
    from src.jobs.schedulers.usage_metering_flush import (
        USAGE_METERING_ACTIVITY_KEY_PREFIX,
        flush_usage_metering_activity,
    )
    from src.models.orm.usage_metering import ResourceActivityDaily
    from src.services.usage_metering import encode_activity_field

    today = datetime.now(timezone.utc).date()
    encoded = encode_activity_field(
        resource_type="table",
        resource_id=str(uuid4()),
        organization_id=None,
        solution_id=None,
    )
    key = f"{USAGE_METERING_ACTIVITY_KEY_PREFIX}{today.isoformat()}"
    staged_key = f"{key}:staged"
    redis = _FakeRedis({key: {f"{encoded}|r": "2"}})
    redis.fail_next_delete = True

    with (
        patch(
            "src.jobs.schedulers.usage_metering_flush._get_redis", return_value=redis
        ),
        patch(
            "src.jobs.schedulers.usage_metering_flush.get_db_context",
            return_value=_DbContext(db_session),
        ),
    ):
        with pytest.raises(RuntimeError, match="acknowledgement"):
            await flush_usage_metering_activity()
        assert staged_key in redis.hashes

        assert await flush_usage_metering_activity() == 0

        # A later day batch may have the same counts and fields, but it is a
        # new staged batch and must not be mistaken for the retained receipt.
        redis.hashes[key] = {f"{encoded}|r": "3"}
        assert await flush_usage_metering_activity() == 1

    row = (await db_session.execute(select(ResourceActivityDaily))).scalar_one()
    assert row.read_count == 5
    assert staged_key not in redis.hashes


@pytest.mark.asyncio
async def test_flush_retains_staged_batch_when_database_apply_fails(db_session):
    from src.jobs.schedulers.usage_metering_flush import (
        USAGE_METERING_ACTIVITY_KEY_PREFIX,
        flush_usage_metering_activity,
    )
    from src.services.usage_metering import encode_activity_field

    today = datetime.now(timezone.utc).date()
    encoded = encode_activity_field(
        resource_type="table",
        resource_id=str(uuid4()),
        organization_id=None,
        solution_id=None,
    )
    key = f"{USAGE_METERING_ACTIVITY_KEY_PREFIX}{today.isoformat()}"
    staged_key = f"{key}:staged"
    redis = _FakeRedis({key: {f"{encoded}|r": "1"}})

    with (
        patch(
            "src.jobs.schedulers.usage_metering_flush._get_redis", return_value=redis
        ),
        patch(
            "src.jobs.schedulers.usage_metering_flush.get_db_context",
            return_value=_DbContext(db_session),
        ),
        patch(
            "src.jobs.schedulers.usage_metering_flush._apply_staged_batch",
            side_effect=RuntimeError("simulated database failure"),
        ),
    ):
        with pytest.raises(RuntimeError, match="database failure"):
            await flush_usage_metering_activity()

    assert staged_key in redis.hashes


def test_parse_day_initializes_all_nullable_high_waters():
    from src.jobs.schedulers.usage_metering_flush import _parse_day
    from src.services.usage_metering import encode_activity_field

    encoded = encode_activity_field(
        resource_type="file",
        resource_id="uploads",
        organization_id=None,
        solution_id=None,
    )

    rows, _actors = _parse_day(datetime.now(timezone.utc).date(), {f"{encoded}|r": "1"})

    assert len(rows) == 1
    assert rows[0]["last_read_at"] is None
    assert rows[0]["last_write_at"] is None
    assert rows[0]["last_open_at"] is None


def test_upsert_chunks_stay_below_the_postgres_bind_budget():
    from src.jobs.schedulers.usage_metering_flush import _INSERT_CHUNK_SIZE, _chunks

    chunks = list(_chunks([{}] * (_INSERT_CHUNK_SIZE * 2 + 1)))

    assert [len(chunk) for chunk in chunks] == [
        _INSERT_CHUNK_SIZE,
        _INSERT_CHUNK_SIZE,
        1,
    ]
