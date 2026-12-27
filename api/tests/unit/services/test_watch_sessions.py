"""CLI watch sessions are listed from their index, never by scanning Redis."""

from fnmatch import fnmatchcase
from typing import cast

import pytest
from redis.asyncio import Redis

from src.services import watch_sessions
from src.services.watch_sessions import (
    WATCH_SESSION_TTL_SECONDS,
    active_watch_sessions,
    end_watch_session,
    record_watch_session,
)


class _Pipeline:
    """Queues commands and applies them together on ``execute``."""

    def __init__(self, redis: "_Redis") -> None:
        self._redis = redis
        self._queued: list[tuple[str, tuple]] = []

    async def __aenter__(self) -> "_Pipeline":
        return self

    async def __aexit__(self, *_exc) -> None:
        self._queued.clear()

    def __getattr__(self, name: str):
        def queue(*args):
            self._queued.append((name, args))
            return self
        return queue

    async def execute(self) -> None:
        for name, args in self._queued:
            await getattr(self._redis, name)(*args)
        self._queued.clear()


class _Redis:
    """The string and set commands the sessions use; no SCAN or KEYS."""

    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.sets: dict[str, set[str]] = {}

    async def setex(self, key: str, ttl: int, value: str) -> None:
        self.strings[key] = value
        self.ttls[key] = ttl

    async def delete(self, key: str) -> None:
        self.strings.pop(key, None)

    async def sadd(self, key: str, *members: str) -> None:
        self.sets.setdefault(key, set()).update(members)

    async def srem(self, key: str, *members: str) -> None:
        self.sets.get(key, set()).difference_update(members)

    async def smembers(self, key: str) -> set[str]:
        return set(self.sets.get(key, set()))

    async def mget(self, keys: list[str]) -> list[str | None]:
        return [self.strings.get(key) for key in keys]

    def pipeline(self, *, transaction: bool) -> _Pipeline:
        assert transaction
        return _Pipeline(self)

    def expire(self, key: str) -> None:
        self.strings.pop(key)


def _fake() -> tuple[_Redis, Redis]:
    fake = _Redis()
    return fake, cast(Redis, fake)


async def _record(redis: Redis, user_id: str, prefix: str) -> None:
    await record_watch_session(
        redis, user_id=user_id, user_name=f"{user_id} name", prefix=prefix, session_id=f"{user_id}-session",
    )


@pytest.mark.asyncio
async def test_recorded_sessions_are_listed_and_expire_with_their_key():
    fake, redis = _fake()
    await _record(redis, "u1", "apps/one")
    await _record(redis, "u2", "apps/two")

    listed = await active_watch_sessions(redis)

    assert sorted((s["user_id"], s["prefix"], s["session_id"]) for s in listed) == [
        ("u1", "apps/one", "u1-session"), ("u2", "apps/two", "u2-session"),
    ]
    assert set(fake.ttls.values()) == {WATCH_SESSION_TTL_SECONDS}


@pytest.mark.asyncio
async def test_an_expired_session_is_not_listed_and_leaves_the_index():
    fake, redis = _fake()
    await _record(redis, "u1", "apps/one")
    await _record(redis, "u2", "apps/two")
    fake.expire("bifrost:watch:u1:apps/one")

    listed = await active_watch_sessions(redis)

    assert [s["user_id"] for s in listed] == ["u2"]
    assert fake.sets[watch_sessions._SESSION_INDEX_KEY] == {"bifrost:watch:u2:apps/two"}


@pytest.mark.asyncio
async def test_an_ended_session_is_not_listed():
    fake, redis = _fake()
    await _record(redis, "u1", "apps/one")

    await end_watch_session(redis, user_id="u1", prefix="apps/one")

    assert await active_watch_sessions(redis) == []
    assert fake.sets[watch_sessions._SESSION_INDEX_KEY] == set()


@pytest.mark.asyncio
async def test_a_heartbeat_indexes_a_session_again():
    fake, redis = _fake()
    await _record(redis, "u1", "apps/one")
    fake.sets[watch_sessions._SESSION_INDEX_KEY].clear()

    await _record(redis, "u1", "apps/one")

    assert [s["user_id"] for s in await active_watch_sessions(redis)] == ["u1"]


def test_the_index_is_outside_the_session_key_pattern():
    # An API from before the index scans ``bifrost:watch:*`` and reads each
    # match as a string; the set must not be one of them.
    assert not fnmatchcase(watch_sessions._SESSION_INDEX_KEY, f"{watch_sessions._SESSION_KEY_PREFIX}*")
