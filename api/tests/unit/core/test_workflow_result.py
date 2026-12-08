"""Compatibility with the workflow result encoders on main."""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from pydantic import BaseModel

from src.core.redis_client import RedisClient
from src.repositories.executions import _make_json_safe


class ResultChoice(Enum):
    FIRST = "first"


@dataclass
class ResultData:
    number: int


class ResultModel(BaseModel):
    number: int


@pytest.mark.parametrize(
    "value",
    [
        b"\xff", b"abc", {1, 2}, datetime(2026, 1, 2, tzinfo=timezone.utc),
        Decimal("10.25"), UUID(int=42), ResultChoice.FIRST, ResultData(42),
        ResultModel(number=42), {None: "a", "None": "b"},
        {None: "a\x00b", "null": "keep"},
        {r"\u0000": r"\\\u0000"}, {"null": "a\x00b", None: "keep"},
    ],
    ids=[
        "binary", "ascii", "set", "utc-datetime", "decimal", "uuid", "enum",
        "dataclass", "pydantic", "mixed-keys", "overwritten-nul",
        "literal-escapes", "nul-overwritten-by-none",
    ],
)
async def test_preserves_storage_and_sync_bytes(value):
    db_bytes = json.dumps(json.loads(json.dumps(value, default=str))).encode()
    sync_bytes = json.dumps(
        {"status": "Success", "result": value, "error": None, "error_type": None, "duration_ms": None},
        default=str,
    ).encode()

    redis = RedisClient()
    wire = AsyncMock()
    redis._redis = wire
    await redis.push_result("test", status="Success", result=value)

    assert json.dumps(_make_json_safe(value)).encode() == db_bytes
    assert wire.rpush.await_args.args[1].encode() == sync_bytes
