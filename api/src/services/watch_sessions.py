"""CLI watch sessions, kept in Redis.

Each session is its own key, which expires ``WATCH_SESSION_TTL_SECONDS`` after
the session's last start or heartbeat. A set indexes those keys, so listing
reads the sessions directly instead of scanning the whole Redis keyspace.
"""

import json
from collections.abc import Awaitable
from datetime import datetime, timezone
from typing import Any, cast

from redis.asyncio import Redis

# Must be longer than the CLI heartbeat interval (WATCH_HEARTBEAT_SECONDS in
# bifrost.cli).
WATCH_SESSION_TTL_SECONDS = 120

_SESSION_KEY_PREFIX = "bifrost:watch:"
# Outside the session key pattern (``bifrost:watch:*``), which an API from
# before this index scans and reads as strings.
_SESSION_INDEX_KEY = "bifrost:watch-sessions"


def _session_key(user_id: str, prefix: str) -> str:
    return f"{_SESSION_KEY_PREFIX}{user_id}:{prefix}"


async def record_watch_session(
    redis: Redis,
    *,
    user_id: str,
    user_name: str,
    prefix: str,
    session_id: str,
) -> None:
    """Start a session, or extend it on a heartbeat."""
    key = _session_key(user_id, prefix)
    async with redis.pipeline(transaction=True) as pipeline:
        pipeline.setex(key, WATCH_SESSION_TTL_SECONDS, json.dumps({
            "user_id": user_id,
            "user_name": user_name,
            "prefix": prefix,
            "session_id": session_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
        }))
        pipeline.sadd(_SESSION_INDEX_KEY, key)
        await pipeline.execute()


async def end_watch_session(redis: Redis, *, user_id: str, prefix: str) -> None:
    key = _session_key(user_id, prefix)
    async with redis.pipeline(transaction=True) as pipeline:
        pipeline.delete(key)
        pipeline.srem(_SESSION_INDEX_KEY, key)
        await pipeline.execute()


async def active_watch_sessions(redis: Redis) -> list[dict[str, Any]]:
    """The sessions that have not expired, dropping expired ones from the index.

    A session that restarts between the read and the removal is indexed again
    by its next heartbeat."""
    keys = sorted(await cast(Awaitable[set[str]], redis.smembers(_SESSION_INDEX_KEY)))
    if not keys:
        return []
    values = await redis.mget(keys)
    expired = [key for key, value in zip(keys, values) if value is None]
    if expired:
        await cast(Awaitable[int], redis.srem(_SESSION_INDEX_KEY, *expired))
    return [json.loads(value) for value in values if value is not None]
