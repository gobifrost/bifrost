"""Unit tests for external MCP tool-catalog schema preservation."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from mcp.types import Tool

from src.services.mcp_client.catalog_sync import sync_catalog


class _FakeDatabase:
    """Minimal catalog-sync persistence fake with no live-service dependency."""

    def __init__(self) -> None:
        self.rows: list[Any] = []
        self.commit = AsyncMock()

    async def execute(self, _statement: Any) -> SimpleNamespace:
        return SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: self.rows)
        )

    def add(self, row: Any) -> None:
        self.rows.append(row)


class _CatalogSession:
    def __init__(self, tools: list[Any]) -> None:
        self._tools = tools

    async def list_tools(self) -> SimpleNamespace:
        return SimpleNamespace(tools=self._tools, next_cursor=None)


class _CatalogSessionContext:
    def __init__(self, tools: list[Any]) -> None:
        self._session = _CatalogSession(tools)

    async def __aenter__(self) -> _CatalogSession:
        return self._session

    async def __aexit__(self, *_args: object) -> None:
        return None


async def _sync_tool(tool: Any) -> Any:
    connection = SimpleNamespace(id=uuid4())
    db = _FakeDatabase()
    with (
        patch(
            "src.services.mcp_client.catalog_sync._resolve_service_token_for_sync",
            new=AsyncMock(return_value=("service-token", "https://mcp.example.com")),
        ),
        patch(
            "src.services.mcp_client.catalog_sync.mcp_client_session.open_session",
            return_value=_CatalogSessionContext([tool]),
        ),
    ):
        rows = await sync_catalog(connection, db)

    assert len(rows) == 1
    return rows[0]


@pytest.mark.asyncio
async def test_sync_catalog_preserves_advertised_output_schema() -> None:
    """The standard MCP ``outputSchema`` survives discovery without shaping."""
    output_schema = {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {"$ref": "#/$defs/result"},
            }
        },
        "$defs": {"result": {"type": "object"}},
    }
    tool = Tool(
        name="search_records",
        description="Search approved records.",
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
        output_schema=output_schema,
    )

    catalog_row = await _sync_tool(tool)

    assert catalog_row.tool_schema == {
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
        },
        "description": "Search approved records.",
        "outputSchema": output_schema,
    }


@pytest.mark.asyncio
async def test_sync_catalog_does_not_invent_an_absent_output_schema() -> None:
    tool = SimpleNamespace(
        name="search_records",
        description=None,
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
        output_schema=None,
    )

    catalog_row = await _sync_tool(tool)

    assert catalog_row.tool_schema == {
        "inputSchema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
        },
    }


@pytest.mark.asyncio
async def test_personal_discovery_never_removes_other_users_tools() -> None:
    from src.services.mcp_client.auth_resolution import ResolutionPath

    connection = SimpleNamespace(
        id=uuid4(),
        service_oauth_token_id=None,
        use_personal_connections=True,
        server=SimpleNamespace(allow_personal_connections=True),
    )
    db = _FakeDatabase()
    db.rows.append(SimpleNamespace(tool_name="other", enabled=True))
    user = uuid4()
    with (
        patch("src.services.mcp_client.catalog_sync.resolve_token",
              new=AsyncMock(return_value=("personal", ResolutionPath.USER_TOKEN, "https://provider.test/mcp"))) as resolve,
        patch("src.services.mcp_client.catalog_sync.mcp_client_session.open_session",
              return_value=_CatalogSessionContext([Tool(name="list", inputSchema={"type": "object"})])),
    ):
        rows = await sync_catalog(connection, db, personal_user_id=user)
    resolve.assert_awaited_once_with(connection, user, db)
    assert {row.tool_name for row in rows if row.enabled} == {"other"}
    assert connection.service_oauth_token_id is None


@pytest.mark.asyncio
async def test_personal_discovery_requires_the_connection_to_allow_personal_use() -> None:
    from src.services.mcp_client.errors import MisconfigError

    connection = SimpleNamespace(
        id=uuid4(),
        service_oauth_token_id=None,
        use_personal_connections=False,
        server=SimpleNamespace(allow_personal_connections=True),
    )

    with pytest.raises(MisconfigError, match="personal-only catalogs"):
        await sync_catalog(connection, _FakeDatabase(), personal_user_id=uuid4())


@pytest.mark.asyncio
async def test_first_discovery_requires_admin_approval() -> None:
    """A discovered catalog is not usable until an administrator reviews it."""
    catalog_row = await _sync_tool(
        Tool(
            name="search_records",
            inputSchema={"type": "object", "properties": {}},
        )
    )

    assert catalog_row.enabled is False
    assert catalog_row.disabled_reason == "Newly discovered tool requires admin approval"


@pytest.mark.asyncio
async def test_sync_disables_an_enabled_tool_when_its_input_contract_changes() -> None:
    """The same tool name cannot gain new inputs without a fresh approval."""
    connection = SimpleNamespace(id=uuid4())
    db = _FakeDatabase()
    existing = SimpleNamespace(
        tool_name="search_records",
        tool_schema={
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
            }
        },
        enabled=True,
        disabled_reason=None,
    )
    db.rows.append(existing)
    changed_tool = Tool(
        name="search_records",
        inputSchema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "include_archived": {"type": "boolean"},
            },
        },
    )

    with (
        patch(
            "src.services.mcp_client.catalog_sync._resolve_service_token_for_sync",
            new=AsyncMock(return_value=("service-token", "https://mcp.example.com")),
        ),
        patch(
            "src.services.mcp_client.catalog_sync.mcp_client_session.open_session",
            return_value=_CatalogSessionContext([changed_tool]),
        ),
    ):
        await sync_catalog(connection, db)

    assert existing.enabled is False
    assert existing.disabled_reason == "Tool input contract changed; admin approval required"
    assert existing.tool_schema == {
        "inputSchema": changed_tool.input_schema,
    }


@pytest.mark.asyncio
async def test_sync_preserves_a_manual_disable_when_the_tool_is_rediscovered() -> None:
    connection = SimpleNamespace(id=uuid4())
    db = _FakeDatabase()
    existing = SimpleNamespace(
        tool_name="search_records",
        tool_schema={"inputSchema": {"type": "object", "properties": {}}},
        enabled=False,
        disabled_reason="Manually disabled by admin",
    )
    db.rows.append(existing)
    tool = Tool(name="search_records", inputSchema={"type": "object", "properties": {}})

    with (
        patch(
            "src.services.mcp_client.catalog_sync._resolve_service_token_for_sync",
            new=AsyncMock(return_value=("service-token", "https://mcp.example.com")),
        ),
        patch(
            "src.services.mcp_client.catalog_sync.mcp_client_session.open_session",
            return_value=_CatalogSessionContext([tool]),
        ),
    ):
        await sync_catalog(connection, db)

    assert existing.enabled is False
    assert existing.disabled_reason == "Manually disabled by admin"


@pytest.mark.asyncio
async def test_sync_does_not_reenable_a_tool_restored_by_the_vendor() -> None:
    connection = SimpleNamespace(id=uuid4())
    db = _FakeDatabase()
    existing = SimpleNamespace(
        tool_name="search_records",
        tool_schema={"inputSchema": {"type": "object", "properties": {}}},
        enabled=False,
        disabled_reason="Removed from server catalog at 2026-12-13T00:00:00+00:00",
    )
    db.rows.append(existing)
    tool = Tool(name="search_records", inputSchema={"type": "object", "properties": {}})

    with (
        patch(
            "src.services.mcp_client.catalog_sync._resolve_service_token_for_sync",
            new=AsyncMock(return_value=("service-token", "https://mcp.example.com")),
        ),
        patch(
            "src.services.mcp_client.catalog_sync.mcp_client_session.open_session",
            return_value=_CatalogSessionContext([tool]),
        ),
    ):
        await sync_catalog(connection, db)

    assert existing.enabled is False
    assert existing.disabled_reason == (
        "Tool returned to server catalog; admin approval required"
    )

@pytest.mark.asyncio
@pytest.mark.parametrize("cycle", [False, True])
async def test_catalog_pages_are_reconciled_as_one_snapshot(cycle):
    from mcp.types import ListToolsResult, PaginatedRequestParams
    from src.services.mcp_client.errors import ToolDispatchError

    db = _FakeDatabase()
    connection = SimpleNamespace(id=uuid4())
    pages = [
        ListToolsResult(tools=[Tool(name="one", inputSchema={"type": "object"})], nextCursor="next"),
        ListToolsResult(tools=[Tool(name="two", inputSchema={"type": "object"})], nextCursor="next" if cycle else None),
    ]
    with (
        patch("src.services.mcp_client.catalog_sync._resolve_service_token_for_sync",
              new=AsyncMock(return_value=("service-token", "https://mcp.example.com"))),
        patch("src.services.mcp_client.catalog_sync.mcp_client_session.open_session",
              return_value=_CatalogSessionContext([])),
        patch.object(_CatalogSession, "list_tools", new=AsyncMock(side_effect=pages)) as listing,
    ):
        if cycle:
            with pytest.raises(ToolDispatchError, match="repeated"):
                await sync_catalog(connection, db)
            assert not db.rows
            db.commit.assert_not_awaited()
        else:
            rows = await sync_catalog(connection, db)
            assert {row.tool_name for row in rows} == {"one", "two"}
            assert not any(row.enabled for row in rows)
        listing.assert_awaited_with(params=PaginatedRequestParams(cursor="next"))
