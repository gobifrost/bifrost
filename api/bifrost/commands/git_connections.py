"""List and manage repository connections using the existing Git operations."""

from __future__ import annotations

import asyncio
import os
import sys
import webbrowser
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import click
import httpx

from bifrost.client import BifrostClient
from bifrost.commands.base import json_output_option, output_result, pass_resolver, run_async
from bifrost.commands.solution import (
    _resolve_install_org,
    connect_solution_git,
    disconnect_solution_git,
    list_solution_installs,
    match_git_connection,
    named_solution_source,
    resolve_solution_git_ref,
)
from bifrost.git_commands import run_git_connect


@click.group("connections")
def connections_group() -> None:
    """Set up GitHub access and manage Git connections."""


SOURCE_TYPES = click.Choice(["workspace", "solution"])
WORKSPACE_CONFIG = "/api/github/config"
APP_SETUP = "/api/github/app/setup"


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


@connections_group.command("saved")
@json_output_option
@click.pass_context
@pass_resolver
@run_async
async def saved_connections(ctx: click.Context, *, client: BifrostClient, **_kwargs: Any) -> None:
    """List saved GitHub connections across authorized organizations."""
    response = await client.get("/api/github/connections", params={"all_scopes": "true"})
    _check_response(response, "Could not read GitHub connections")

    inventory = response.json()
    rows = inventory["connections"]
    for row in rows:
        live = inventory.get("access", {}).get(str(row["id"]))
        if live:
            row["access"] = live
            if live.get("account"):
                row["installation_account"] = live["account"]

    def render(rows: list[dict[str, Any]]) -> None:
        if not rows:
            click.echo("No saved GitHub connections.")
        for row in rows:
            access = "Read and write" if row["can_write"] else "Read only"
            if row.get("workspace_bound"):
                access = "Workspace Sync"
            live = row.get("access", {})
            if not row["enabled"]:
                access = "Disconnected"
            elif live.get("status") == "revoked":
                access = "Access revoked"
            elif live.get("status") == "unverified":
                access = "Access unverified"
            elif live.get("contents") == "read" and row["can_write"]:
                access = "Write access lost"
            elif live.get("contents") == "write" and not row["can_write"]:
                access = "Solutions only"
            click.echo(f"{row['id']}  {row.get('name') or row['app_name']}  {access}")

            click.echo(f"  Scope {row.get('organization_id') or 'Global'}")
            if row.get("installation_id"):
                click.echo(f"  Installation {row['installation_id']}  {row.get('installation_account') or ''}")
            for repo in row.get("repositories", []):
                click.echo(f"  Repository {repo['full_name']}")
            for binding in row.get("solution_bindings", []):
                click.echo(f"  Solution {binding['name']}  {binding['id']}  {binding['repository']}")

    output_result(rows, ctx=ctx, human=render)


@connections_group.command("save-app")
@click.argument("setup_id", type=click.UUID)
@click.argument("installation_id", type=click.IntRange(min=1))
@click.option("--org", help="Bifrost organization ID or name.")
@click.option("--global", "is_global", is_flag=True, help="Use Global scope.")
@click.option("--name", help="Connection name.")
@click.option("--allow-workspace-write", is_flag=True, help="Allow a future reviewed Workspace binding.")
@json_output_option
@click.pass_context
@pass_resolver
@run_async
async def save_app(
    ctx: click.Context, setup_id: UUID, installation_id: int, org: str | None, is_global: bool,
    name: str | None, allow_workspace_write: bool, *, client: BifrostClient, **_kwargs: Any,
) -> None:
    """Save an installation using its GitHub repository access without starting Sync."""
    if bool(org) == is_global:
        raise click.UsageError("Choose exactly one of --org or --global.", ctx)
    scope = await _resolve_install_org(client, org, is_global)
    response = await client.post("/api/github/connections/app", json={
        "setup_id": str(setup_id), "installation_id": installation_id, "organization_id": scope,
        "name": name, "allow_workspace_write": allow_workspace_write,
    })
    _check_response(response, "Could not save the GitHub installation")
    output_result(response.json(), ctx=ctx, human=lambda row: click.echo(f"Saved {row['name']}  {row['id']}"))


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


def _setup_url(client: BifrostClient, purpose: str, scope: str | None = None) -> str:
    query = {"setup": purpose}
    if scope is not None:
        query["scope"] = scope
    return f"{client.api_url.rstrip('/')}/settings/github?{urlencode(query)}"


