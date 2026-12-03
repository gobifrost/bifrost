"""MCP App authoring only exposes the standalone V2 lifecycle."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from src.services.mcp_server.tools.apps import bifrost_app_create, get_app_schema


@pytest.mark.asyncio
async def test_mcp_app_create_rejects_legacy_inline_model() -> None:
    result = await bifrost_app_create(
        SimpleNamespace(),
        name="Legacy App",
        app_model=cast(Any, "inline_v1"),
    )

    assert result.is_error
    assert "standalone_v2 Apps only" in str(result.structured_content)


@pytest.mark.asyncio
async def test_mcp_app_schema_directs_v2_authors_to_bind_and_deploy() -> None:
    result = await get_app_schema(SimpleNamespace())
    schema = (result.structured_content or {})["schema"]

    assert "bifrost app bind" in schema
    assert "bifrost app deploy" in schema
    assert "code_create_file" not in schema
