"""List and manage repository connections using the existing Git operations."""

from __future__ import annotations

import asyncio
import os
import sys
import webbrowser
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import click
import httpx

from bifrost.client import BifrostClient
from bifrost.commands.base import json_output_option, output_result, pass_resolver, run_async
from bifrost.commands.solution import (
    connect_solution_git,
    disconnect_solution_git,
    list_solution_installs,
    resolve_solution_git_ref,
)
from bifrost.git_commands import run_git_connect


@click.group("connections")
def connections_group() -> None:
    """List, create, or delete Git connections."""


SOURCE_TYPES = click.Choice(["workspace", "solution"])
WORKSPACE_CONFIG = "/api/github/config"


def _check_response(response: httpx.Response, action: str) -> None:
    if response.status_code != 200:
        raise click.ClickException(f"{action} ({response.status_code}): {response.text[:200]}")


async def _workspace_config(client: BifrostClient) -> dict[str, Any]:
    response = await client.get(WORKSPACE_CONFIG)
    _check_response(response, "Could not read Workspace Sync")
    return response.json()


def _render_connections(rows: list[dict[str, Any]]) -> None:
    if not rows:
        click.echo("No Git connections found.")
        return
    for row in rows:
        status = "Connected" if row["connected"] else "Disconnected"
        scope = row["organization_id"] or ("Global" if row["source"] == "solution" else "Current Workspace")
        location = row["repository"] or "No Repository"
        if row["ref"]:
            location = f"{location} ({row['ref']})"
        click.echo(f"{row['source']}  {status}  {row['name']}  {location}")
        click.echo(f"  Scope {scope}  ID {row['id']}")
        if row["app_name"]:
            click.echo(f"  App {row['app_name']}")
        if row["git_source_id"]:
            click.echo(f"  Git Source ID {row['git_source_id']}")


@connections_group.command("list")
@click.option("--source", type=SOURCE_TYPES, help="Omit to list both connection types.")
@json_output_option
@click.pass_context
@pass_resolver
@run_async
async def list_connections(ctx: click.Context, source: str | None, *, client: BifrostClient, **_kwargs: Any) -> None:
    """List Workspace Sync and visible Solution Git connections."""
    rows: list[dict[str, Any]] = []
    if source != "solution":
        config = await _workspace_config(client)
        rows.append({
            "source": "workspace",
            "id": "workspace",
            "name": "Workspace Sync",
            "organization_id": None,
            "connected": config["configured"],
            "repository": config["repo_url"],
            "ref": config["branch"],
            "app_name": config.get("app_name"),
            "git_source_id": None,
        })
    if source != "workspace":
        rows.extend({
            "source": "solution",
            "id": solution["id"],
            "name": solution["name"],
            "organization_id": solution.get("organization_id"),
            "connected": solution["git_connected"],
            "repository": solution["git_repo_url"],
            "ref": solution.get("git_ref"),
            "app_name": None,
            "git_source_id": solution.get("git_source_id"),
        } for solution in await list_solution_installs(client) if solution["git_repo_url"])
    output_result(rows, ctx=ctx, human=_render_connections)


def _require_correct_target(ctx: click.Context, source: str, solution_ref: str | None) -> None:
    if source == "solution" and not solution_ref:
        raise click.UsageError("--solution <id-or-slug> is required for Solution connections.", ctx)
    if source == "workspace" and solution_ref is not None:
        raise click.UsageError("--solution applies only to Solution connections.", ctx)


@connections_group.command("delete")
@click.option("--source", type=SOURCE_TYPES, required=True)
@click.option("--solution", "solution_ref", help="Solution install ID or slug.")
@click.pass_context
@pass_resolver
@run_async
async def delete_connection(
    ctx: click.Context, source: str, solution_ref: str | None, *, client: BifrostClient, **_kwargs: Any,
) -> None:
    """Disconnect Git from Workspace Sync or a Solution install."""
    _require_correct_target(ctx, source, solution_ref)
    if solution_ref is not None:
        await disconnect_solution_git(client, solution_ref)
        return
    response = await client.post("/api/github/disconnect")
    _check_response(response, "Could not disconnect Workspace Sync")
    click.echo("Disconnected Workspace Sync from Git and removed its saved credentials.")


def _wait_for_browser_setup(client: BifrostClient, instructions: str) -> None:
    url = f"{client.api_url}/settings/github"
    message = f"{instructions} Sign in to Settings with the same Bifrost account as the CLI. Open {url}."
    if not sys.stdin.isatty() or os.environ.get("BIFROST_NONINTERACTIVE") == "1":
        raise click.ClickException(f"{message} Then run this command again.")
    click.echo(message, err=True)
    try:
        webbrowser.open(url)
    except webbrowser.Error:
        pass  # The URL is already printed for manual completion.
    click.prompt("Press Enter after selecting the repository", default="", show_default=False, err=True)


async def _ready_workspace_setup(client: BifrostClient) -> str | None:
    response = await client.get("/api/github/app/setup")
    _check_response(response, "Could not read Workspace Sync App setup")
    setup = response.json()
    if setup and setup["stage"] == "ready":
        expires_at = datetime.fromisoformat(setup["expires_at"])
        if expires_at > datetime.now(timezone.utc):
            return setup["setup_id"]
    return None


