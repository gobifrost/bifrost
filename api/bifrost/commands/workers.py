"""CLI commands for inspecting and draining platform worker instances.

``bifrost workers list`` consumes the durable worker-instance inventory rather
than the transient pool registry.  It follows the inventory cursor completely,
then augments each item with the matching live pool hostname when one exists.
``bifrost workers drain`` addresses the durable instance ID directly; waiting
uses that same inventory so a completed drain is not confused with a missing
or lost worker.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import click

from bifrost.client import BifrostClient
from bifrost.refs import RefResolver

from .base import CommandError, entity_group, output_result, pass_resolver, run_async


workers_group = entity_group("workers", "Inspect and drain platform worker instances.")

_WORKER_INSTANCES_PATH = "/api/platform/workers/instances"
_WORKERS_PATH = "/api/platform/workers"
_DRAIN_WAIT_POLL_SECONDS = 1.0
_DEFAULT_DRAIN_WAIT_TIMEOUT_SECONDS = 5 * 60


def _cursor_params(cursor: dict[str, Any]) -> dict[str, Any]:
    """Validate and turn an inventory cursor into the next request parameters."""
    created_at = cursor.get("before_created_at")
    worker_id = cursor.get("before_id")
    if not isinstance(created_at, str) or not isinstance(worker_id, str):
        raise CommandError("Worker inventory returned an invalid cursor.")
    return {"before_created_at": created_at, "before_id": worker_id}


async def _list_worker_instances(
    client: BifrostClient,
    *,
    form: str | None = None,
    worker_id: str | None = None,
) -> list[dict[str, Any]]:
    """Read every page of durable worker inventory, optionally by form."""
    params: dict[str, Any] = {}
    if form is not None:
        params["form"] = form
    if worker_id is not None:
        params["worker_id"] = worker_id

    items: list[dict[str, Any]] = []
    while True:
        response = await client.get(_WORKER_INSTANCES_PATH, params=params)
        response.raise_for_status()
        page = response.json()
        page_items = page.get("items") if isinstance(page, dict) else None
        if not isinstance(page_items, list) or not all(
            isinstance(item, dict) for item in page_items
        ):
            raise CommandError("Worker inventory returned an invalid items payload.")
        items.extend(page_items)

        cursor = page.get("next_cursor")
        if cursor is None:
            return items
        if not isinstance(cursor, dict):
            raise CommandError("Worker inventory returned an invalid cursor.")
        params.update(_cursor_params(cursor))


async def _worker_hostnames(client: BifrostClient) -> dict[str, str | None]:
    """Return hostnames keyed by the live pool's worker ID."""
    response = await client.get(_WORKERS_PATH)
    response.raise_for_status()
    payload = response.json()
    pools = payload.get("pools") if isinstance(payload, dict) else None
    if not isinstance(pools, list):
        raise CommandError("Worker pool list returned an invalid pools payload.")

    hostnames: dict[str, str | None] = {}
    for pool in pools:
        if not isinstance(pool, dict):
            continue
        worker_id = pool.get("worker_id")
        hostname = pool.get("hostname")
        if isinstance(worker_id, str) and (hostname is None or isinstance(hostname, str)):
            hostnames[worker_id] = hostname
    return hostnames


def _render_worker_list(result: dict[str, Any]) -> None:
    """Render the compact operator view while preserving full JSON output."""
    items = result["items"]
    if not items:
        click.echo("No worker instances found.")
        return
    click.echo("ID\tFORM\tSTATE\tHOSTNAME\tBUILD")
    for item in items:
        click.echo(
            "\t".join(
                (
                    str(item.get("id", "-")),
                    str(item.get("form", "-")),
                    str(item.get("state", "-")),
                    str(item.get("hostname") or "-"),
                    str(item.get("version") or "-"),
                )
            )
        )


def _render_worker_instance(worker: dict[str, Any]) -> None:
    """Render state, acknowledgement, and retirement as distinct facts."""
    click.echo(f"Instance: {worker.get('id', '-')}")
    click.echo(f"State: {worker.get('state', '-')}")
    click.echo(f"Drain acknowledged: {worker.get('drain_acknowledged_at') or 'pending'}")
    click.echo(f"Retired: {worker.get('ended_at') or 'pending'}")


