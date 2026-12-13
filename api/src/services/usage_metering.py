"""Best-effort request-path usage buffering for daily reporting facts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone
from typing import Awaitable, Literal, cast
from uuid import UUID

import redis.asyncio as aioredis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_settings
from src.core.redis_client import get_redis_client
from src.models.orm.solutions import Solution

logger = logging.getLogger(__name__)

USAGE_METERING_ACTIVITY_KEY_PREFIX = "bifrost:usage_metering:activity:"
ActivityKind = Literal["read", "write", "open", "query", "matched"]
_COUNTER_CODES: dict[ActivityKind, str] = {
    "read": "r",
    "write": "w",
    "open": "o",
    "query": "q",
    "matched": "m",
}
_HIGH_WATER_CODES: dict[ActivityKind, str] = {
    "read": "lr",
    "write": "lw",
    "open": "lo",
    "query": "lr",
    "matched": "lr",
}
_RECORD_ACTIVITY_SCRIPT = """
local current = redis.call('HGET', KEYS[1], ARGV[2])
if not current or current < ARGV[3] then
    redis.call('HSET', KEYS[1], ARGV[2], ARGV[3])
end
redis.call('HINCRBY', KEYS[1], ARGV[1], 1)
if ARGV[4] ~= '' then
    redis.call('HSET', KEYS[1], ARGV[4], '1')