def _can_open_browser() -> bool:
    return sys.stdin.isatty() and os.environ.get("BIFROST_NONINTERACTIVE") != "1"


def _open_setup_url(url: str) -> None:
    try:
        webbrowser.open(url)
    except webbrowser.Error:
        pass  # The URL is already printed for manual completion.


def _wait_for_browser_setup(url: str, instructions: str) -> None:
    message = f"{instructions} Sign in with the same Bifrost account as the CLI. Open {url}."
    if not _can_open_browser():
        raise click.ClickException(f"{message} Then run this command again.")
    click.echo(message, err=True)
    _open_setup_url(url)
    click.prompt("Press Enter when GitHub setup is complete", default="", show_default=False, err=True)


async def _latest_app_setup(client: BifrostClient, source: str) -> dict[str, Any] | None:
    response = (
        await client.get(APP_SETUP)
        if source == "workspace"
        else await client.get(APP_SETUP, params={"purpose": source})
    )
    _check_response(response, "Could not read GitHub App setup")
    return response.json()


@connections_group.command("setup")
@click.option("--source", type=SOURCE_TYPES, default="workspace", show_default=True)
@click.option("--personal-token", is_flag=True, help="Open personal token setup for the selected source.")
@click.option("--reuse-workspace-app", is_flag=True, help="Start private Solution access using the workspace App.")
@click.option("--org", help="Solution organization ID or name. Defaults to your organization.")
@click.option("--global", "is_global", is_flag=True, help="Use the Global Solution scope.")
@click.option("--no-browser", is_flag=True, help="Print the setup URL without opening a browser.")
@click.pass_context
@pass_resolver
@run_async
async def setup_connection(
    ctx: click.Context, source: str, personal_token: bool, reuse_workspace_app: bool,
    org: str | None, is_global: bool, no_browser: bool, *, client: BifrostClient, **_kwargs: Any,
) -> None:
    """Open GitHub setup in Bifrost. GitHub approvals happen in the browser."""
    if source == "workspace" and (org is not None or is_global or reuse_workspace_app):
        raise click.UsageError("--org, --global and --reuse-workspace-app apply only to Solution repositories.", ctx)
    if personal_token and reuse_workspace_app:
        raise click.UsageError("Choose a personal token or a workspace App.", ctx)
    scope = None
    if source == "solution" and (org is not None or is_global or reuse_workspace_app):
        organization_id = await _resolve_install_org(client, org, is_global)
        scope = organization_id or "global"
        if reuse_workspace_app:
            response = await client.post("/api/github/app/reuse", json={"organization_id": organization_id})
            _check_response(response, "Could not reuse the workspace App")
    url = _setup_url(client, "token" if personal_token and source == "workspace" else source, scope)
    if personal_token and source == "solution":
        url += "&auth=token"
    click.echo(url)
    if not no_browser and _can_open_browser():
        _open_setup_url(url)


@connections_group.command("setup-status")
@click.option("--source", type=SOURCE_TYPES, default="workspace", show_default=True)
@json_output_option
@click.pass_context
@pass_resolver
@run_async
async def setup_status(
    ctx: click.Context, source: str, *, client: BifrostClient, **_kwargs: Any,
) -> None:
    """Show the latest GitHub App setup for the signed-in Bifrost account."""
    setup = await _latest_app_setup(client, source)
    if setup is None:
        output_result(None, ctx=ctx, human=lambda _: click.echo("No GitHub App setup found."))
        return
    active = setup["stage"] == "connected"
    expired = not active and datetime.fromisoformat(setup["expires_at"]) <= datetime.now(timezone.utc)
    result = {
        "setup_id": setup["setup_id"],
        "purpose": source,
        "stage": setup["stage"],
        "app_name": setup.get("app_name"),
        "expires_at": setup["expires_at"],
        "expired": expired,
        "registration_saved": setup.get("registration_saved", False),
        "recovery": setup.get("recovery"),
        "installations": [] if expired else setup.get("installations", []),
        "source_organization_id": setup.get("source_organization_id"),
        "source_id": setup.get("source_id"),
    }
    status = setup["stage"].replace("_", " ").title()
    if expired:
        status = "Authorization Required" if result["registration_saved"] else "Setup Expired"
    output_result(
        result, ctx=ctx,
        human=lambda row: click.echo(
            f"{row['app_name'] or 'GitHub App'}  "
            f"{status}  "
            f"{row['setup_id']}" + "".join(
                f"\n  Installation {item['id']}  {item['account']}" for item in row["installations"]
            )
        ),
    )


