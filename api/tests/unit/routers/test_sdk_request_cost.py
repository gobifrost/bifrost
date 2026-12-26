"""What one SDK request costs the API: statements, round trips, token decodes.

A run sends a dozen of these requests, and one API process serves every run,
so each extra statement or Redis round trip is paid thousands of times. The
counts are for a warm request through the whole application. A change that
raises one is a decision to make here, not a surprise in a load test.

The authority statement is in every list on purpose: each request reads the
epoch and the run's liveness, and none of it is kept for the next request.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
import redis.asyncio.client as redis_client
from jwt.api_jws import PyJWS
from sqlalchemy import delete, event, text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.requests import Request

from src.core import auth
from src.core.cache.redis_client import close_shared_redis, initialize_shared_redis
from src.core.database import get_engine
from src.core.module_cache import invalidate_module, set_module
from src.main import app
from src.models.enums import ConfigType, ExecutionStatus
from src.models.orm.audit import AuditLog
from src.models.orm.config import Config
from src.models.orm.executions import Execution
from src.models.orm.tables import Document, Table
from src.services.authorization import tokens
from src.services.authorization.tokens import RuntimeSubject, issue_access_token
from tests.unit.authorization.committed_runs import committed_world

_ANY_WORKFLOW = {
    "policies": [
        {"name": "full", "actions": ["create", "read"], "when": {"authority": "platform_admin"}},
    ]
}


@dataclass
class Cost:
    """What the application did between two points."""

    tables: list[str] = field(default_factory=list)
    transactions: int = 0
    redis: list[str] = field(default_factory=list)
    token_decodes: int = 0
    claims_parses: int = 0


@dataclass
class Run:
    """A live run, its token, and what it can call."""

    execution_id: UUID
    client: httpx.AsyncClient
    module: str
    config_key: str
    table: str
    organization_id: UUID

    async def call(self, name: str) -> httpx.Response:
        documents = f"/api/tables/{self.table}/documents"
        scope = {"scope": str(self.organization_id)}
        method, path, kwargs = {
            "source": ("GET", f"/api/sdk/modules/modules/{self.module}.py", {}),
            "resolve": ("GET", "/api/sdk/modules-resolve", {"params": {"name": f"modules.{self.module}"}}),
            "config": ("POST", "/api/sdk/config/get", {"json": {"key": self.config_key}}),
            "query": ("POST", f"{documents}/query", {"params": scope, "json": {"limit": 5}}),
            "insert": ("POST", documents, {"params": scope, "json": {"data": {"n": 1}}}),
            "log": (
                "POST",
                "/api/sdk/runtime/logs",
                {"json": {"level": "INFO", "message": "m", "timestamp": "2026-01-01T00:00:00+00:00"}},
            ),
        }[name]
        response = await self.client.request(method, path, **kwargs)
        assert response.is_success, (name, response.status_code, response.text)
        return response


@pytest_asyncio.fixture
async def run(async_engine: AsyncEngine) -> AsyncIterator[Run]:
    module, config_key = f"cost_{uuid4().hex[:8]}", f"cost_{uuid4().hex[:8]}"
    # As the API's lifespan does; without it each use opens and pings a client.
    await initialize_shared_redis()
    async with committed_world(async_engine) as world:
        organization = await world.organization()
        person = await world.person(organization)
        workflow = await world.workflow(organization, permission_mode="full")
        execution = await world.execution(run_user=person, workflow=workflow, organization=organization)
        table = await world._add(
            Table(name=f"cost_{uuid4().hex[:8]}", organization_id=organization.id, access=_ANY_WORKFLOW)
        )
        await world._add(
            Config(
                key=config_key, value={"value": "v"}, config_type=ConfigType.STRING,
                organization_id=organization.id, updated_by="cost-test",
            )
        )
        await world.session.commit()
        await set_module(f"modules/{module}.py", "VALUE = 1\n", "hash")
        token = (await issue_access_token(RuntimeSubject("workflow_execution", execution.id))).token
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as client:
            try:
                yield Run(execution.id, client, module, config_key, table.name, organization.id)
            finally:
                await invalidate_module(f"modules/{module}.py")
                await world.session.execute(delete(Document).where(Document.table_id == table.id))
                await world.session.execute(delete(AuditLog).where(AuditLog.execution_id == execution.id))
                await world.session.commit()
                await close_shared_redis()


@asynccontextmanager
async def _measured(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Cost]:
    cost = Cost()

    def statement(_conn, _cursor, sql: str, *_rest: Any) -> None:
        cost.tables.append(sql)

    def begin(_conn) -> None:
        cost.transactions += 1

    execute_command, execute = redis_client.Redis.execute_command, redis_client.Pipeline.execute
    decode, parse = PyJWS.decode_complete, tokens.parse_runtime_claims

    async def command(self, *args: Any, **options: Any) -> Any:
        cost.redis.append(str(args[0]))
        return await execute_command(self, *args, **options)

    async def pipeline(self, *args: Any, **options: Any) -> Any:
        cost.redis.append("+".join(str(queued[0][0]) for queued in self.command_stack))
        return await execute(self, *args, **options)

    def counted_decode(self, *args: Any, **options: Any) -> Any:
        cost.token_decodes += 1
        return decode(self, *args, **options)

    def counted_parse(payload: dict[str, Any]) -> Any:
        cost.claims_parses += 1
        return parse(payload)

    engine = get_engine().sync_engine
    with monkeypatch.context() as patched:
        patched.setattr(redis_client.Redis, "execute_command", command)
        patched.setattr(redis_client.Pipeline, "execute", pipeline)
        patched.setattr(PyJWS, "decode_complete", counted_decode)
        patched.setattr(tokens, "parse_runtime_claims", counted_parse)
        patched.setattr(auth, "parse_runtime_claims", counted_parse)
        event.listen(engine, "before_cursor_execute", statement)
        event.listen(engine, "begin", begin)
        try:
            yield cost
        finally:
            event.remove(engine, "before_cursor_execute", statement)
            event.remove(engine, "begin", begin)


def _reads(sql: str) -> str:
    """The table a statement is about, which is enough to name it."""
    for table in ("authz_versions", "user_roles", "documents", "tables", "audit_logs"):
        if table in sql:
            return ("count " if "count(" in sql else "") + table
    return sql


@pytest.mark.parametrize(
    ("name", "statements", "redis"),
    [
        ("source", ["authz_versions"], ["GET", "HINCRBY+EXPIRE"]),
        ("resolve", ["authz_versions"], ["EVAL+EVAL", "GET", "HINCRBY+EXPIRE"]),
        ("config", ["authz_versions"], ["MGET", "HMGET", "HINCRBY+EXPIRE"]),
        ("log", ["authz_versions"], ["XADD+EXPIRE", "PUBLISH", "HINCRBY+EXPIRE"]),
        (
            "query",
            ["authz_versions", "tables", "user_roles", "count documents", "documents"],
            ["EVAL", "HINCRBY+EXPIRE", "EVAL"],
        ),
        ("insert", ["authz_versions", "tables", "user_roles", "documents"], ["EVAL", "PUBLISH", "HINCRBY+EXPIRE", "EVAL"]),
    ],
)
async def test_the_cost_of_a_warm_request(
    run: Run, monkeypatch: pytest.MonkeyPatch, name: str, statements: list[str], redis: list[str]
) -> None:
    # The first request fills the caches and writes the run's one access
    # check of each kind.
    await run.call(name)

    async with _measured(monkeypatch) as cost:
        await run.call(name)

    assert [_reads(sql) for sql in cost.tables] == statements
    assert cost.transactions == 1
    assert cost.redis == redis
    # The middleware and the auth dependency share one verification.
    assert (cost.token_decodes, cost.claims_parses) == (1, 1)


@pytest.mark.parametrize("name", ["source", "resolve", "config", "log", "query", "insert"])
async def test_every_request_sees_the_run_end(run: Run, async_engine: AsyncEngine, name: str) -> None:
    """Reusing the parsed claims and the built statement keeps no authority."""
    await run.call(name)

    async with async_engine.begin() as connection:
        await connection.execute(
            Execution.__table__.update()
            .where(Execution.__table__.c.id == run.execution_id)
            .values(status=ExecutionStatus.SUCCESS)
        )

    with pytest.raises(AssertionError, match="401"):
        await run.call(name)


async def test_every_request_sees_an_epoch_change(run: Run, async_engine: AsyncEngine) -> None:
    await run.call("config")

    async with async_engine.begin() as connection:
        await connection.execute(text("SELECT authz_epoch_bump_once()"))

    response = await run.client.post("/api/sdk/config/get", json={"key": run.config_key})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == auth.REFRESH_REQUIRED_CHALLENGE


async def test_claims_are_reused_only_for_the_token_they_came_from() -> None:
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "state": {}})
    request.state.runtime_claims_token = "another token"
    request.state.runtime_claims = object()

    # Parsed itself, and refused for its missing claims.
    assert await auth._authenticate_runtime_payload(request, "this token", {"ver": 1}, AsyncMock()) is None
