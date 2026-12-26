"""Operate an instance-wide drain during a planned stop."""
from uuid import UUID

import click

from bifrost.client import BifrostClient
from bifrost.refs import RefResolver

from .base import entity_group, output_result, pass_resolver, run_async

maintenance_group = entity_group("maintenance", "Drain and resume the instance for a planned stop.")
_PATH = "/api/platform/maintenance"


@maintenance_group.command("drain")
@click.pass_context
@pass_resolver
@run_async
async def drain(ctx: click.Context, *, client: BifrostClient, resolver: RefResolver) -> None:
    """Hold async work and refuse new sync calls until resumed."""
    response = await client.post(f"{_PATH}/drain")
    response.raise_for_status()
    output_result(response.json(), ctx=ctx)


@maintenance_group.command("status")
@click.pass_context
@pass_resolver
@run_async
async def status(ctx: click.Context, *, client: BifrostClient, resolver: RefResolver) -> None:
    """Show outstanding work and readiness to stop."""
    response = await client.get(f"{_PATH}/status")
    response.raise_for_status()
    output_result(response.json(), ctx=ctx)


@maintenance_group.command("resume")
@click.argument("generation", type=click.UUID)
@click.pass_context
@pass_resolver
@run_async
async def resume(ctx: click.Context, generation: UUID, *, client: BifrostClient, resolver: RefResolver) -> None:
    """Resume admission for the generation returned by drain."""
    response = await client.post(f"{_PATH}/resume/{generation}")
    response.raise_for_status()
    output_result(response.json(), ctx=ctx)