async def _wait_for_retirement(
    client: BifrostClient,
    instance_id: str,
) -> dict[str, Any]:
    """Wait for one inventory item to retire after acknowledging its drain."""
    while True:
        instances = await _list_worker_instances(
            client, form="static", worker_id=instance_id
        )
        worker = next(
            (item for item in instances if str(item.get("id")) == instance_id), None
        )
        if worker is None:
            raise CommandError(
                f"Worker {instance_id} disappeared from worker inventory while draining."
            )

        state = worker.get("state")
        if state == "lost":
            raise CommandError(f"Worker {instance_id} was lost while draining.")
        if state == "retired":
            if worker.get("drain_acknowledged_at") is None:
                raise CommandError(
                    f"Worker {instance_id} retired without a drain acknowledgement."
                )
            return worker
        if state != "draining":
            raise CommandError(
                f"Worker {instance_id} returned unexpected state {state!r} while draining."
            )

        await asyncio.sleep(_DRAIN_WAIT_POLL_SECONDS)


async def _drain_and_maybe_wait(
    client: BifrostClient,
    instance_id: str,
    *,
    wait_for_retirement: bool,
) -> dict[str, Any]:
    """Request a drain and, when selected, poll that same static instance."""
    response = await client.post(f"{_WORKERS_PATH}/{instance_id}/drain")
    response.raise_for_status()
    worker = response.json()
    if not isinstance(worker, dict):
        raise CommandError("Worker drain returned an invalid worker instance.")
    if str(worker.get("id")) != instance_id:
        raise CommandError(
            f"Worker drain returned {worker.get('id')!r}, not {instance_id}."
        )
    if worker.get("state") not in ("draining", "retired"):
        raise CommandError(
            f"Worker drain returned unexpected state {worker.get('state')!r}."
        )
    if not wait_for_retirement:
        return worker
    if worker.get("form") != "static":
        raise CommandError(
            "Worker drain wait is available only for static worker instances."
        )
    return await _wait_for_retirement(client, instance_id)


@workers_group.command("list")
@click.option(
    "--form",
    type=click.Choice(("external", "job", "static")),
    default=None,
    help="Filter worker instances by launch form.",
)
@click.pass_context
@pass_resolver
@run_async
async def list_workers(
    ctx: click.Context,
    form: str | None,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001 - standard command signature
) -> None:
    """List all retained worker instances, including live pool hostnames."""
    instances = await _list_worker_instances(client, form=form)
    hostnames = await _worker_hostnames(client)
    result = {
        "items": [
            {**instance, "hostname": hostnames.get(str(instance.get("id")))}
            for instance in instances
        ]
    }
    output_result(result, ctx=ctx, human=_render_worker_list)


@workers_group.command("drain")
@click.argument("instance_id", type=click.UUID)
@click.option(
    "--wait",
    "wait_for_retirement",
    is_flag=True,
    default=False,
    help="Wait until the worker has acknowledged its drain and retired.",
)
@click.option(
    "--timeout",
    type=click.FloatRange(min=0.1),
    default=_DEFAULT_DRAIN_WAIT_TIMEOUT_SECONDS,
    show_default=True,
    help="Maximum seconds to wait; requires --wait.",
)
@click.pass_context
@pass_resolver
@run_async
async def drain_worker(
    ctx: click.Context,
    instance_id: UUID,
    wait_for_retirement: bool,
    timeout: float,
    *,
    client: BifrostClient,
    resolver: RefResolver,  # noqa: ARG001 - standard command signature
) -> None:
    """Request a worker drain by durable instance ID."""
    if not wait_for_retirement and timeout != _DEFAULT_DRAIN_WAIT_TIMEOUT_SECONDS:
        raise CommandError("--timeout requires --wait.", exit_code=2)

    instance_id_text = str(instance_id)
    operation = _drain_and_maybe_wait(
        client, instance_id_text, wait_for_retirement=wait_for_retirement
    )
    if wait_for_retirement:
        try:
            worker = await asyncio.wait_for(operation, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise CommandError(
                f"Timed out waiting for worker {instance_id_text} to retire with a "
                "drain acknowledgement."
            ) from exc
    else:
        worker = await operation
    output_result(worker, ctx=ctx, human=_render_worker_instance)


__all__ = ["workers_group"]
