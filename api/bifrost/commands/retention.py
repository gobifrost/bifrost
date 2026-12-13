"""CLI commands for run and audit retention.

* ``bifrost retention show`` → ``GET /api/maintenance/{run,audit}-retention/settings``
* ``bifrost retention set runs|audit`` → ``PUT`` the same endpoints
* ``bifrost retention preview runs|audit`` → ``POST /api/maintenance/{run,audit}-retention/run``
  as a dry run, then follow the platform job
* ``bifrost retention run runs|audit`` → the same, for real

Runs and events are deleted after their window; audit events are archived to object
storage after the database window and deleted after the archive window.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import click

from bifrost.client import BifrostClient
from bifrost.platform_jobs import poll_platform_job
from bifrost.refs import RefResolver

from .base import entity_group, output_result, pass_resolver, run_async

retention_group = entity_group("retention", "Show and change how long runs, events, and audit events are kept.")

_FOREVER = "forever"

_RUN_PATHS = {
    "runs": "/api/maintenance/run-retention/run",
    "audit": "/api/maintenance/audit-retention/run",
}
_PREVIEW_LABELS = {"runs": "Run retention preview", "audit": "Audit archive preview"}
_RUN_LABELS = {"runs": "Run retention", "audit": "Audit archive"}


class _DaysOrForever(click.ParamType):
    name = "days|forever"

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> int | None:
        if value == _FOREVER:
            return None
        try:
            return int(value)
        except ValueError:
            self.fail(f"{value!r} is not an integer or 'forever'.", param, ctx)


def _day(timestamp: str) -> str:
    return timestamp[:10]


def _window(days: int | None) -> str:
    return "forever" if days is None else f"{days} days"


def _detail(parts: list[tuple[str, str | None]]) -> str:
    shown = [f"{label} {_day(value)}" for label, value in parts if value is not None]
    return f" ({', '.join(shown)})" if shown else ""


def _print_last_run(last_run: dict[str, Any] | None) -> None:
    if last_run is None:
        return
    line = f"  Last run: {last_run['status']} {last_run['completed_at'] or last_run['created_at']}"
    if last_run["error"] is not None:
        line += f" — {last_run['error']['message']}"
    click.echo(line)


def _print_runs(status: dict[str, Any]) -> None:
    info = status["info"]
    click.echo(
        f"Runs and events: kept {_window(info['days'])}"
        + _detail([("oldest finished run", info["oldest_finished_run"])])
    )
    settings = status["settings"]
    if "payload_days" in settings:
        days = settings["payload_days"]
        move = "off" if days is None else f"after {days} days"
        expiry = "with run history" if settings["archive_follow_retention"] else _window(settings["archive_days"])
        click.echo(f"  Archive workflow payloads: {move}. Retention: {expiry}.")
    _print_last_run(status["last_run"])


def _print_audit(status: dict[str, Any]) -> None:
    info = status["info"]
    click.echo(
        f"Audit: {info['hot_days']} days in the database, archive kept {_window(info['archive_days'])}"
        + _detail(
            [
                ("oldest in database", info["oldest_in_database"]),
                ("archived through", info["archived_through"]),
            ]
        )
    )
    _print_last_run(status["last_run"])


def _print_show(statuses: dict[str, Any]) -> None:
    _print_runs(statuses["runs"])
    _print_audit(statuses["audit"])


@retention_group.command("show")
@click.pass_context
@pass_resolver
@run_async
async def show_retention(
    ctx: click.Context,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001 - kept for signature parity
) -> None:
    """Show the retention windows, what the oldest data is, and the last run of each."""
    runs = await client.get("/api/maintenance/run-retention/settings")
    runs.raise_for_status()
    audit = await client.get("/api/maintenance/audit-retention/settings")
    audit.raise_for_status()
    output_result({"runs": runs.json(), "audit": audit.json()}, ctx=ctx, human=_print_show)


set_group = entity_group("set", "Change a retention window.")
retention_group.add_command(set_group)


@set_group.command("runs")
@click.option("--days", type=int, help="Keep finished runs and events this many days (30 to 3650).")
@click.option("--forever", is_flag=True, help="Keep finished runs and events forever.")
@click.option(
    "--payload-days",
    type=int,
    help="Archive completed run payloads after this many days.",
)
@click.option(
    "--disable-payload-archive",
    is_flag=True,
    help="Keep completed run payloads in the database until the run is deleted.",
)
@click.option(
    "--archive-days",
    type=_DaysOrForever(),
    default=None,
    show_default=False,
    help="Keep archived run payloads this many days, or 'forever'.",
)
@click.option(
    "--archive-follow-retention",
    is_flag=True,
    help="Expire archived payloads when their run retention window ends.",
)
@click.pass_context
@pass_resolver
@run_async
async def set_runs(
    ctx: click.Context,
    days: int | None,
    forever: bool,
    payload_days: int | None,
    disable_payload_archive: bool,
    archive_days: int | None,
    archive_follow_retention: bool,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001 - kept for signature parity
) -> None:
    """Set run history and archived-payload retention.

    \b
    Examples:
      bifrost retention set runs --days 60
      bifrost retention set runs --forever
      bifrost retention set runs --payload-days 7
      bifrost retention set runs --archive-days forever
    """
    payload_days_given = ctx.get_parameter_source("payload_days") is not click.core.ParameterSource.DEFAULT
    archive_days_given = ctx.get_parameter_source("archive_days") is not click.core.ParameterSource.DEFAULT
    changing_archive = (
        payload_days_given
        or disable_payload_archive
        or archive_days_given
        or archive_follow_retention
    )
    if days is not None and forever:
        raise click.UsageError("Give at most one of --days and --forever.")
    if not (days is not None or forever or changing_archive):
        raise click.UsageError("Give a run window or an archive setting.")
    if disable_payload_archive and payload_days_given:
        raise click.UsageError("Give only one of --payload-days and --disable-payload-archive.")
    if archive_days_given and archive_follow_retention:
        raise click.UsageError("Give only one of --archive-days and --archive-follow-retention.")

    if changing_archive:
        current = await client.get("/api/maintenance/run-retention/settings")
        current.raise_for_status()
        settings = current.json()["settings"]
        body = {
            "days": settings["days"] if days is None and not forever else days,
            "payload_days": (
                None
                if disable_payload_archive
                else payload_days
                if payload_days_given
                else settings["payload_days"]
            ),
            "archive_follow_retention": (
                True
                if archive_follow_retention
                else False
                if archive_days_given
                else settings["archive_follow_retention"]
            ),
            "archive_days": (
                None if archive_follow_retention else archive_days if archive_days_given else settings["archive_days"]
            ),
        }
    else:
        body = {"days": days}
    response = await client.put("/api/maintenance/run-retention/settings", json=body)
    response.raise_for_status()
    output_result(response.json(), ctx=ctx, human=_print_runs)


@set_group.command("audit")
@click.option("--database", type=int, help="Days audit events stay in the database before they are archived.")
@click.option(
    "--archive",
    type=_DaysOrForever(),
    default=None,
    show_default=False,
    help="Days archived audit events are kept before deletion, or 'forever'.",
)
@click.pass_context
@pass_resolver
@run_async
async def set_audit(
    ctx: click.Context,
    database: int | None,
    archive: int | None,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001 - kept for signature parity
) -> None:
    """Set the audit database window, the archive window, or both.

    A window you leave out keeps its current value.

    \b
    Examples:
      bifrost retention set audit --database 60
      bifrost retention set audit --archive forever
    """
    archive_given = ctx.get_parameter_source("archive") is not click.core.ParameterSource.DEFAULT
    if database is None and not archive_given:
        raise click.UsageError("Give --database, --archive, or both.")
    current = await client.get("/api/maintenance/audit-retention/settings")
    current.raise_for_status()
    settings = current.json()["settings"]
    body = {
        "hot_days": settings["hot_days"] if database is None else database,
        "archive_days": archive if archive_given else settings["archive_days"],
    }
    response = await client.put("/api/maintenance/audit-retention/settings", json=body)
    response.raise_for_status()
    output_result(response.json(), ctx=ctx, human=_print_audit)


async def _run_job(
    client: BifrostClient, area: str, *, dry_run: bool, label: str, ctx: click.Context
) -> None:
    response = await client.post(_RUN_PATHS[area], json={"dry_run": dry_run})
    response.raise_for_status()
    job = await poll_platform_job(client, response.json()["job_id"], label=label)
    output_result(job["result"], ctx=ctx)


@retention_group.command("preview")
@click.argument("area", type=click.Choice(["runs", "audit"]))
@click.pass_context
@pass_resolver
@run_async
async def preview_retention(
    ctx: click.Context,
    area: str,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001 - kept for signature parity
) -> None:
    """Show what a retention run would do now, without changing anything."""
    await _run_job(client, area, dry_run=True, label=_PREVIEW_LABELS[area], ctx=ctx)


@retention_group.command("run")
@click.argument("area", type=click.Choice(["runs", "audit"]))
@click.pass_context
@pass_resolver
@run_async
async def run_retention(
    ctx: click.Context,
    area: str,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001 - kept for signature parity
) -> None:
    """Run retention now: delete expired runs and events, or archive aged audit events."""
    await _run_job(client, area, dry_run=False, label=_RUN_LABELS[area], ctx=ctx)


@retention_group.command("export")
@click.option("--start-date", required=True, help="First UTC completion date, YYYY-MM-DD.")
@click.option("--end-date", required=True, help="Last UTC completion date, YYYY-MM-DD.")
@click.option("--output", type=click.Path(path_type=Path, dir_okay=False), required=True)
@click.pass_context
@pass_resolver
@run_async
async def export_payloads(
    ctx: click.Context, start_date: str, end_date: str, output: Path, *,
    client: BifrostClient, resolver: RefResolver,
) -> None:
    """Download archived workflow payloads as a private gzip JSONL file."""
    if output.exists():
        raise click.ClickException("Choose a new output path. The file already exists.")
    endpoint = "/api/maintenance/run-retention/export"
    accepted = await client.post(endpoint, json={"start_date": start_date, "end_date": end_date})
    accepted.raise_for_status()
    job_id = accepted.json()["id"]
    job = await poll_platform_job(client, job_id, label="Export archived workflow payloads")
    async with client.stream("GET", f"{endpoint}/{job_id}") as response:
        response.raise_for_status()
        with output.open("xb") as handle:
            try:
                output.chmod(0o600)
                async for chunk in response.aiter_bytes():
                    handle.write(chunk)
                handle.flush()
            except BaseException:
                output.unlink(missing_ok=True)
                raise
    output_result({"output": str(output), **job["result"]}, ctx=ctx)


__all__ = ["retention_group"]
