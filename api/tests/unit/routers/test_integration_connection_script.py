"""The connectivity script treats integration inputs as data."""

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from bifrost import integrations
from src.routers.integrations import _TEST_INTEGRATION_CODE
from src.services.execution.engine import _script_to_callable


@pytest.mark.asyncio
async def test_connection_script_receives_exact_inputs(monkeypatch):
    name = 'Integration "quoted"\nsecond line'
    endpoint = '/status?query="quoted"'
    org_id = "00000000-0000-0000-0000-000000000001"
    get_integration = AsyncMock(return_value=SimpleNamespace(
        config={"base_url": "https://example.invalid"}, oauth=None
    ))
    monkeypatch.setattr(integrations, "get", get_integration)
    get = AsyncMock(return_value=SimpleNamespace(status_code=200))
    client = AsyncMock()
    client.__aenter__.return_value.get = get
    monkeypatch.setattr(httpx, "AsyncClient", lambda: client)

    script = _script_to_callable(
        base64.b64encode(_TEST_INTEGRATION_CODE.encode()).decode(), "connection_test"
    )
    result = await script(None, integration_name=name, endpoint=endpoint, org_id=org_id)

    get_integration.assert_awaited_once_with(name, org_id)
    get.assert_awaited_once_with(
        f"https://example.invalid{endpoint}", headers={}, timeout=30.0
    )
    assert result["success"] is True
