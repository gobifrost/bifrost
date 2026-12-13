"""Read-only CLI reporting commands backed by ``/api/reports/explore``."""

from __future__ import annotations

from typing import Any

import click

from bifrost.client import BifrostClient
from bifrost.refs import RefResolver

from .base import entity_group, output_result, pass_resolver, run_async

reports_group = entity_group("reports", "Explore on-demand usage, storage, and workflow reporting.")


def _report_options(fn):
    options = [
        click.option("--start-date"),
        click.option("--end-date"),
        click.option("--org-id"),
        click.option("--source", type=click.Choice(["all", "executions", "chat", "agents"])),
        click.option("--group-by", help="Comma-separated grouping dimensions."),
        click.option("--resource-id"),
        click.option("--resource-type"),
        click.option("--kind", type=click.Choice(["tables", "knowledge", "files", "archives", "database"])),
        click.option("--coverage", type=click.Choice(["observed", "unknown"])),
        click.option("--solution-id"),
        click.option("--model"),
        click.option("--provider"),
        click.option("--agent-id"),
        click.option("--workflow-id"),
        click.option("--workflow"),
        click.option("--initiator-id"),
        click.option("--status"),
        click.option("--sort"),
        click.option("--inactive-days", type=click.IntRange(1, 366)),
        click.option("--include-unknown", is_flag=True),
        click.option("--page", type=click.IntRange(1, None)),
        click.option("--page-size", type=click.IntRange(1, 100)),
    ]
    for option in reversed(options):
        fn = option(fn)
    return fn


async def _explore(
    ctx: click.Context,
    report: str,
    *,
    client: BifrostClient,
    values: dict[str, Any],
) -> None:
    params = {
        name: value
        for name, value in values.items()
        if value is not None and (name != "include_unknown" or value)
    }
    response = await client.get(f"/api/reports/explore/{report}", params=params)
    response.raise_for_status()
    output_result(response.json(), ctx=ctx)


def _command(report: str):
    @reports_group.command(report)
    @_report_options
    @click.pass_context
    @pass_resolver
    @run_async
    async def command(
        ctx: click.Context,
        *,
        client: BifrostClient,
        resolver: RefResolver,  # noqa: ARG001 - standard command signature
        **values: Any,
    ) -> None:
        await _explore(ctx, report, client=client, values=values)

    return command


for _report in ("overview", "ai", "workflows", "storage", "activity", "reconciliation"):
    _command(_report)


__all__ = ["reports_group"]
