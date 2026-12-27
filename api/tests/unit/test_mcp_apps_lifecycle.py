"""MCP App authoring only exposes the standalone V2 lifecycle."""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from src.services.mcp_server.tools.apps import bifrost_app_create


@pytest.mark.asyncio
async def test_mcp_app_create_rejects_legacy_inline_model() -> None:
    result = await bifrost_app_create(
        SimpleNamespace(),
        name="Legacy App",
        app_model=cast(Any, "inline_v1"),
    )

    assert result.is_error
    assert "standalone_v2 Apps only" in str(result.structured_content)
