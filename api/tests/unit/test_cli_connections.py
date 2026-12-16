"""Focused coverage for administrative connection-field CLI commands."""

from __future__ import annotations

import json
import pathlib
import sys
from unittest import mock
from uuid import uuid4

import httpx
from click.testing import CliRunner

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from bifrost.commands.connections import connections_group  # noqa: E402


def _response(payload: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json=payload,
        request=httpx.Request("GET", "https://bifrost.test/api/mcp-connections/example"),
    )


def test_get_mcp_outputs_only_field_provenance() -> None:
    connection_id = uuid4()
    client = mock.AsyncMock()
    client.get = mock.AsyncMock(
        return_value=_response(
            {
                "connection_field_overrides": {"tenant_id": "tenant-a"},
                "connection_field_sources": [
                    {
                        "key": "tenant_id",
                        "label": "Tenant ID",
                        "managed": True,
                        "source": "override",
                    }
                ],
                "client_id": "must-not-appear",
            }
        )
    )

    with mock.patch("bifrost.client.BifrostClient.get_instance", return_value=client):
        result = CliRunner().invoke(
            connections_group, ["get-mcp", str(connection_id), "--json"]
        )

    assert result.exit_code == 0, result.output
    assert client.get.await_args.args == (f"/api/mcp-connections/{connection_id}",)
    assert json.loads(result.output) == {
        "connection_field_overrides": {"tenant_id": "tenant-a"},
        "connection_field_sources": [
            {
                "key": "tenant_id",
                "label": "Tenant ID",
                "managed": True,
                "source": "override",
            }
        ],
    }


def test_update_mcp_sends_an_empty_override_map_to_clear() -> None:
    connection_id = uuid4()
    client = mock.AsyncMock()
    client.patch = mock.AsyncMock(
        return_value=_response(
            {
                "connection_field_overrides": {},
                "connection_field_sources": [],
                "client_id": "must-not-appear",
            }
        )
    )

    with mock.patch("bifrost.client.BifrostClient.get_instance", return_value=client):
        result = CliRunner().invoke(
            connections_group,
            [
                "update-mcp",
                str(connection_id),
                "--connection-field-overrides",
                "{}",
                "--json",
            ],
        )

    assert result.exit_code == 0, result.output
    assert client.patch.await_args.args == (f"/api/mcp-connections/{connection_id}",)
    assert client.patch.await_args.kwargs == {
        "json": {"connection_field_overrides": {}}
    }
    assert json.loads(result.output) == {
        "connection_field_overrides": {},
        "connection_field_sources": [],
    }