end
return 1
"""


def activity_scope_key(
    *, organization_id: UUID | None, solution_id: UUID | None
) -> str:
    if solution_id is not None:
        return f"solution:{solution_id}"
    if organization_id is not None:
        return f"organization:{organization_id}"
    return "global"


def encode_activity_field(
    *,
    resource_type: str,
    resource_id: str,
    organization_id: UUID | None,
    solution_id: UUID | None,
) -> str:
    payload = {
        "resource_type": resource_type,
        "resource_id": resource_id,
        "scope_key": activity_scope_key(
            organization_id=organization_id, solution_id=solution_id
        ),
        "organization_id": str(organization_id) if organization_id else None,
        "solution_id": str(solution_id) if solution_id else None,
    }
    return (
        base64.urlsafe_b64encode(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )
        .decode()
        .rstrip("=")
    )


def decode_activity_field(field: str) -> dict[str, str | None]:
    padding = "=" * (-len(field) % 4)
    value = json.loads(base64.urlsafe_b64decode(field + padding))
    if (
        not {
            "resource_type",
            "resource_id",
            "scope_key",
            "organization_id",
            "solution_id",
        }
        <= value.keys()
    ):
        raise ValueError("Malformed usage-metering field")
    return value


async def _get_redis() -> aioredis.Redis:
    """Use the process-wide Redis pool for request and worker metering."""
    return await get_redis_client()._get_redis()


async def _close_redis(redis: aioredis.Redis) -> None:
    """Keep the process-wide metering pool alive for subsequent operations."""


def _actor_fingerprint(actor_id: UUID | str) -> str:
    return hmac.new(
        get_settings().secret_key.encode(), str(actor_id).encode(), hashlib.sha256
    ).hexdigest()


async def record_resource_activity(
    *,
    resource_type: Literal["table", "knowledge_namespace", "app", "file"],
    resource_id: str,
    organization_id: UUID | None,
    solution_id: UUID | None = None,
    kind: ActivityKind,
    actor_id: UUID | str | None = None,
) -> None:
    """Buffer a completed operation without turning telemetry loss into user failure."""
    now = datetime.now(timezone.utc)
    encoded = encode_activity_field(
        resource_type=resource_type,
        resource_id=resource_id,
        organization_id=organization_id,
        solution_id=solution_id,
    )
    key = f"{USAGE_METERING_ACTIVITY_KEY_PREFIX}{now.date().isoformat()}"
    try:
        redis = await _get_redis()
        high_water = _HIGH_WATER_CODES[kind]
        await cast(
            Awaitable[int],
            redis.eval(
                _RECORD_ACTIVITY_SCRIPT,
                1,
                key,
                f"{encoded}|{_COUNTER_CODES[kind]}",
                f"{encoded}|{high_water}",
                now.isoformat(),
                f"{encoded}|a:{_actor_fingerprint(actor_id)}" if actor_id else "",
            ),
        )
    except Exception:
        logger.warning("Usage metering buffer unavailable", exc_info=True)


async def resolve_metering_organization_id(
    db: AsyncSession,
    *,
    organization_id: UUID | None,
    solution_id: UUID | None,
) -> tuple[bool, UUID | None]:
    """Resolve solution-tier ownership and fail closed on contradictory rows."""
    if solution_id is None:
        return True, organization_id
    solution = (
        await db.execute(
            select(Solution.organization_id).where(Solution.id == solution_id)
        )
    ).one_or_none()
    if solution is None:
        return False, None
    solution_organization_id = solution[0]
    if organization_id is not None and organization_id != solution_organization_id:
        return False, None
    return True, solution_organization_id


async def record_table_read(
    table_id: UUID,
    organization_id: UUID | None,
    solution_id: UUID | None,
    actor_id: UUID | str | None,
    *,
    db: AsyncSession,
) -> None:
    include, metered_organization_id = await resolve_metering_organization_id(
        db, organization_id=organization_id, solution_id=solution_id
    )
    if not include:
        return
    await record_resource_activity(
        resource_type="table",
        resource_id=str(table_id),
        organization_id=metered_organization_id,
        solution_id=solution_id,
        kind="read",
        actor_id=actor_id,
    )


async def record_table_write(
    table_id: UUID,
    organization_id: UUID | None,
    solution_id: UUID | None,
    actor_id: UUID | str | None,
    *,
    db: AsyncSession,
) -> None:
    include, metered_organization_id = await resolve_metering_organization_id(
        db, organization_id=organization_id, solution_id=solution_id
    )
    if not include:
        return
    await record_resource_activity(
        resource_type="table",
        resource_id=str(table_id),
        organization_id=metered_organization_id,
        solution_id=solution_id,
        kind="write",
        actor_id=actor_id,
    )


async def record_knowledge_search(
    namespace: str,
    organization_id: UUID | None,
    actor_id: UUID | str | None,
    *,
    matched: bool,
) -> None:
    await record_resource_activity(
        resource_type="knowledge_namespace",
        resource_id=namespace,
        organization_id=organization_id,
        kind="query",
        actor_id=actor_id,
    )
    if matched:
        await record_resource_activity(
            resource_type="knowledge_namespace",
            resource_id=namespace,
            organization_id=organization_id,
            kind="matched",
            actor_id=actor_id,
        )


async def record_file_activity(
    location: str,
    organization_id: UUID | None,
    solution_id: UUID | None,
    actor_id: UUID | str | None,
    *,
    kind: Literal["read", "write"],
    db: AsyncSession,
) -> None:
    include, metered_organization_id = await resolve_metering_organization_id(
        db, organization_id=organization_id, solution_id=solution_id
    )
    if not include:
        return
    await record_resource_activity(
        resource_type="file",
        resource_id=location,
        organization_id=metered_organization_id,
        solution_id=solution_id,
        kind=kind,
        actor_id=actor_id,
    )


async def record_app_open(
    db: AsyncSession,
    app_id: UUID,
    organization_id: UUID | None,
    solution_id: UUID | None,
    actor_id: UUID | str | None,
    *,
    session_id: str | None,
) -> None:
    """Count at most one production launch for an App in one browser tab."""
    if not session_id or len(session_id) > 128:
        return
    try:
        redis = await _get_redis()
        accepted = await cast(
            Awaitable[bool | None],
            redis.set(
                f"bifrost:usage_metering:app-open:{app_id}:{session_id}",
                "1",
                nx=True,
                ex=86_400,
            ),
        )
    except Exception:
        logger.warning("App launch metering dedupe unavailable", exc_info=True)
        return
    if accepted:
        include, organization_id = await resolve_metering_organization_id(
            db, organization_id=organization_id, solution_id=solution_id
        )
        if not include:
            return
        await record_resource_activity(
            resource_type="app",
            resource_id=str(app_id),
            organization_id=organization_id,
            solution_id=solution_id,
            kind="open",
            actor_id=actor_id,
        )