async def _ready_workspace_setup(client: BifrostClient) -> str | None:
    setup = await _latest_app_setup(client, "workspace")
    if setup and setup["stage"] == "ready":
        expires_at = datetime.fromisoformat(setup["expires_at"])
        if expires_at > datetime.now(timezone.utc):
            return setup["setup_id"]
    return None


async def _workspace_setup_id(client: BifrostClient, repository: str, personal_token: bool, connection: str | None = None) -> str | None:
    config = await _workspace_config(client)
    if config["configured"]:
        raise click.ClickException(
            "Workspace Sync is already connected. Disconnect it before creating another connection."
        )
    if connection is not None:
        response = await client.get("/api/github/connections")
        _check_response(response, "Could not read GitHub connections")
        saved = match_git_connection(
            [item for item in response.json()["connections"] if not item.get("workspace_bound")], connection,
        )
        if not saved["can_write"]:
            raise click.ClickException("Workspace Sync requires a connection with write access.")
        repo = repository.strip().rstrip("/").removesuffix(".git").removeprefix("https://github.com/")
        prepared = await client.post(f"/api/github/connections/{saved['id']}/workspace", json={"repository": repo})
        _check_response(prepared, "Could not verify workspace access")
        return prepared.json()["setup_id"]
    if personal_token:
        if not config.get("token_saved") or config.get("auth_kind") == "app":
            _wait_for_browser_setup(
                _setup_url(client, "token"),
                "Validate and save a personal token in Workspace Sync. Leave the connection review to the CLI",
            )
            config = await _workspace_config(client)
        if config["configured"] or not config.get("token_saved") or config.get("auth_kind") == "app":
            raise click.ClickException("Workspace Sync requires a saved personal token and an unconnected workspace.")
        return None

    setup_id = await _ready_workspace_setup(client)
    if setup_id is None:
        _wait_for_browser_setup(
            _setup_url(client, "workspace"),
            f"In Workspace Sync, authorize a GitHub App and select {repository}. Leave the connection review to the CLI",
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
            _setup_url(client, "solution", solution.get("organization_id") or "global"),
            f"In GitHub Connections, authorize a GitHub App for {scope} with access to {repository}",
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
@click.option("--connection", help="Saved GitHub connection name or ID.")
@click.option("--git-source-id", type=click.UUID, help="Authorized Solution Git source ID.")
@click.option("--public", "public_repository", is_flag=True, help="Connect a public Solution repository without an App.")
@click.option("--personal-token", is_flag=True, help="Use a saved Personal Access Token for Workspace Sync.")
@click.option("--strategy", type=click.Choice(["publish-local", "start-from-remote", "reconcile"]), help="Workspace connection strategy.")
@click.option("--decision", multiple=True, help="Resolve a Workspace conflict as PATH=local or PATH=remote.")
@click.option("--confirm-destructive", is_flag=True, help="Allow the Workspace strategy to discard reviewed local content.")
@click.pass_context
@pass_resolver
def create_connection(
    ctx: click.Context, repository: str, source: str, solution_ref: str | None, git_ref: str, subpath: str | None,
    git_source_id: UUID | None, connection: str | None, public_repository: bool, personal_token: bool,
    strategy: str | None, decision: tuple[str, ...],
    confirm_destructive: bool, *, client: BifrostClient, **_kwargs: Any,
) -> None:
    """Connect an existing workspace or Solution to a repository."""
    if connection is not None and (public_repository or personal_token or git_source_id is not None):
        raise click.UsageError("--connection cannot be combined with --public, --personal-token or --git-source-id.", ctx)
    _require_correct_target(ctx, source, solution_ref)
    if solution_ref is not None:
        if personal_token:
            raise click.UsageError("--personal-token applies only to Workspace Sync.", ctx)
        if strategy or decision or confirm_destructive:
            raise click.UsageError("Workspace strategy options apply only to Workspace Sync.", ctx)
        if public_repository and git_source_id is not None:
            raise click.UsageError("--public and --git-source-id are mutually exclusive.", ctx)

        async def connect() -> None:
            solution = await resolve_solution_git_ref(client, solution_ref)
            if connection is not None:
                source_id = await named_solution_source(client, connection, solution.get("organization_id"))
            else:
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
    setup_id = asyncio.run(_workspace_setup_id(client, repository, personal_token, connection))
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
