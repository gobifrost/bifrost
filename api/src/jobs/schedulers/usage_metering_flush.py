"""Flush buffered resource activity into durable daily reporting facts."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, cast
from uuid import UUID, uuid4

import redis.asyncio as aioredis
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from src.core.database import get_db_context
from src.models.orm.usage_metering import (
    ResourceActivityActorDaily,
    ResourceActivityDaily,
    UsageMeteringFlushReceipt,
)
from src.services.usage_metering import (
    USAGE_METERING_ACTIVITY_KEY_PREFIX,
    _close_redis,
    _get_redis,
    decode_activity_field,
)

logger = logging.getLogger(__name__)

# 500 rows stays well below PostgreSQL's 32k bind limit.
_INSERT_CHUNK_SIZE = 500
_BATCH_TOKEN_FIELD = "_usage_metering_batch_token"


async def _stage_day_key(
    redis: aioredis.Redis, day: date
) -> tuple[str, str, dict[str, str]] | None:
    """Move one immutable day batch to a stable recovery key."""
    key = f"{USAGE_METERING_ACTIVITY_KEY_PREFIX}{day.isoformat()}"
    stage_key = f"{key}:staged"
    values = await redis.hgetall(stage_key)  # type: ignore[return-value]
    if not values:
        try:
            moved = await redis.renamenx(key, stage_key)
        except aioredis.ResponseError as exc:
            if "no such key" not in str(exc).lower():
                raise
            moved = False
        if not moved:
            values = await redis.hgetall(stage_key)  # type: ignore[return-value]
            if not values:
                return None
        else:
            values = await redis.hgetall(stage_key)  # type: ignore[return-value]
            if not values:
                return None
    batch_token = values.get(_BATCH_TOKEN_FIELD)
    if batch_token is None:
        proposed = uuid4().hex
        if await cast(
            Awaitable[bool], redis.hsetnx(stage_key, _BATCH_TOKEN_FIELD, proposed)
        ):
            batch_token = proposed
        else:
            batch_token = await cast(
                Awaitable[str | None], redis.hget(stage_key, _BATCH_TOKEN_FIELD)
            )
    if not batch_token:
        raise RuntimeError(f"Usage-metering staged batch lacks a token: {stage_key}")
    return stage_key, batch_token, values


def _receipt_digest(values: dict[str, str]) -> str:
    canonical = json.dumps(
        sorted(
            (key, value) for key, value in values.items() if key != _BATCH_TOKEN_FIELD
        ),
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _chunks(
    rows: list[dict[str, Any]], size: int = _INSERT_CHUNK_SIZE
) -> Iterator[list[dict[str, Any]]]:
    for offset in range(0, len(rows), size):
        yield rows[offset : offset + size]


def _parse_day(
    day: date, values: dict[str, str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    metrics: dict[str, dict[str, Any]] = {}
    actors: list[dict[str, Any]] = []
    counters = {
        "r": "read_count",
        "w": "write_count",
        "o": "open_count",
        "q": "query_count",
        "m": "matched_count",
    }
    high_waters = {"lr": "last_read_at", "lw": "last_write_at", "lo": "last_open_at"}
    for raw_key, raw_value in values.items():
        encoded, separator, code = raw_key.rpartition("|")
        if not separator:
            logger.debug("Dropping malformed usage-metering field %r", raw_key)
            continue
        try:
            identity = decode_activity_field(encoded)
            organization_id = (
                UUID(identity["organization_id"])
                if identity["organization_id"]
                else None
            )
            solution_id = (
                UUID(identity["solution_id"]) if identity["solution_id"] else None
            )
        except (ValueError, TypeError):
            logger.debug("Dropping malformed usage-metering identity")
            continue
        row = metrics.setdefault(
            encoded,
            {
                "day": day,
                "resource_type": identity["resource_type"],
                "resource_id": identity["resource_id"],
                "scope_key": identity["scope_key"],
                "organization_id": organization_id,
                "solution_id": solution_id,
                "read_count": 0,
                "write_count": 0,
                "open_count": 0,
                "query_count": 0,
                "matched_count": 0,
                "last_read_at": None,
                "last_write_at": None,
                "last_open_at": None,
            },
        )
        if code in counters:
            try:
                row[counters[code]] += int(raw_value)
            except ValueError:
                logger.debug("Dropping non-integer usage-metering count")
        elif code in high_waters:
            try:
                observed = datetime.fromisoformat(raw_value)
            except ValueError:
                continue
            column = high_waters[code]
            if row[column] is None or observed > row[column]:
                row[column] = observed
        elif code.startswith("a:") and len(code) == 66:
            actors.append(
                {
                    "day": day,
                    "resource_type": identity["resource_type"],
                    "resource_id": identity["resource_id"],
                    "scope_key": identity["scope_key"],
                    "actor_fingerprint": code[2:],
                }
            )
    return list(metrics.values()), actors


async def _upsert_day(
    db: Any, rows: list[dict[str, Any]], actors: list[dict[str, Any]]
) -> int:
    for chunk in _chunks(rows):
        statement = pg_insert(ResourceActivityDaily).values(chunk)
        excluded = statement.excluded
        await db.execute(
            statement.on_conflict_do_update(
                index_elements=["day", "resource_type", "resource_id", "scope_key"],
                set_={
                    "read_count": ResourceActivityDaily.read_count
                    + excluded.read_count,
                    "write_count": ResourceActivityDaily.write_count
                    + excluded.write_count,
                    "open_count": ResourceActivityDaily.open_count
                    + excluded.open_count,
                    "query_count": ResourceActivityDaily.query_count
                    + excluded.query_count,
                    "matched_count": ResourceActivityDaily.matched_count
                    + excluded.matched_count,
                    "last_read_at": func.coalesce(
                        func.greatest(
                            ResourceActivityDaily.last_read_at, excluded.last_read_at
                        ),
                        ResourceActivityDaily.last_read_at,
                        excluded.last_read_at,
                    ),
                    "last_write_at": func.coalesce(
                        func.greatest(
                            ResourceActivityDaily.last_write_at, excluded.last_write_at
                        ),
                        ResourceActivityDaily.last_write_at,
                        excluded.last_write_at,
                    ),
                    "last_open_at": func.coalesce(
                        func.greatest(
                            ResourceActivityDaily.last_open_at, excluded.last_open_at
                        ),
                        ResourceActivityDaily.last_open_at,
                        excluded.last_open_at,
                    ),
                    "updated_at": func.now(),
                },
            )
        )
    if actors:
        for chunk in _chunks(actors):
            await db.execute(
                pg_insert(ResourceActivityActorDaily)
                .values(chunk)
                .on_conflict_do_nothing()
            )
        keys = [
            (row["day"], row["resource_type"], row["resource_id"], row["scope_key"])
            for row in rows
        ]
        if keys:
            actor_counts = (
                select(
                    ResourceActivityActorDaily.day,
                    ResourceActivityActorDaily.resource_type,
                    ResourceActivityActorDaily.resource_id,
                    ResourceActivityActorDaily.scope_key,
                    func.count().label("count"),
                )
                .where(
                    tuple_(
                        ResourceActivityActorDaily.day,
                        ResourceActivityActorDaily.resource_type,
                        ResourceActivityActorDaily.resource_id,
                        ResourceActivityActorDaily.scope_key,
                    ).in_(keys)
                )
                .group_by(
                    ResourceActivityActorDaily.day,
                    ResourceActivityActorDaily.resource_type,
                    ResourceActivityActorDaily.resource_id,
                    ResourceActivityActorDaily.scope_key,
                )
                .subquery()
            )
            await db.execute(
                update(ResourceActivityDaily)
                .where(
                    ResourceActivityDaily.day == actor_counts.c.day,
                    ResourceActivityDaily.resource_type == actor_counts.c.resource_type,
                    ResourceActivityDaily.resource_id == actor_counts.c.resource_id,
                    ResourceActivityDaily.scope_key == actor_counts.c.scope_key,
                )
                .values(distinct_actor_count=actor_counts.c.count)
            )
    return len(rows)


async def _apply_staged_batch(
    db: Any, day: date, stage_key: str, batch_token: str, values: dict[str, str]
) -> int:
    digest = _receipt_digest(values)
    receipt = await db.get(UsageMeteringFlushReceipt, batch_token)
    if receipt is not None:
        if receipt.payload_sha256 != digest:
            raise RuntimeError(f"Usage-metering staged payload changed: {stage_key}")
        return 0
    rows, actors = _parse_day(day, values)
    count = await _upsert_day(db, rows, actors)
    db.add(
        UsageMeteringFlushReceipt(
            batch_token=batch_token, stage_key=stage_key, payload_sha256=digest
        )
    )
    return count


async def flush_usage_metering_activity() -> int:
    """Durably flush today and yesterday without losing a Redis batch on failure."""
    today = datetime.now(timezone.utc).date()
    redis = await _get_redis()
    count = 0
    try:
        for day in (today - timedelta(days=1), today):
            staged = await _stage_day_key(redis, day)
            if staged is None:
                continue
            stage_key, batch_token, values = staged
            async with get_db_context() as db:
                count += await _apply_staged_batch(
                    db, day, stage_key, batch_token, values
                )
            # The DB transaction, including its receipt, commits before Redis ack.
            await redis.delete(stage_key)
    finally:
        await _close_redis(redis)
    return count