async def _workspace_setup_id(client: BifrostClient, repository: str) -> str:
    config = await _workspace_config(client)
    if config["configured"]:
        raise click.ClickException(
            "Workspace Sync is already connected. Disconnect it before creating another connection."
        )
    setup_id = await _ready_workspace_setup(client)
    if setup_id is None:
        _wait_for_browser_setup(
            client,
            f"In Workspace Sync, authorize a GitHub App and select {repository}. Leave the connection review to the CLI.",
        )
        setup_id = await _ready_workspace_setup(client)
    if setup_id is None:
        raise click.ClickException("Workspace Sync has no verified repository. Finish selecting it in GitHub Settings and retry.")
    return setup_id


async def _solution_source_id(
    client: BifrostClient,
    solution: dict[str, Any],
    repository: str,
    source_id: str | None,
) -> str:
    async def lookup() -> str | None:
        response = await client.get(
            "/api/solutions/git-sources",
            params={"organization_id": solution.get("organization_id") or ""},
        )
        _check_response(response, "Could not read Solution Git sources")
        repo_name = repository.strip().rstrip("/").removesuffix(".git").removeprefix("https://github.com/")
        sources = [
            source for source in response.json()["sources"]
            if source["enabled"] and any(
                repo["full_name"] == repo_name for repo in source["repositories"]
            )
        ]
        if source_id is not None:
            if any(source["id"] == source_id for source in sources):
                return source_id
            raise click.ClickException("That Git source is disconnected, outside this Solution's scope, or does not authorize the repository.")
        if len(sources) > 1:
            ids = ", ".join(source["id"] for source in sources)
            raise click.ClickException(f"More than one App authorizes this repository. Use --git-source-id with one of: {ids}")
        return sources[0]["id"] if sources else None

    match = await lookup()
    if match is None:
        scope = solution.get("organization_id") or "Global"
        _wait_for_browser_setup(
            client,
            f"In Solution Repositories, select scope {scope}, authorize a GitHub App, and select {repository}.",
        )
        match = await lookup()
    if match is None:
        raise click.ClickException("No enabled Git source authorizes this repository in the Solution's scope.")
    return match


@connections_group.command("create")
@click.argument("repository")
@click.option("--source", type=SOURCE_TYPES, required=True)
@click.option("--solution", "solution_ref", help="Solution install ID or slug.")
@click.option("--ref", "--branch", "git_ref", default="main", show_default=True, help="Git ref for the connection.")
@click.option("--subpath", help="Path to the Solution in the repository.")
@click.option("--git-source-id", type=click.UUID, help="Authorized Solution Git source ID.")
@click.option("--public", "public_repository", is_flag=True, help="Connect a public Solution repository without an App.")
@click.option("--strategy", type=click.Choice(["publish-local", "start-from-remote", "reconcile"]), help="Workspace connection strategy.")
@click.option("--decision", multiple=True, help="Resolve a Workspace conflict as PATH=local or PATH=remote.")
@click.option("--confirm-destructive", is_flag=True, help="Allow the Workspace strategy to discard reviewed local content.")
@click.pass_context
@pass_resolver
def create_connection(
    ctx: click.Context, repository: str, source: str, solution_ref: str | None, git_ref: str, subpath: str | None,
    git_source_id: UUID | None, public_repository: bool, strategy: str | None, decision: tuple[str, ...],
    confirm_destructive: bool, *, client: BifrostClient, **_kwargs: Any,
) -> None:
    """Connect an existing workspace or Solution to a repository."""
    _require_correct_target(ctx, source, solution_ref)
    if solution_ref is not None:
        if strategy or decision or confirm_destructive:
            raise click.UsageError("Workspace strategy options apply only to Workspace Sync.", ctx)
        if public_repository and git_source_id is not None:
            raise click.UsageError("--public and --git-source-id are mutually exclusive.", ctx)

        async def connect() -> None:
            solution = await resolve_solution_git_ref(client, solution_ref)
            source_id = None if public_repository else await _solution_source_id(
                client, solution, repository, str(git_source_id) if git_source_id is not None else None,
            )
            await connect_solution_git(client, solution["id"], repository, subpath, git_ref, source_id)

        asyncio.run(connect())
        return

    if subpath is not None or git_source_id is not None or public_repository:
        raise click.UsageError("--subpath, --git-source-id and --public apply only to Solution connections.", ctx)
    decisions: dict[str, str] = {}
    for item in decision:
        path, separator, choice = item.partition("=")
        if not separator or not path or choice not in {"local", "remote"}:
            raise click.UsageError("--decision must be PATH=local or PATH=remote.", ctx)
        decisions[path] = choice
    setup_id = asyncio.run(_workspace_setup_id(client, repository))
    ctx.exit(run_git_connect(
        client, repository, branch=git_ref, strategy=strategy, decisions=decisions,
        confirm_destructive=confirm_destructive, app_setup_id=setup_id,
    ))


def handle_git_connections(args: list[str]) -> int:
    try:
        result = connections_group.main(args=args, standalone_mode=False, prog_name="bifrost git connections")
    except click.Abort:
        click.echo("Aborted.", err=True)
        return 1
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    return result if isinstance(result, int) else 0
