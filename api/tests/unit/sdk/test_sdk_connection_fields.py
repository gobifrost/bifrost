"""Connection-field SDK management stays on narrow authorized routes."""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
import httpx
import pytest


def _response(payload: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json=payload,
        request=httpx.Request("GET", "http://engine.local/api/mcp-connections/example"),
    )


@pytest.mark.asyncio
async def test_mcp_inspection_and_override_update_use_engine_request() -> None:
    """The SDK exposes provenance without returning effective field values."""
    from bifrost.connections import connections

    connection_id = uuid4()
    payload = {
        "connection_field_overrides": {"tenant_id": "tenant-a"},
        "connection_field_sources": [
            {"key": "tenant_id", "label": "Tenant ID", "managed": True, "source": "override"}
        ],
    }
    client = AsyncMock()
    client.engine_request = AsyncMock(side_effect=[_response(payload), _response(payload)])

    with patch("bifrost.connections.get_client", return_value=client):
        inspected = await connections.get_mcp(connection_id)
        updated = await connections.update_mcp(connection_id, {"tenant_id": "tenant-a"})

    assert inspected.connection_field_overrides == {"tenant_id": "tenant-a"}
    assert inspected.connection_field_sources[0].source == "override"
    assert updated == inspected
    assert [call.args for call in client.engine_request.await_args_list] == [
        ("POST", "/api/sdk/connection-fields/mcp/get"),
        ("POST", "/api/sdk/connection-fields/mcp/update"),
    ]
    assert client.engine_request.await_args_list[0].kwargs == {
        "json": {"connection_id": str(connection_id)},
    }
    assert client.engine_request.await_args_list[1].kwargs == {
        "json": {
            "connection_id": str(connection_id),
            "connection_field_overrides": {"tenant_id": "tenant-a"},
        },
    }


@pytest.mark.asyncio
async def test_mapping_inspection_and_override_clear_use_engine_request() -> None:
    """An empty override map clears overrides without exposing effective values."""
    from bifrost.connections import connections

    integration_id = uuid4()
    mapping_id = uuid4()
    payload = {
        "connection_field_overrides": {},
        "connection_field_sources": [
            {"key": "tenant_id", "label": "Tenant ID", "managed": True, "source": "mapping"}
        ],
    }
    client = AsyncMock()
    client.engine_request = AsyncMock(side_effect=[_response(payload), _response(payload)])

    with patch("bifrost.connections.get_client", return_value=client):
        inspected = await connections.get_mapping(integration_id, mapping_id)
        cleared = await connections.update_mapping(integration_id, mapping_id, {})

    assert inspected.connection_field_overrides == {}
    assert inspected.connection_field_sources[0].source == "mapping"
    assert cleared == inspected
    assert [call.args for call in client.engine_request.await_args_list] == [
        ("POST", "/api/sdk/connection-fields/mapping/get"),
        ("POST", "/api/sdk/connection-fields/mapping/update"),
    ]
    assert client.engine_request.await_args_list[0].kwargs == {
        "json": {"integration_id": str(integration_id), "mapping_id": str(mapping_id)},
    }
    assert client.engine_request.await_args_list[1].kwargs == {
        "json": {
            "integration_id": str(integration_id),
            "mapping_id": str(mapping_id),
            "connection_field_overrides": {},
        },
    }


def test_sdk_rejects_undeclared_override_keys() -> None:
    """The workflow-only boundary cannot write arbitrary connection settings."""
    from shared.sdk_connection_fields import _require_declared_overrides

    with pytest.raises(HTTPException) as exc_info:
        _require_declared_overrides(
            [{"key": "tenant_id"}], {"client_secret": "not-a-field"}
        )

    assert exc_info.value.status_code == 422
