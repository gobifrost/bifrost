"""CLI commands for administrative MCP connection field management."""

from __future__ import annotations

from typing import Any

import click

from bifrost.client import BifrostClient
from bifrost.dto_flags import load_dict_value
from bifrost.refs import RefResolver

from .base import entity_group, output_result, pass_resolver, run_async

connections_group = entity_group(
    "connections", "Inspect and manage administrative connection field overrides."
)


def _field_inspection(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep this CLI surface to non-secret overrides and provenance only."""
    return {
        "connection_field_overrides": payload.get("connection_field_overrides", {}),
        "connection_field_sources": payload.get("connection_field_sources", []),
    }


@connections_group.command("get-mcp")
@click.argument("connection_id", type=click.UUID)
@click.pass_context
@pass_resolver
@run_async
async def get_mcp(
    ctx: click.Context,
    connection_id: str,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001 - command has no symbolic reference
) -> None:
    """Inspect one MCP connection's field sources and non-secret overrides."""
    response = await client.get(f"/api/mcp-connections/{connection_id}")
    response.raise_for_status()
    output_result(_field_inspection(response.json()), ctx=ctx)


@connections_group.command("update-mcp")
@click.argument("connection_id", type=click.UUID)
@click.option(
    "--connection-field-overrides",
    required=True,
    type=str,
    help="JSON object or @YAML/JSON file. Pass '{}' to clear every override.",
)
@click.pass_context
@pass_resolver
@run_async
async def update_mcp(
    ctx: click.Context,
    connection_id: str,
    connection_field_overrides: str,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001 - command has no symbolic reference
) -> None:
    """Replace MCP field overrides; use an empty object to clear them."""
    overrides = load_dict_value(connection_field_overrides)
    if not all(isinstance(key, str) and isinstance(value, str) for key, value in overrides.items()):
        raise click.UsageError("--connection-field-overrides must map string keys to string values")
    response = await client.patch(
        f"/api/mcp-connections/{connection_id}",
        json={"connection_field_overrides": overrides},
    )
    response.raise_for_status()
    output_result(_field_inspection(response.json()), ctx=ctx)


__all__ = ["connections_group"]
