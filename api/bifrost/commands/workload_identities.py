"""CLI access to permissioned outbound workload identity settings."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import click

from bifrost.client import BifrostClient
from bifrost.refs import RefResolver

from .base import entity_group, output_result, pass_resolver, run_async

PATH = "/api/admin/workload-identities"
workload_identities_group = entity_group("workload-identities", "Manage outbound OAuth workload identities.")


def _print_identities(identities: list[dict[str, Any]]) -> None:
    if not identities:
        click.echo("No workload identities have been added.")
    for identity in identities:
        click.echo(f"{identity['id']}\t{identity['name']}\t{identity['token_endpoint']}")


def _print_candidates(candidates: list[dict[str, Any]]) -> None:
    if not candidates:
        click.echo("No mounted JWTs found on the API.")
    for candidate in candidates:
        click.echo(candidate["file"])
        for key, label in (
            ("subject", "Subject"), ("issuer", "Issuer"),
            ("client_id_hint", "Client ID"), ("token_endpoint_hint", "Token Endpoint"),
        ):
            if candidate.get(key):
                click.echo(f"  {label}: {candidate[key]}")


@workload_identities_group.command("list")
@click.pass_context
@pass_resolver
@run_async
async def list_identities(ctx: click.Context, *, client: BifrostClient, resolver: RefResolver) -> None:  # noqa: ARG001
    """List registered identities and their approved token endpoints."""
    response = await client.get(PATH)
    response.raise_for_status()
    output_result(response.json(), ctx=ctx, human=_print_identities)


@workload_identities_group.command("discover")
@click.pass_context
@pass_resolver
@run_async
async def discover_tokens(ctx: click.Context, *, client: BifrostClient, resolver: RefResolver) -> None:  # noqa: ARG001
    """Show available JWT files and identity hints from the API mount."""
    response = await client.get(f"{PATH}/discover")
    response.raise_for_status()
    output_result(response.json(), ctx=ctx, human=_print_candidates)


@workload_identities_group.command("create")
@click.option("--name", required=True, help="Display name in connection editors.")
@click.option("--file", required=True, help="Relative JWT file shown by discover.")
@click.option("--client-id", required=True, help="OAuth client ID approved for this JWT.")
@click.option("--token-endpoint", required=True, help="HTTPS endpoint approved to receive the JWT.")
@click.option("--scope", default="", help="Space-separated OAuth scopes.")
@click.option("--organization-id", type=click.UUID, help="Organization ID for an MCP connection.")
@click.option("--resource-url", help="Approved HTTPS MCP endpoint.")
@click.pass_context
@pass_resolver
@run_async
async def create_identity(
    ctx: click.Context,
    name: str,
    file: str,
    client_id: str,
    token_endpoint: str,
    scope: str,
    organization_id: UUID | None,
    resource_url: str | None,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001
) -> None:
    """Register a JWT for Global integrations or an organization's MCP endpoint."""
    if bool(organization_id) != bool(resource_url):
        raise click.UsageError("MCP requires both --organization-id and --resource-url.")
    response = await client.post(PATH, json={
        "name": name,
        "file": file,
        "client_id": client_id,
        "token_endpoint": token_endpoint,
        "scope": scope,
        "resource_url": resource_url,
        "allowed_targets": [{
            "kind": "mcp" if organization_id else "integration",
            "organization_id": str(organization_id) if organization_id else "GLOBAL",
        }],
    })
    response.raise_for_status()
    output_result(response.json(), ctx=ctx)
