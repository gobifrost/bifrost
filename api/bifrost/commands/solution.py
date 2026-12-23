"""CLI command ``bifrost solution`` (and the top-level ``bifrost deploy``).

A Solution is an installable surface (success-criteria §3). These commands are
the disconnected-install writer and are **non-interactive by contract**:
``deploy`` always applies the full bundle, so the whole create → deploy → run
loop runs headless (criterion 17).

* ``bifrost solution create`` — scaffold a descriptor and create an install.
* ``bifrost solution init`` — alias for ``create``.
* ``bifrost solution deploy`` (alias: top-level ``bifrost deploy``) — read the
  descriptor, resolve an install on the selected instance, zip the workspace,
  and POST it to ``/api/solutions/{id}/deploy``.

Apps/forms/agents/tables bundling joins in their sub-plans; Sub-plan 1 wires the
load-bearing workflow path.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from collections.abc import Mapping
from typing import Any
from uuid import UUID, uuid5

import click
import httpx
import yaml

from bifrost.client import BifrostClient
from bifrost.commands.base import json_output_option, output_result
from bifrost.credentials import resolve_environment_url
from bifrost.org_target import org_option, resolve_org_target
from bifrost.platform_jobs import poll_platform_job
from bifrost.refs import RefResolver
from bifrost.solution_jobs import DEPLOY_JOB_TIMEOUT_SECONDS
from bifrost.solution_binding import (
    SolutionBindingError,
    binding_from_install,
    read_solution_binding,
    resolve_install_ref,
    write_solution_binding,
)
from bifrost.solution_descriptor import (
    DESCRIPTOR_FILENAME,
    SolutionDescriptor,
    find_solution_root,
    is_solution_workspace,
    load_descriptor,
)

@click.group(name="solution", help="Manage Solution installs (installable surfaces).")
def solution_group() -> None:
    pass


def _write_solution_descriptor(
    workspace: pathlib.Path,
    slug: str,
    name: str | None,
    version: str,
    allow_outbound_access: bool,
    allow_inbound_access: bool = True,
) -> pathlib.Path:
    workspace.mkdir(parents=True, exist_ok=True)
    descriptor = workspace / DESCRIPTOR_FILENAME
    if descriptor.exists():
        raise click.ClickException(f"{descriptor} already exists")
    descriptor.write_text(
        yaml.safe_dump(
            {
                "slug": slug,
                "name": name or slug,
                "version": version,
                "allow_outbound_access": allow_outbound_access,
                "allow_inbound_access": allow_inbound_access,
            },
            sort_keys=False,
        )
    )
    return descriptor


async def _post_create_install_for_descriptor(
    client,
    descriptor: SolutionDescriptor,
    target_org_id: str | None,
    allow_sdk_access: bool,
) -> Any:
    create = await client.post("/api/solutions", json={
        "slug": descriptor.slug,
        "name": descriptor.name,
        "organization_id": target_org_id,
        "allow_outbound_access": descriptor.allow_outbound_access,
        "allow_inbound_access": descriptor.allow_inbound_access,
        "allow_sdk_access": allow_sdk_access,
        "git_connected": descriptor.git_connected,
        "git_repo_url": descriptor.git_repo_url,
        "repo_subpath": descriptor.repo_subpath,
        "git_ref": descriptor.git_ref,
    })
    if create.status_code not in (200, 201):
        raise click.ClickException(
            f"Failed to create install: {create.status_code} {create.text}"
        )
    return create


def _create_solution_workspace(
    path: str,
    slug: str,
    name: str | None,
    version: str,
    allow_outbound_access: bool,
    allow_inbound_access: bool,
    allow_sdk_access: bool,
    org: str | None,
    is_global: bool,
    api_url: str | None,
) -> None:
    workspace = pathlib.Path(path)
    descriptor_path = _write_solution_descriptor(
        workspace, slug, name, version, allow_outbound_access, allow_inbound_access,
    )
    descriptor = load_descriptor(workspace)
    remote_created = False

    async def _run() -> None:
        nonlocal remote_created
        selected_url = api_url or resolve_environment_url(workspace)
        client = BifrostClient.get_instance(
            require_auth=True,
            api_url=selected_url,
        )
        target_org_id = await _resolve_install_org(client, org, is_global)
        create = await _post_create_install_for_descriptor(
            client, descriptor, target_org_id, allow_sdk_access
        )
        remote_created = True
        try:
            install = create.json()
            binding = binding_from_install(
                install,
                descriptor_slug=descriptor.slug,
            )
        except (ValueError, SolutionBindingError) as exc:
            raise click.ClickException(
                "Created Solution install, but failed to read its identity from the "
                f"response: {exc}."
            ) from exc
        click.echo(f"Wrote {descriptor_path}")
        click.echo(f"Created Solution install {binding.solution_id}.")

    try:
        asyncio.run(_run())
    except Exception:
        if not remote_created and descriptor_path.exists():
            descriptor_path.unlink()
        raise


@solution_group.command(name="create", help="Create a Solution workspace and remote install.")
@click.argument("path", type=click.Path(file_okay=False), default=".")
@click.option("--slug", required=True, help="Solution slug (definition identity).")
@click.option("--name", default=None, help="Display name (defaults to slug).")
@click.option("--version", "version", default="0.1.0", show_default=True,
              help="Bundle version recorded on the install at deploy time.")
@click.option("--allow-outbound-access/--no-allow-outbound-access", "allow_outbound_access",
              default=None, help="Let the install fall back to shared _repo resources.")
@click.option("--global-repo-access/--no-global-repo-access", "legacy_global_repo_access",
              default=None, hidden=True, help="Deprecated: use --allow-outbound-access.")
@click.option("--allow-inbound-access/--no-allow-inbound-access", "allow_inbound_access",
              default=None, help="Let other installs target this one via per-call solution refs.")
@click.option("--allow-sdk-access/--no-allow-sdk-access", "allow_sdk_access",
              default=None, help="Publish this install's SDK to other workflows and Solutions.")
@click.option("--url", "api_url", default=None, help="Bifrost instance URL (default: current profile).")
@org_option
def create_cmd(
    path: str,
    slug: str,
    name: str | None,
    version: str,
    allow_outbound_access: bool | None,
    legacy_global_repo_access: bool | None,
    allow_inbound_access: bool | None,
    allow_sdk_access: bool | None,
    org: str | None,
    is_global: bool,
    api_url: str | None,
) -> None:
    """Create a local descriptor and an empty remote install."""
    _create_solution_workspace(
        path, slug, name, version,
        _resolve_outbound_flag(allow_outbound_access, legacy_global_repo_access),
        _resolve_inbound_flag(allow_inbound_access),
        _resolve_inbound_flag(allow_sdk_access),
        org, is_global, api_url,
    )


def _resolve_outbound_flag(new: bool | None, legacy: bool | None) -> bool:
    """Merge the canonical and deprecated outbound flags (new wins, default off)."""
    if new is not None:
        return new
    if legacy is not None:
        return legacy
    return False


def _resolve_inbound_flag(value: bool | None) -> bool:
    """Resolve the inbound flag; absent means "allowed" (the install default)."""
    return True if value is None else value


def _resolve_optional_outbound_flag(new: bool | None, legacy: bool | None) -> bool | None:
    """Merge outbound flags for PATCH; ``None`` means "leave unchanged"."""
    if new is not None:
        return new
    return legacy


@solution_group.command(
    name="init",
    help="Alias for `solution create`: scaffold and create a remote install.",
)
@click.argument("path", type=click.Path(file_okay=False), default=".")
@click.option("--slug", required=True, help="Solution slug (definition identity).")
@click.option("--name", default=None, help="Display name (defaults to slug).")
@click.option("--version", "version", default="0.1.0", show_default=True,
              help="Bundle version recorded on the install at deploy time.")
@click.option("--allow-outbound-access/--no-allow-outbound-access", "allow_outbound_access",
              default=None, help="Let the install fall back to shared _repo resources.")
@click.option("--global-repo-access/--no-global-repo-access", "legacy_global_repo_access",
              default=None, hidden=True, help="Deprecated: use --allow-outbound-access.")
@click.option("--allow-inbound-access/--no-allow-inbound-access", "allow_inbound_access",
              default=None, help="Let other installs target this one via per-call solution refs.")
@click.option("--allow-sdk-access/--no-allow-sdk-access", "allow_sdk_access",
              default=None, help="Publish this install's SDK to other workflows and Solutions.")
@click.option("--url", "api_url", default=None, help="Bifrost instance URL (default: current profile).")
@org_option
def init_cmd(
    path: str,
    slug: str,
    name: str | None,
    version: str,
    allow_outbound_access: bool | None,
    legacy_global_repo_access: bool | None,
    allow_inbound_access: bool | None,
    allow_sdk_access: bool | None,
    org: str | None,
    is_global: bool,
    api_url: str | None,
) -> None:
    """Backward-compatible alias for ``bifrost solution create``."""
    _create_solution_workspace(
        path, slug, name, version,
        _resolve_outbound_flag(allow_outbound_access, legacy_global_repo_access),
        _resolve_inbound_flag(allow_inbound_access),
        _resolve_inbound_flag(allow_sdk_access),
        org, is_global, api_url,
    )


@solution_group.command(
    name="update",
    help="Edit install-local fields (name, scope, access gates) of an existing install.",
)
@click.argument("path", type=click.Path(file_okay=False), default=".")
@click.option("--solution", "solution_ref", default=None,
              help="Install id or unique slug (default: workspace binding or descriptor slug).")
@click.option("--name", default=None, help="New display name.")
@click.option("--allow-outbound-access/--no-allow-outbound-access", "allow_outbound_access",
              default=None, help="Let the install fall back to shared _repo resources.")
@click.option("--global-repo-access/--no-global-repo-access", "legacy_global_repo_access",
              default=None, hidden=True, help="Deprecated: use --allow-outbound-access.")
@click.option("--allow-inbound-access/--no-allow-inbound-access", "allow_inbound_access",
              default=None, help="Let other installs target this one via per-call solution refs.")
@click.option("--allow-sdk-access/--no-allow-sdk-access", "allow_sdk_access",
              default=None, help="Publish this install's SDK to other workflows and Solutions.")
@click.option("--url", "api_url", default=None, help="Bifrost instance URL (default: current profile).")
@org_option
def update_cmd(
    path: str,
    solution_ref: str | None,
    name: str | None,
    allow_outbound_access: bool | None,
    legacy_global_repo_access: bool | None,
    allow_inbound_access: bool | None,
    allow_sdk_access: bool | None,
    org: str | None,
    is_global: bool,
    api_url: str | None,
) -> None:
    """PATCH install-local fields; fields not passed are left unchanged.

    Install selection follows the binding/``--solution``/descriptor-slug rule
    (like ``bind``/``deploy``). ``--org``/``--global`` set the install's NEW
    scope — they do not select it.
    """
    workspace = _workspace_from_path_arg(path)
    if not is_solution_workspace(workspace):
        raise click.ClickException(
            f"No {DESCRIPTOR_FILENAME} in {workspace} - not a Solution workspace. "
            f"Run `bifrost solution init` first."
        )
    descriptor = load_descriptor(workspace)

    body: dict[str, Any] = {}
    if name is not None:
        body["name"] = name
    outbound = _resolve_optional_outbound_flag(
        allow_outbound_access, legacy_global_repo_access
    )
    if outbound is not None:
        body["allow_outbound_access"] = outbound
    if allow_inbound_access is not None:
        body["allow_inbound_access"] = allow_inbound_access
    if allow_sdk_access is not None:
        body["allow_sdk_access"] = allow_sdk_access
    scope_selected = org is not None or is_global

    if not body and not scope_selected:
        raise click.UsageError(
            "Nothing to update: pass --name, --org/--global, "
            "--allow-outbound-access, --allow-inbound-access, or --allow-sdk-access."
        )

    async def _run() -> None:
        client = _client_for_solution_workspace(workspace, api_url)
        if scope_selected:
            body["organization_id"] = await _resolve_install_org(client, org, is_global)
        binding = await _resolve_solution_install(
            client, workspace, descriptor, solution_ref
        )
        resp = await client.patch(f"/api/solutions/{binding.solution_id}", json=body)
        if resp.status_code != 200:
            raise click.ClickException(
                f"Failed to update install ({resp.status_code}): {resp.text[:200]}"
            )
        updated = resp.json()
        scope = updated.get("organization_id")
        click.echo(
            f"Updated Solution install {binding.solution_id} "
            f"(name={updated.get('name')!r}, "
            f"allow_outbound_access={updated.get('allow_outbound_access')}, "
            f"allow_inbound_access={updated.get('allow_inbound_access')}, "
            f"allow_sdk_access={updated.get('allow_sdk_access')}, "
            f"scope={'global' if not scope else scope})."
        )

    asyncio.run(_run())


async def list_solution_installs(client: BifrostClient) -> list[dict[str, Any]]:
    response = await client.get("/api/solutions")
    if response.status_code != 200:
        raise click.ClickException(
            f"Failed to list Solution installs ({response.status_code}): {response.text[:200]}"
        )
    return response.json()["solutions"]


async def resolve_solution_git_ref(client: BifrostClient, solution_ref: str) -> dict[str, Any]:
    """Resolve an install id or unambiguous slug for managed Git operations."""
    installs = await list_solution_installs(client)
    matches = [install for install in installs if install.get("id") == solution_ref]
    if not matches:
        matches = [install for install in installs if install.get("slug") == solution_ref]
    if not matches:
        raise click.ClickException(f"No Solution install found for {solution_ref!r}.")
    if len(matches) > 1:
        ids = ", ".join(str(install.get("id")) for install in matches)
        raise click.ClickException(
            f"Solution slug {solution_ref!r} is ambiguous; use an install id: {ids}"
        )
    return matches[0]


def match_git_connection(sources: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """Resolve an ID or unambiguous name only within the requested scope."""
    matches = [source for source in sources if source["id"] == name]
    if not matches:
        matches = [
            source for source in sources
            if (source.get("name") or source["app_name"]).casefold() == name.casefold()
        ]
    if len(matches) > 1:
        raise click.ClickException("Multiple connections have this name. Specify the connection ID.")
    if not matches or not matches[0]["enabled"]:
        raise click.ClickException("No enabled GitHub connection matches in this organization.")
    return matches[0]


async def named_solution_source(
    client: BifrostClient, name: str, organization_id: str | None, explicit: bool = True,
) -> str:
    params = {"organization_id": organization_id or ""} if explicit else {}
    response = await client.get("/api/solutions/git-sources", params=params)
    if response.status_code != 200:
        raise click.ClickException(f"Could not list GitHub connections ({response.status_code}).")
    return match_git_connection(response.json()["sources"], name)["id"]


_DEPLOY_FREQUENCIES = click.Choice(["off", "webhook", "15m", "hourly", "6h", "daily"])


def _deployment_options(git_ref: str | None, branch: str | None, latest_release: bool,
                        auto_deploy: str | None) -> tuple[str | None, dict[str, str]]:
    if sum((git_ref is not None, branch is not None, latest_release)) > 1:
        raise click.UsageError("Choose one of --branch, --latest-release or --ref.")
    if auto_deploy not in (None, "off") and not (branch or latest_release):
        raise click.UsageError("Automatic deployment requires --branch or --latest-release.")
    options = {}
    if latest_release or branch:
        options["git_tracking"] = "latest_release" if latest_release else "branch"
        options["git_auto_deploy"] = auto_deploy or "off"
    else:
        options.update(git_tracking="ref", git_auto_deploy="off")
    return (None if latest_release else branch or git_ref or "main"), options


@solution_group.command(
    name="install-repo",
    help="Install a Solution from a repository and make Git its sole writer.",
)
@click.argument("repository_url")
@click.option("--subpath", "repo_subpath", default=None, help="Solution workspace path inside the repository.")
@click.option("--ref", "git_ref", help="Keep a fixed tag or legacy Git ref (default main).")
@click.option("--branch", help="Follow commits on this branch.")
@click.option("--latest-release", is_flag=True, help="Follow GitHub's latest stable release, excluding drafts and prereleases.")
@click.option("--auto-deploy", type=_DEPLOY_FREQUENCIES, help="Opt into automatic updates for a branch or latest stable release.")
@click.option("--connection", help="Saved GitHub connection name or ID in the install organization.")
@click.option("--git-source-id", default=None, help="Authorized Solution GitHub App source UUID.")
@click.option("--allow-sdk-access/--no-allow-sdk-access", default=True, help="Permit calls to published Python exports on a new installation.")
@org_option
def install_repo_cmd(repository_url: str, allow_sdk_access: bool, repo_subpath: str | None, git_ref: str | None, branch: str | None, latest_release: bool, auto_deploy: str | None, git_source_id: str | None, connection: str | None, org: str | None, is_global: bool) -> None:
    """Install from Git; local ``solution deploy`` is refused afterwards."""

    git_ref, deployment = _deployment_options(git_ref, branch, latest_release, auto_deploy)
    if connection is not None and git_source_id is not None:
        raise click.UsageError("Specify either --connection or --git-source-id.")

    async def _run() -> int:
        client = BifrostClient.get_instance(require_auth=True)
        target = await resolve_org_target(org, is_global, RefResolver(client))
        source_id = await named_solution_source(
            client, connection, target.organization_id, target.is_set,
        ) if connection is not None else git_source_id
        response = await client.post(
            "/api/solutions/install/from-repo",
            json={
                "repo_url": repository_url,
                **({} if allow_sdk_access else {"allow_sdk_access": False}),
                "repo_subpath": repo_subpath,
                "git_ref": git_ref,
                **deployment,
                **({"git_source_id": source_id} if source_id is not None else {}),
                **({"organization_id": target.organization_id} if target.is_set else {}),
            },
        )
        if response.status_code != 202:
            raise click.ClickException(
                f"Repository install failed ({response.status_code}): {response.text[:200]}"
            )
        job_id = response.json().get("deploy_job_id")
        if not isinstance(job_id, str):
            raise click.ClickException("Repository install did not return a deploy job id.")
        click.echo(f"Installing Git-connected Solution (job {job_id})...")
        return await _poll_deploy_job(client, job_id, action="Install")

    rc = asyncio.run(_run())
    if rc:
        raise SystemExit(rc)


@solution_group.group(name="git", help="Connect or disconnect a managed Solution repository.")
def solution_git_group() -> None:
    pass


def _render_solution_git_sources(result: dict[str, Any]) -> None:
    sources = result["sources"]
    if not sources:
        click.echo("No saved Solution Git sources in this scope.")
        return
    for source in sources:
        status = "Connected" if source["enabled"] else "Disconnected"
        click.echo(f"{source['id']}  {status}  {source.get('name') or source['app_name']}")
        for repository in source["repositories"]:
            click.echo(f"  {repository['full_name']}")


@solution_git_group.command(name="sources", help="List saved private repository sources, including disconnected sources.")
@org_option
@json_output_option
@click.pass_context
def solution_git_sources_cmd(ctx: click.Context, org: str | None, is_global: bool) -> None:
    async def _run() -> None:
        client = BifrostClient.get_instance(require_auth=True)
        target = await resolve_org_target(org, is_global, RefResolver(client))
        params = {"organization_id": target.organization_id or ""} if target.is_set else {}
        response = await client.get("/api/solutions/git-sources", params=params)
        if response.status_code != 200:
            raise click.ClickException(f"Could not list Solution Git sources ({response.status_code}): {response.text[:200]}")
        output_result(response.json(), ctx=ctx, human=_render_solution_git_sources)
    asyncio.run(_run())


@solution_git_group.command(name="refs")
@click.argument("repository_url")
@click.option("--connection", help="Saved GitHub connection name or ID. Omit for public repositories.")
@org_option
@json_output_option
@click.pass_context
def solution_git_refs_cmd(
    ctx: click.Context, repository_url: str, connection: str | None, org: str | None, is_global: bool,
) -> None:
    """List branches, tags and GitHub releases. Pass the desired value to --ref."""
    def render(data: dict[str, Any]) -> None:
        for kind in ("releases", "tags", "branches"):
            for ref in data[kind]:
                if ref.get("draft"):
                    continue
                label = " (prerelease)" if ref.get("prerelease") else ""
                click.echo(f"{kind}  {ref['value']}  {ref['name']}{label}")

    async def run() -> None:
        client = BifrostClient.get_instance(require_auth=True)
        target = await resolve_org_target(org, is_global, RefResolver(client))
        params = {"repository_url": repository_url}
        if target.is_set:
            params["organization_id"] = target.organization_id or ""
        if connection is not None:
            params["source_id"] = await named_solution_source(
                client, connection, target.organization_id, target.is_set,
            )
        response = await client.get("/api/solutions/git-references", params=params)
        if response.status_code != 200:
            raise click.ClickException(f"Could not list GitHub references ({response.status_code}): {response.text[:200]}")
        output_result(response.json(), ctx=ctx, human=render)

    asyncio.run(run())


@solution_git_group.command(name="delete-source")
@click.argument("source_id", type=click.UUID)
@org_option
def solution_git_delete_source_cmd(source_id: UUID, org: str | None, is_global: bool) -> None:
    """Delete a disconnected Git source and its saved credentials from Bifrost."""
    async def _run() -> None:
        client = BifrostClient.get_instance(require_auth=True)
        target = await resolve_org_target(org, is_global, RefResolver(client))
        params = {"organization_id": target.organization_id or "GLOBAL"} if target.is_set else {}
        response = await client.delete(f"/api/github/app/solution-sources/{source_id}/credentials", params=params)
        if response.status_code != 204:
            raise click.ClickException(
                f"Could not delete Solution Git source ({response.status_code}): {response.text[:200]}"
            )
        click.echo(f"Deleted Solution Git source {source_id} and its saved credentials from Bifrost.")

    asyncio.run(_run())


@solution_git_group.command(name="connect")
@click.argument("solution_ref")
@click.argument("repository_url")
@click.option("--subpath", "repo_subpath", default=None, help="Solution workspace path inside the repository.")
@click.option("--ref", "git_ref", help="Keep a fixed tag or legacy Git ref (default main).")
@click.option("--branch", help="Follow commits on this branch.")
@click.option("--latest-release", is_flag=True, help="Follow GitHub's latest stable release, excluding drafts and prereleases.")
@click.option("--auto-deploy", type=_DEPLOY_FREQUENCIES, help="Opt into automatic updates for a branch or latest stable release.")
@click.option("--connection", help="Saved GitHub connection name or ID in the install organization.")
@click.option("--git-source-id", default=None, help="Authorized Solution GitHub App source UUID. Omit for a public repository.")
def solution_git_connect_cmd(
    solution_ref: str, repository_url: str, repo_subpath: str | None, git_ref: str | None, branch: str | None, latest_release: bool, auto_deploy: str | None, git_source_id: str | None,
    connection: str | None,
) -> None:
    """Connect an existing install; repository updates become its sole writer."""

    git_ref, deployment = _deployment_options(git_ref, branch, latest_release, auto_deploy)
    if connection is not None and git_source_id is not None:
        raise click.UsageError("Specify either --connection or --git-source-id.")
    client = BifrostClient.get_instance(require_auth=True)

    async def _run() -> None:
        solution = await resolve_solution_git_ref(client, solution_ref)
        source_id = await named_solution_source(
            client, connection, solution.get("organization_id"),
        ) if connection is not None else git_source_id
        await connect_solution_git(client, solution["id"], repository_url, repo_subpath, git_ref, source_id, deployment)

    asyncio.run(_run())


async def connect_solution_git(
    client: BifrostClient,
    solution_id: str,
    repository_url: str,
    repo_subpath: str | None,
    git_ref: str | None,
    git_source_id: str | None,
    deployment: dict[str, str] | None = None,
) -> None:
    response = await client.patch(
        f"/api/solutions/{solution_id}",
        json={
            "git_connected": True,
            "git_source_id": git_source_id,
            "git_repo_url": repository_url,
            "repo_subpath": repo_subpath,
            "git_ref": git_ref,
            **(deployment or {}),
        },
    )
    if response.status_code != 200:
        raise click.ClickException(
            f"Failed to connect Solution Git ({response.status_code}): {response.text[:200]}"
        )
    click.echo(f"Connected Solution install {solution_id} to Git. Repository sync is now its only writer.")


@solution_git_group.command(name="disconnect")
@click.argument("solution_ref")
def solution_git_disconnect_cmd(solution_ref: str) -> None:
    """Disconnect Git so future updates are manual Solution deployments."""
    client = BifrostClient.get_instance(require_auth=True)
    asyncio.run(disconnect_solution_git(client, solution_ref))


async def disconnect_solution_git(client: BifrostClient, solution_ref: str) -> None:
    solution = await resolve_solution_git_ref(client, solution_ref)
    response = await client.patch(
        f"/api/solutions/{solution['id']}", json={"git_connected": False}
    )
    if response.status_code != 200:
        raise click.ClickException(
            f"Failed to disconnect Solution Git ({response.status_code}): {response.text[:200]}"
        )
    click.echo(f"Disconnected Solution install {solution['id']} from Git. Future updates require an explicit deploy.")


@solution_group.command(name="sync", help="Update a Git-connected Solution from its configured ref.")
@click.argument("solution_ref")
def solution_sync_cmd(solution_ref: str) -> None:
    """Ask the server's sole Git writer to update the selected Solution."""

    async def _run() -> None:
        client = BifrostClient.get_instance(require_auth=True)
        solution = await resolve_solution_git_ref(client, solution_ref)
        response = await client.post(f"/api/solutions/{solution['id']}/sync", json={})
        if response.status_code not in {200, 202}:
            raise click.ClickException(
                f"Solution Git sync failed ({response.status_code}): {response.text[:200]}"
            )
        result = response.json()
        job_id = result.get("job_id") or result.get("deploy_job_id")
        if isinstance(job_id, str):
            completed = await poll_platform_job(client, job_id, label="Syncing Solution")
            output_result(completed)
            return
        # The current endpoint executes synchronously despite returning 202.
        # Preserve its REST contract rather than inventing a second job system.
        output_result(result)

    asyncio.run(_run())


def _workspace_from_path_arg(path: str) -> pathlib.Path:
    """Resolve a command's PATH argument to the solution root.

    An explicit path is honored as-is; the implicit default "." walks up like
    `start` does, so sibling commands (bind/pull/deploy) don't fail one
    directory deep in the workspace (issue #462).
    """
    if path == ".":
        root = find_solution_root(pathlib.Path.cwd())
        if root is not None:
            return root
    return pathlib.Path(path).resolve()


def _client_for_solution_workspace(
    workspace: pathlib.Path,
    api_url: str | None,
) -> BifrostClient:
    """Use --url, the workspace selector, or the normal default profile."""
    selected_url = api_url or resolve_environment_url(workspace)
    return BifrostClient.get_instance(require_auth=True, api_url=selected_url)


@solution_group.command(
    name="bind",
    help="Bind this local Solution workspace to an existing install.",
)
@click.argument("path", type=click.Path(exists=True, file_okay=False), default=".")
@click.option("--solution", "solution_ref", required=True, help="Install id or unique slug.")
@click.option("--url", "api_url", default=None, help="Bifrost instance URL (default: current profile).")
def bind_cmd(path: str, solution_ref: str, api_url: str | None) -> None:
    """Bind a local descriptor to an existing remote install without creating one."""
    workspace = _workspace_from_path_arg(path)
    if not is_solution_workspace(workspace):
        raise click.ClickException(
            f"No {DESCRIPTOR_FILENAME} in {workspace} - not a Solution workspace. "
            f"Run `bifrost solution init` first."
        )
    descriptor = load_descriptor(workspace)

    async def _run() -> None:
        client = _client_for_solution_workspace(workspace, api_url)
        resp = await client.get("/api/solutions")
        if resp.status_code != 200:
            raise click.ClickException(
                f"Failed to list installs ({resp.status_code}): {resp.text[:200]}"
            )
        installs = resp.json().get("solutions", [])
        try:
            binding = resolve_install_ref(
                installs,
                solution_ref,
                descriptor_slug=descriptor.slug,
            )
        except SolutionBindingError as exc:
            raise click.ClickException(str(exc)) from exc
        write_solution_binding(workspace, binding)
        click.echo(f"Bound Solution install {binding.solution_id} in .env.")

    asyncio.run(_run())


@solution_group.command(
    name="scaffold-app",
    help="Scaffold a standalone_v2 React app (package.json, vite, main.tsx, App.tsx).",
)
@click.argument("slug")
@click.option("--path", "path", default=None,
              help="App dir inside the solution workspace (default: apps/<slug> under the solution root).")
def scaffold_app_cmd(slug: str, path: str | None) -> None:
    """Write a working v2 app skeleton wired for the CLI-login dev loop."""
    app_dir = _scaffold_app(slug, path)
    click.echo("Next: run `bifrost solution start` from the solution root — it serves the")
    click.echo("app and runs your local workflows behind one origin (no deploy needed).")
    click.echo("Deploy with `bifrost deploy` from the solution root.")
    _ = app_dir


def _scaffold_app(slug: str, path: str | None) -> pathlib.Path:
    """Scaffold a standalone_v2 app skeleton; return its dir. Shared by
    ``scaffold-app`` and ``migrate-app`` so the two never drift."""
    import uuid as _uuid

    # Anchor everything at the SOLUTION ROOT (the dir holding the descriptor),
    # found by walking up from cwd. Guessing the root from the app dir
    # (app_dir.parent.parent) wrote the .bifrost/ manifests OUTSIDE the real
    # root for nested --path values — deploy never saw them.
    root = find_solution_root(pathlib.Path.cwd())
    if root is None:
        raise click.ClickException(
            "Not inside a solution workspace (no solution descriptor found). "
            "Run this from your solution root (created by `bifrost solution init`)."
        )

    app_dir = (pathlib.Path(path) if path else root / "apps" / slug).resolve()
    try:
        # POSIX root-relative: _app_source_dirs compares manifest paths with
        # POSIX separators, so an OS-separator or cwd-relative path here makes
        # the app's .py files double-collect as workflow source on Windows.
        rel_path = app_dir.relative_to(root).as_posix()
    except ValueError:
        raise click.ClickException(f"--path must point inside the solution workspace ({root})")

    if app_dir.exists() and any(app_dir.iterdir()):
        raise click.ClickException(f"{app_dir} already exists and is not empty")
    for rel, content in _v2_scaffold_files(slug).items():
        dest = app_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)

    # Register the app in .bifrost/apps.yaml so `bifrost deploy` finds it (the
    # deployer reads this manifest). Without this the scaffold would be source
    # with no way to deploy — a papercut. Keyed by a fresh UUID (app identity).
    manifest = root / ".bifrost" / "apps.yaml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    data = yaml.safe_load(manifest.read_text()) if manifest.is_file() else None
    data = data or {"apps": {}}
    app_id = str(_uuid.uuid4())
    data.setdefault("apps", {})[app_id] = {
        "id": app_id,
        "slug": slug,
        "name": slug,
        "path": rel_path,
        "app_model": "standalone_v2",
    }
    manifest.write_text(yaml.safe_dump(data, sort_keys=False))

    click.echo(f"Scaffolded standalone_v2 app at {app_dir}")
    click.echo(f"Registered it in {manifest} (id {app_id}).")
    return app_dir


def _v2_scaffold_files(slug: str) -> dict[str, str]:
    """The files for a working standalone_v2 app skeleton.

    Designed so a developer's local ``npm run dev`` works with ZERO token
    pasting: ``vite.config.ts`` reads an optional local URL selector, then asks
    the CLI for that URL's globally stored token. Deployed, the platform calls
    the app's explicit ``mount()`` lifecycle with per-mount bootstrap data.
    Local Vite dev invokes that same lifecycle with the dev env, so one source
    runs in both places.
    """
    pkg = {
        "name": slug,
        "private": True,
        "type": "module",
        "scripts": {"dev": "vite", "build": "vite build", "preview": "vite preview"},
        # The instance-specific `bifrost` SDK is deliberately absent here.
        # `solution start` installs it transiently from the selected instance;
        # deployed builds inject the serving instance's local SDK tarball.
        # Tailwind v4 + clsx/tailwind-merge/cva ship by default so shadcn
        # components are styled out of the box.
        "dependencies": {
            "react": "^18.2.0",
            "react-dom": "^18.2.0",
            "react-router-dom": "^6.22.0",
            "lucide-react": "^0.400.0",
            "class-variance-authority": "^0.7.0",
            "clsx": "^2.1.1",
            "tailwind-merge": "^2.5.4",
        },
        "devDependencies": {
            "@vitejs/plugin-react": "^4.2.0",
            "@tailwindcss/vite": "^4.0.0",
            "tailwindcss": "^4.0.0",
            "tw-animate-css": "^1.2.0",
            "typescript": "^5.4.0",
            "vite": "^5.2.0",
        },
    }
    vite_config = """\
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// Tokenless local dev follows the normal CLI profile selection:
//   1. process env (set by `bifrost solution start`), then
//   2. BIFROST_API_URL from .env in this exact invocation directory, then
//   3. the CLI's selected default profile.
// Deployed, the platform passes these values to the app's mount() lifecycle.
function readBifrostEnv() {
  const out = {
    url: process.env.BIFROST_API_URL || "",
    token: process.env.BIFROST_ACCESS_TOKEN || "",
  };
  const envPath = join(process.cwd(), ".env");
  if (existsSync(envPath)) {
    for (const line of readFileSync(envPath, "utf8").split("\\n")) {
      const m = line.match(/^\\s*BIFROST_API_URL\\s*=\\s*(.*)\\s*$/);
      if (m) {
        const v = m[1].replace(/^["']|["']$/g, "");
        if (!out.url) out.url = v;
      }
    }
  }
  // Fall back to the selected CLI profile, or credentials keyed by the
  // explicit URL above when one is present.
  if (!out.token) {
    try {
      const args = ["auth", "token"];
      if (out.url) args.push("--url", out.url);
      const raw = execFileSync("bifrost", args, {
        encoding: "utf8",
        stdio: ["ignore", "pipe", "ignore"],
      });
      const creds = JSON.parse(raw);
      if (creds.access_token) out.token = creds.access_token;
      if (creds.api_url && !out.url) out.url = creds.api_url;
    } catch {
      // CLI absent / not logged in — leave tokenless; main.tsx surfaces the
      // unauthenticated state rather than crashing the dev server.
    }
  }
  return out;
}

export default defineConfig(({ command }) => {
  const env = readBifrostEnv();
  // SECURITY: the dev token is injected ONLY for `vite` (serve / `npm run dev`),
  // never for `vite build`. Baking BIFROST_ACCESS_TOKEN into the production
  // bundle via `define` would ship a usable credential to every app user
  // (Codex R6-P1-c). In a deployed build the token comes from the platform's
  // per-mount bootstrap at runtime; the bundle stays tokenless.
  const define =
    command === "serve"
      ? {
          "import.meta.env.VITE_BIFROST_API_URL": JSON.stringify(env.url),
          "import.meta.env.VITE_BIFROST_TOKEN": JSON.stringify(env.token),
          "import.meta.env.VITE_BIFROST_APP_ID": JSON.stringify(process.env.VITE_BIFROST_APP_ID || ""),
          "import.meta.env.VITE_BIFROST_ORG_ID": JSON.stringify(process.env.VITE_BIFROST_ORG_ID || null),
        }
      : {};
  return {
    plugins: [react(), tailwindcss()],
    define,
    // `@/` → src, so shadcn component source (which imports `@/lib/utils` and
    // `@/components/ui/*`) resolves the same as in the shadcn docs.
    resolve: { alias: { "@": join(process.cwd(), "src") } },
  };
});
"""
    index_html = f"""\
<!doctype html>
<html lang="en" class="h-full">
  <head>
    <meta charset="UTF-8" />
    <meta name="bifrost-app-runtime" content="mount-v1" />
    <title>{slug}</title>
  </head>
  <body class="h-full">
    <div id="root" class="h-full"></div>
    <script type="module" src="/src/main.tsx"></script>
  </body>
</html>
"""
    main_tsx = """\
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import { BifrostProvider } from "bifrost";

import App from "./App";
import "./index.css";

export interface BifrostAppBootstrap {
  basename: string;
  baseUrl: string;
  token: string;
  orgScope: string | null;
  appId: string | null;
  /** Owning Solution supplied by the platform host. */
  solutionId?: string | null;
  onLogout: () => void;
  onConnectionRequired?: (request: {
    connectionId: string;
    kind: "integration" | "mcp_server";
  }) => void;
  theme: "light" | "dark";
}

interface BifrostAppModule {
  mount: (mountEl: HTMLElement, bootstrap: BifrostAppBootstrap) => () => void;
}

declare global {
  interface Window {
    __BIFROST_APP_MODULES__?: Map<string, BifrostAppModule>;
  }
}

export function mount(mountEl: HTMLElement, bootstrap: BifrostAppBootstrap) {
  const root = createRoot(mountEl);
  root.render(
    <StrictMode>
      <BifrostProvider
        baseUrl={bootstrap.baseUrl}
        token={bootstrap.token}
        orgScope={bootstrap.orgScope}
        appId={bootstrap.appId}
        solutionId={bootstrap.solutionId}
        theme={bootstrap.theme}
        supportsTheme
        onLogout={bootstrap.onLogout}
        onConnectionRequired={bootstrap.onConnectionRequired}
      >
        <BrowserRouter basename={bootstrap.basename}>
          <App />
        </BrowserRouter>
      </BifrostProvider>
    </StrictMode>,
  );
  return () => root.unmount();
}

// Register the reusable factory under this immutable entry's canonical URL.
// Child chunks import this exact URL, so the browser evaluates the graph once.
(window.__BIFROST_APP_MODULES__ ??= new Map()).set(import.meta.url, { mount });

// Vite dev serves this entry directly; production mounting is owned by the host.
if (import.meta.env.DEV) {
  const mountEl = document.getElementById("root");
  if (!mountEl) throw new Error("Missing #root mount element");
  mount(mountEl, {
    basename: "/",
    baseUrl: import.meta.env.VITE_BIFROST_API_URL ?? window.location.origin,
    token: import.meta.env.VITE_BIFROST_TOKEN ?? "",
    orgScope: import.meta.env.VITE_BIFROST_ORG_ID ?? null,
    appId: import.meta.env.VITE_BIFROST_APP_ID ?? null,
    onLogout: () => window.location.assign("/login"),
    theme: document.documentElement.classList.contains("dark") ? "dark" : "light",
  });
}
"""
    app_tsx = """\
import { Link, NavLink, Outlet, Route, Routes } from "react-router-dom";
import { BifrostHeader } from "bifrost";

// One list drives the navigation. To add a section, add an entry here and a
// matching <Route> below. Paths are relative to the App's base URL.
const NAV = [
  { to: "/", label: "Home", end: true },
  { to: "/about", label: "About" },
];

// The shell renders once: the header, then `main` as the only scroller. The
// header shows NAV as a tab row on wide screens and inside its menu button on
// phones; NavLink marks the active section. Pages render into <Outlet />.
function Shell() {
  return (
    <div className="flex h-full min-h-0 flex-col bg-background text-foreground">
      <BifrostHeader title="My App" nav={{ items: NAV, link: NavLink }} />
      <main className="min-h-0 flex-1 overflow-auto">
        <Outlet />
      </main>
    </div>
  );
}

function Home() {
  // This button is a placeholder: wire it to one of your workflows.
  // Workflow hooks from "bifrost" (pick by intent, like React Query):
  //   useWorkflowQuery(ref)    → READ: runs on mount; returns { data, refresh }.
  //   useWorkflowMutation(ref) → ACTION: runs on mutate(); returns
  //                              { mutate, loading, error, data }.
  // A ref is a portable `path::function` ref (e.g. "workflows/my_workflow.py::main")
  // or a workflow name. Avoid raw UUID refs: deploy remaps entity ids per
  // install, so a hardcoded UUID won't resolve once deployed.
  //
  // A button is an action, so it uses the mutation hook:
  //   const wf = useWorkflowMutation<{ message: string }>("workflows/my_workflow.py::main");
  //   <button onClick={() => wf.mutate({})} disabled={wf.loading}>…</button>
  //   {wf.error && <p role="alert" className="text-sm text-destructive">{wf.error.message}</p>}
  //   {wf.data && <pre>{JSON.stringify(wf.data, null, 2)}</pre>}
  return (
    <section className="mx-auto w-full max-w-3xl space-y-4 p-4 md:p-6">
      <h1 className="text-lg font-semibold">Hello from your Bifrost app</h1>
      <button
        type="button"
        className="rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground hover:bg-primary/90"
      >
        Run workflow
      </button>
    </section>
  );
}

function About() {
  return (
    <section className="mx-auto w-full max-w-3xl space-y-2 p-4 md:p-6">
      <h1 className="text-lg font-semibold">About</h1>
      <p className="text-sm text-muted-foreground">
        This route is at /about. Refresh works because the URL is real.
      </p>
    </section>
  );
}

function NotFound() {
  return (
    <section className="mx-auto w-full max-w-3xl space-y-2 p-4 md:p-6">
      <h1 className="text-lg font-semibold">Page not found</h1>
      <Link to="/" className="text-sm text-primary hover:underline">
        Back to Home
      </Link>
    </section>
  );
}

export default function App() {
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route index element={<Home />} />
        <Route path="about" element={<About />} />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}
"""
    env_example = """\
# OPTIONAL. Direct `npm run dev` uses the CLI's selected default profile when
# this app directory has no URL override.
# BIFROST_API_URL=http://localhost:8000
"""
    readme = f"""\
# {slug} — a Bifrost standalone_v2 app

## Local dev (no token pasting)

`bifrost solution start` supplies its selected instance and token to Vite.
Direct `npm run dev` uses the CLI's selected default profile unless this app
directory contains a BIFROST_API_URL override.

    bifrost solution start

The command installs the `bifrost` SDK transiently from the selected instance
without writing that instance into package.json. After the first start, you can
also run `npm run dev` directly at http://localhost:5173.

(To override the selected default for this app, copy `.env.example` to `.env`
in the directory where you run Vite and set BIFROST_API_URL. Authenticate that URL
once with the CLI; its credentials remain in the global credential store.)

## Deploy

The platform builds the app server-side and serves it at `/apps/{slug}`:

    bifrost deploy
"""
    # Tailwind v4 + shadcn token layer, MIRRORING THE PLATFORM (radix-rhea style:
    # teal brand `--primary`, the multiplicative Rhea radius scale, chart/sidebar
    # tokens) so a migrated app looks native — not generic new-york neutral.
    # `@custom-variant dark` wires the `.dark` class BifrostProvider toggles.
    index_css = """\
@import "tailwindcss";
@import "tw-animate-css";

@custom-variant dark (&:is(.dark *));

:root {
  --radius: 0.65rem;
  --background: oklch(1 0 0);
  --foreground: oklch(0.145 0 0);
  --card: oklch(1 0 0);
  --card-foreground: oklch(0.145 0 0);
  --popover: oklch(1 0 0);
  --popover-foreground: oklch(0.145 0 0);
  --primary: oklch(0.38 0.09 220); /* Teal brand color */
  --primary-foreground: oklch(0.985 0 0);
  --secondary: oklch(0.97 0 0);
  --secondary-foreground: oklch(0.205 0 0);
  --muted: oklch(0.97 0 0);
  --muted-foreground: oklch(0.556 0 0);
  --accent: oklch(0.97 0 0);
  --accent-foreground: oklch(0.205 0 0);
  --destructive: oklch(0.577 0.245 27.325);
  --destructive-foreground: oklch(0.985 0 0);
  --border: oklch(0.922 0 0);
  --input: oklch(0.922 0 0);
  --ring: oklch(0.708 0 0);
  --chart-1: oklch(0.646 0.222 41.116);
  --chart-2: oklch(0.6 0.118 184.704);
  --chart-3: oklch(0.398 0.07 227.392);
  --chart-4: oklch(0.828 0.189 84.429);
  --chart-5: oklch(0.769 0.188 70.08);
  --sidebar: oklch(0.985 0 0);
  --sidebar-foreground: oklch(0.145 0 0);
  --sidebar-primary: oklch(0.38 0.09 220);
  --sidebar-primary-foreground: oklch(0.985 0 0);
  --sidebar-accent: oklch(0.97 0 0);
  --sidebar-accent-foreground: oklch(0.205 0 0);
  --sidebar-border: oklch(0.922 0 0);
  --sidebar-ring: oklch(0.708 0 0);
}

.dark {
  --background: oklch(0.145 0 0);
  --foreground: oklch(0.985 0 0);
  --card: oklch(0.205 0 0);
  --card-foreground: oklch(0.985 0 0);
  --popover: oklch(0.205 0 0);
  --popover-foreground: oklch(0.985 0 0);
  --primary: oklch(0.6 0.13 220); /* Lighter teal for dark mode */
  --primary-foreground: oklch(0.205 0 0);
  --secondary: oklch(0.269 0 0);
  --secondary-foreground: oklch(0.985 0 0);
  --muted: oklch(0.269 0 0);
  --muted-foreground: oklch(0.708 0 0);
  --accent: oklch(0.269 0 0);
  --accent-foreground: oklch(0.985 0 0);
  --destructive: oklch(0.704 0.191 22.216);
  --destructive-foreground: oklch(0.985 0 0);
  --border: oklch(1 0 0 / 10%);
  --input: oklch(1 0 0 / 15%);
  --ring: oklch(0.556 0 0);
  --chart-1: oklch(0.488 0.243 264.376);
  --chart-2: oklch(0.696 0.17 162.48);
  --chart-3: oklch(0.769 0.188 70.08);
  --chart-4: oklch(0.627 0.265 303.9);
  --chart-5: oklch(0.645 0.246 16.439);
  --sidebar: oklch(0.205 0 0);
  --sidebar-foreground: oklch(0.985 0 0);
  --sidebar-primary: oklch(0.6 0.13 220);
  --sidebar-primary-foreground: oklch(0.985 0 0);
  --sidebar-accent: oklch(0.269 0 0);
  --sidebar-accent-foreground: oklch(0.985 0 0);
  --sidebar-border: oklch(1 0 0 / 10%);
  --sidebar-ring: oklch(0.556 0 0);
}

@theme inline {
  --color-background: var(--background);
  --color-foreground: var(--foreground);
  --color-card: var(--card);
  --color-card-foreground: var(--card-foreground);
  --color-popover: var(--popover);
  --color-popover-foreground: var(--popover-foreground);
  --color-primary: var(--primary);
  --color-primary-foreground: var(--primary-foreground);
  --color-secondary: var(--secondary);
  --color-secondary-foreground: var(--secondary-foreground);
  --color-muted: var(--muted);
  --color-muted-foreground: var(--muted-foreground);
  --color-accent: var(--accent);
  --color-accent-foreground: var(--accent-foreground);
  --color-destructive: var(--destructive);
  --color-destructive-foreground: var(--destructive-foreground);
  --color-border: var(--border);
  --color-input: var(--input);
  --color-ring: var(--ring);
  --color-chart-1: var(--chart-1);
  --color-chart-2: var(--chart-2);
  --color-chart-3: var(--chart-3);
  --color-chart-4: var(--chart-4);
  --color-chart-5: var(--chart-5);
  /* Rhea radius scale: multiplicative (matches the platform), extends to 4xl. */
  --radius-sm: calc(var(--radius) * 0.6);
  --radius-md: calc(var(--radius) * 0.8);
  --radius-lg: var(--radius);
  --radius-xl: calc(var(--radius) * 1.4);
  --radius-2xl: calc(var(--radius) * 1.8);
  --radius-3xl: calc(var(--radius) * 2.2);
  --radius-4xl: calc(var(--radius) * 2.6);
  --color-sidebar: var(--sidebar);
  --color-sidebar-foreground: var(--sidebar-foreground);
  --color-sidebar-primary: var(--sidebar-primary);
  --color-sidebar-primary-foreground: var(--sidebar-primary-foreground);
  --color-sidebar-accent: var(--sidebar-accent);
  --color-sidebar-accent-foreground: var(--sidebar-accent-foreground);
  --color-sidebar-border: var(--sidebar-border);
  --color-sidebar-ring: var(--sidebar-ring);
}

@layer base {
  * { @apply border-border outline-ring/50; }
  body { @apply bg-background text-foreground; }
}
"""
    # shadcn CLI config so `npx shadcn add <component>` drops real, current
    # component source into src/components/ui with the right aliases.
    # Mirror the PLATFORM's shadcn config so migrated apps look native: the
    # `radix-rhea` style (more rounded than new-york) + neutral base + lucide.
    components_json = json.dumps({
        "$schema": "https://ui.shadcn.com/schema.json",
        "style": "radix-rhea",
        "iconLibrary": "lucide",
        "menuColor": "default",
        "menuAccent": "subtle",
        "rsc": False,
        "tsx": True,
        "tailwind": {
            "config": "",
            "css": "src/index.css",
            "baseColor": "neutral",
            "cssVariables": True,
            "prefix": "",
        },
        "aliases": {
            "components": "@/components",
            "utils": "@/lib/utils",
            "ui": "@/components/ui",
            "lib": "@/lib",
            "hooks": "@/hooks",
        },
    }, indent=2) + "\n"
    utils_ts = """\
import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

// shadcn's cn(): merge conditional + conflicting Tailwind classes.
export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}
"""
    tsconfig = json.dumps({
        "compilerOptions": {
            "target": "ES2020",
            "useDefineForClassFields": True,
            "lib": ["ES2020", "DOM", "DOM.Iterable"],
            "module": "ESNext",
            "skipLibCheck": True,
            "moduleResolution": "bundler",
            "allowImportingTsExtensions": True,
            "resolveJsonModule": True,
            "isolatedModules": True,
            "noEmit": True,
            "jsx": "react-jsx",
            "strict": True,
            "baseUrl": ".",
            "paths": {"@/*": ["./src/*"]},
        },
        "include": ["src"],
    }, indent=2) + "\n"
    return {
        "package.json": json.dumps(pkg, indent=2) + "\n",
        "vite.config.ts": vite_config,
        "tsconfig.json": tsconfig,
        "components.json": components_json,
        "index.html": index_html,
        "src/main.tsx": main_tsx,
        "src/App.tsx": app_tsx,
        "src/index.css": index_css,
        "src/lib/utils.ts": utils_ts,
        ".env.example": env_example,
        "README.md": readme,
    }


# Dirs whose .py is never solution workflow source: generated/dep/manifest output
# (mirrors the local function host's skip set) — kept layout-agnostic so a
# developer can organize freely (functions/, lib/, …), matching how
# `solution start` discovers and how the platform resolves path::fn (root-relative,
# folder-indifferent). App source dirs are excluded separately (apps are bundled
# by _collect_apps; their .py must not double-collect as workflow source).
_PY_SKIP_DIRS = {"node_modules", "dist", ".venv", "venv", "__pycache__", ".git", ".bifrost"}


def _bifrost_manifest(workspace: pathlib.Path, name: str) -> pathlib.Path | None:
    """Resolve ``.bifrost/<name>`` confined to ``workspace``, or None on escape.

    The workspace root is request/argv-derived and reused as the read root by
    every collector below, so each confines its own read here. Uses
    os.path.realpath + a startswith prefix check — the path-traversal barrier
    static analysis recognizes — with a trailing os.sep to block sibling-prefix
    bypass. Inlined per collector (not a returning helper) because the barrier
    must sit in the same function as the file read to be effective.
    """
    root = os.path.realpath(workspace)
    target = os.path.realpath(os.path.join(root, ".bifrost", name))
    if not target.startswith(root + os.sep):
        return None
    return pathlib.Path(target)


def _app_source_dirs(workspace: pathlib.Path, *, definition=None) -> set[str]:
    """Relative (POSIX) app source dirs from .bifrost/apps.yaml, to exclude from
    the Python-source sweep (apps are bundled by _collect_apps)."""
    from bifrost.solution_definition import read_solution_definition

    return {
        str(body["path"]).strip("/")
        for body in (definition or read_solution_definition(workspace)).entries("apps")
        if body.get("path")
    }


def _validate_solution_python_files(python_files: Mapping[str, str]) -> None:
    """Validate decorator settings in source that will enter a Solution bundle."""
    from bifrost.decorator_validation import validate_python_decorators

    for path, source in sorted(python_files.items()):
        validate_python_decorators(source, path=path)


def _collect_python_files(workspace: pathlib.Path, *, definition=None) -> dict[str, str]:
    """Collect and validate publishable Python source."""
    files = _read_python_files(workspace, definition=definition)
    _validate_solution_python_files(files)
    return files


def _read_python_files(workspace: pathlib.Path, *, definition=None) -> dict[str, str]:
    """Collect installable Python source (relative path → text), layout-agnostic.

    Scans the whole solution root for ``.py``, excluding generated/dep/manifest
    dirs and the separately-bundled app source dirs. A workflow under ANY folder
    (``functions/``, ``lib/``, …) is collected — the deploy roots must agree with
    where the scaffold writes / where ``solution start`` resolves, else a workflow
    deploys with a row but no code (shakeout HIGH).
    """
    app_dirs = _app_source_dirs(workspace, definition=definition)
    files: dict[str, str] = {}
    ws_root = os.path.realpath(workspace)
    for dirpath, _dirnames, filenames in os.walk(ws_root):
        for fname in filenames:
            if not fname.endswith(".py"):
                continue
            # Confine each swept file to the workspace (realpath + startswith —
            # the recognized traversal barrier) so a symlink pointing out of the
            # tree can't make the bundle read an arbitrary file.
            py_real = os.path.realpath(os.path.join(dirpath, fname))
            if not py_real.startswith(ws_root + os.sep):
                continue
            rel = os.path.relpath(py_real, ws_root)
            rel_parts = rel.split(os.sep)
            if any(part in _PY_SKIP_DIRS for part in rel_parts):
                continue
            rel_posix = pathlib.PurePath(rel).as_posix()
            if any(rel_posix == d or rel_posix.startswith(d + "/") for d in app_dirs):
                continue
            files[rel_posix] = pathlib.Path(py_real).read_text(encoding="utf-8")
    return files


def _collect_workflows(
    workspace: pathlib.Path, *, definition=None, include_source: bool = True
) -> list[dict]:
    """Read workflow entries from .bifrost/workflows.yaml (the descriptor indexes it)."""
    from bifrost.solution_definition import read_solution_definition

    raw = (definition or read_solution_definition(workspace)).entries("workflows")
    entries: list[dict] = []
    ws_root = os.path.realpath(workspace)
    # workflows.yaml is keyed by workflow UUID; the display name is body["name"].
    # Pass the FULL body through (not a narrowed subset): the deployer's
    # _upsert_workflows consumes endpoint_enabled/public_endpoint/timeout_seconds/
    # category/tags as a full-replace, so dropping them here would silently reset
    # an exported workflow's endpoint + timeout on a disconnected redeploy (P2-e).
    # function_name/path are required by the deployer, so fail loudly if missing.
    for body in raw:
        key = body["id"]
        # Carry the workflow's source text so the server's deploy preflight can
        # compare the manifest name against the decorated @workflow(name=...) —
        # the value the execution engine actually matches on. Missing/unreadable
        # source simply omits the field; preflight skips entries without source.
        source: str | None = None
        wf_path = body.get("path")
        if wf_path:
            # ``body["path"]`` is manifest-controlled; confine it to the
            # workspace (realpath + startswith — the recognized traversal
            # barrier) so a crafted path can't read outside the bundle.
            _src_file = os.path.realpath(os.path.join(ws_root, str(wf_path)))
            if not _src_file.startswith(ws_root + os.sep):
                raise click.ClickException(
                    f"workflow '{key}': path {wf_path!r} escapes the workspace"
                )
            src_file = pathlib.Path(_src_file)
            if include_source and src_file.is_file():
                source = src_file.read_text(encoding="utf-8")
        entry = {
            **body,
            "id": body.get("id", key),
            "name": body.get("name") or key,
            "function_name": body["function_name"],
            "path": body["path"],
        }
        if source is not None:
            entry["source"] = source
        entries.append(entry)
    return entries


_WORKFLOW_DECORATOR_RE = re.compile(r"^\s*@workflow\b", re.MULTILINE)


def _unregistered_workflow_files(
    python_files: dict[str, str], workflows: list[dict]
) -> list[str]:
    """Bundled .py files whose @workflow function count exceeds their
    .bifrost/workflows.yaml entry count — the surplus functions deploy as
    source with no Workflow row, so their refs 404 on the install while
    working fine under `solution start`. Count-based (not name-parsed): a
    decorator hit in source is cheap to detect; extracting decorated function
    names from source is not worth the false positives for a warning.
    """
    entries_per_path: dict[str, int] = {}
    for w in workflows:
        path = str(w.get("path"))
        entries_per_path[path] = entries_per_path.get(path, 0) + 1
    return sorted(
        rel
        for rel, src in python_files.items()
        if len(_WORKFLOW_DECORATOR_RE.findall(src)) > entries_per_path.get(rel, 0)
    )


def _collect_tables(workspace: pathlib.Path, *, definition=None) -> list[dict]:
    """Read table SCHEMA/POLICIES from .bifrost/tables.yaml (keyed by UUID).

    Only structure is deployed — row data is runtime state and never carried in
    a bundle (criterion 11).
    """
    from bifrost.solution_definition import read_solution_definition

    return (definition or read_solution_definition(workspace)).install_entries("tables")


def _collect_config_schemas(workspace: pathlib.Path, *, definition=None) -> list[dict]:
    """Read config DECLARATIONS from .bifrost/configs.yaml (keyed by key/UUID).

    Declarations ONLY — there is no ``value`` field by design. Config values are
    instance-owned and supplied at install time; local dev reads them from .env.
    """
    from bifrost.solution_definition import read_solution_definition

    return (definition or read_solution_definition(workspace)).config_entries()


def _collect_file_locations(workspace: pathlib.Path, *, definition=None) -> list[str]:
    """Read solution runtime file-location declarations from .bifrost/files.yaml."""
    from bifrost.solution_definition import read_solution_definition

    return (definition or read_solution_definition(workspace)).manifest.files.locations


def _collect_file_policies(workspace: pathlib.Path, *, definition=None) -> list[dict]:
    """Read solution-tier file policies from .bifrost/file-policies.yaml (keyed by UUID).

    Each entry is a portable ``{id, location, path, policies}`` dict written by
    export's INSTALL view (org/solution ids scrubbed). The server's deploy
    re-stamps ``solution_id`` to the target install and upserts by natural key
    ``(solution_id, location, path)``.
    """
    from bifrost.solution_definition import read_solution_definition

    return (definition or read_solution_definition(workspace)).install_entries("file_policies")


def _collect_connection_schemas(workspace: pathlib.Path, *, definition=None) -> list[dict]:
    """Read connection DECLARATIONS from .bifrost/connections.yaml (keyed by name).

    Each entry is a secret-scrubbed {integration_name, template, position} dict
    declaring an ``integrations.get("X")`` reference. Written by export; the
    server's deploy pre-creates an empty integration shell and persists a
    SolutionConnectionSchema row from each, so Setup surfaces the connection.
    """
    from bifrost.solution_definition import read_solution_definition

    return (definition or read_solution_definition(workspace)).connection_entries()


def _collect_readme(workspace: pathlib.Path) -> str | None:
    """Read the repo-root ``README.md`` as UTF-8 markdown, or None if absent."""
    path = workspace / "README.md"
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def _collect_claims(workspace: pathlib.Path, *, definition=None) -> list[dict]:
    """Read Custom Claim definitions from .bifrost/claims.yaml (keyed by UUID)."""
    from bifrost.solution_definition import read_solution_definition

    return (definition or read_solution_definition(workspace)).install_entries("claims")


def _collect_forms(workspace: pathlib.Path, *, definition=None) -> list[dict]:
    from bifrost.solution_definition import read_solution_definition

    return (definition or read_solution_definition(workspace)).entries("forms")


def _collect_agents(workspace: pathlib.Path, *, definition=None) -> list[dict]:
    from bifrost.solution_definition import read_solution_definition

    return (definition or read_solution_definition(workspace)).entries("agents")


def _collect_events(workspace: pathlib.Path, *, definition=None) -> list[dict]:
    """Read event/schedule triggers from .bifrost/events.yaml (keyed by EventSource UUID)."""
    from bifrost.solution_definition import read_solution_definition

    return (definition or read_solution_definition(workspace)).entries("events")


# Text source files sent inline as UTF-8 in ``src_files``. Everything else in
# the app dir (PNG/JPG/fonts, files under public/, etc.) is a real build input
# too — a Vite app commonly `import logo from './logo.png'` — so it's carried as
# base64 in ``bin_files`` rather than silently dropped (Codex P2-j/R4).
_APP_TEXT_SUFFIXES = (".tsx", ".ts", ".jsx", ".js", ".css", ".html", ".json", ".svg", ".md")
# Editor/OS cruft that must never reach the build.
_APP_SKIP_NAMES = {".DS_Store", "Thumbs.db"}
# Generated / dependency dirs that must NEVER be bundled — after a dev runs
# `npm install` / `npm run dev` the app dir contains node_modules, dist, etc.;
# serializing them would upload a huge/broken bundle (Codex R5). Only real source
# + build inputs ship.
_APP_SKIP_DIRS = {
    "node_modules", "dist", "build", ".vite", ".git", ".next", ".turbo",
    "coverage", ".cache", "out",
}
# Content types for an app `logo:` file (manifest → deploy → Application row).
# Mirrors the server's LOGO_ALLOWED_CONTENT_TYPES; the deployer re-validates.
_LOGO_CONTENT_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".svg": "image/svg+xml",
}


def _collect_apps(workspace: pathlib.Path, *, definition=None) -> list[dict]:
    """Read app entries from .bifrost/apps.yaml (keyed by UUID) + their source.

    Each app's source dir (``path``, e.g. ``apps/dash``) is read into
    ``src_files`` (text) + ``bin_files`` (base64 of non-text assets) so a v2 app
    that imports PNG/fonts or ships ``public/`` builds correctly server-side. The
    optional client-side prebuild fast-path is handled by the deploy command.
    """
    import base64

    from bifrost.solution_definition import read_solution_definition

    raw = (definition or read_solution_definition(workspace)).entries("apps")
    entries: list[dict] = []
    ws_root = os.path.realpath(workspace)
    for body in raw:
        key = body["id"]
        # ``body["path"]`` is manifest-controlled; confine the app dir to the
        # workspace (realpath + startswith — the recognized traversal barrier)
        # so a crafted ``path: ../../etc`` can't read outside the bundle.
        _app_dir = os.path.realpath(os.path.join(ws_root, str(body["path"])))
        if not _app_dir.startswith(ws_root + os.sep):
            raise click.ClickException(
                f"app '{key}': path {body['path']!r} escapes the workspace"
            )
        app_dir = pathlib.Path(_app_dir)
        src_files: dict[str, str] = {}
        bin_files: dict[str, str] = {}
        if app_dir.is_dir():
            for f in app_dir.rglob("*"):
                if not f.is_file() or f.name in _APP_SKIP_NAMES:
                    continue
                # Never bundle local env files. A developer's `.env` /
                # `.env.local` holds BIFROST_ACCESS_TOKEN (the documented local
                # dev override) — shipping it lets the server-side Vite build
                # bake the token into the public JS, leaking it to every app
                # user (Codex R6-P1-c). The host passes the token through the
                # per-mount bootstrap at runtime, never through the bundle.
                if f.name == ".env" or f.name.startswith(".env."):
                    continue
                rel_parts = f.relative_to(app_dir).parts
                # Skip anything inside a generated/dependency dir (node_modules,
                # dist, …) — never bundle build output or deps.
                if any(p in _APP_SKIP_DIRS for p in rel_parts[:-1]):
                    continue
                f_real = os.path.realpath(f)
                if not f_real.startswith(_app_dir + os.sep):
                    continue
                rel = f.relative_to(app_dir).as_posix()
                if f.suffix in _APP_TEXT_SUFFIXES:
                    src_files[rel] = pathlib.Path(f_real).read_text(encoding="utf-8")
                else:
                    bin_files[rel] = base64.b64encode(
                        pathlib.Path(f_real).read_bytes()
                    ).decode("ascii")

        # App LOGO: the manifest may point `logo:` at an image file relative to
        # the app dir (e.g. "public/logo.svg"). Read + carry it base64 so the
        # deploy can stamp it on the Application row — the only way a Solution
        # app can ship a logo (the upload endpoint is blocked for solution-
        # managed apps). The deployer sanitizes/limits; we just read.
        logo_b64: str | None = None
        logo_content_type: str | None = None
        logo_path = body.get("logo")
        if logo_path:
            # ``logo`` is manifest-controlled; confine it to the app dir.
            _logo = os.path.realpath(os.path.join(_app_dir, str(logo_path)))
            if not _logo.startswith(_app_dir + os.sep):
                raise click.ClickException(
                    f"app '{key}': logo path {logo_path!r} escapes the app dir"
                )
            logo_file = pathlib.Path(_logo)
            if logo_file.is_file():
                logo_b64 = base64.b64encode(logo_file.read_bytes()).decode("ascii")
                logo_content_type = _LOGO_CONTENT_TYPES.get(logo_file.suffix.lower())
            else:
                raise click.ClickException(
                    f"app '{key}': logo file not found at {logo_file}"
                )

        entries.append({
            "id": body.get("id", key),
            "slug": body.get("slug") or key,
            "name": body.get("name") or key,
            # The manifest-relative source dir. The workspace projection needs
            # it (ManifestApp.path is required); the deployer keeps its
            # apps/{slug} fallback for entries that predate it.
            "path": body.get("path"),
            # description is deploy-owned: _upsert_apps full-replaces it, so
            # dropping it here would CLEAR the deployed app's description on every
            # deploy (non-round-tripping — Codex #16).
            "description": body.get("description"),
            "app_model": body.get("app_model", "inline_v1"),
            "dependencies": body.get("dependencies") or {},
            "access_level": body.get("access_level"),
            # Role bindings the deployer syncs into AppRole (Codex P1-d). Carry
            # both raw UUIDs and portable names; the deployer prefers names.
            "roles": body.get("roles") or [],
            "role_names": body.get("role_names"),
            "logo_b64": logo_b64,
            "logo_content_type": logo_content_type,
            "src_files": src_files,
            "bin_files": bin_files,
            # Prebuilt-only apps carry their dist in the manifest body (no source
            # dir files). Pass both through so the deployer uses the fast-path and
            # does not attempt a Vite build on an empty workdir. dist_files = UTF-8
            # text (raw); bin_dist_files = non-UTF-8 binary assets (base64) kept in
            # a separate key so the deployer base64-decodes them instead of
            # UTF-8-encoding the base64 text (which would corrupt the asset).
            "dist_files": body.get("dist_files"),
            "bin_dist_files": body.get("bin_dist_files"),
            # Set only on the deployment ZIP overlay after a local build reads
            # the exact SDK package npm installed. It is not portable manifest
            # content and is stripped from later exports.
            "prebuilt_sdk_metadata": body.get("prebuilt_sdk_metadata"),
            "build_recipe": body.get("build_recipe"),
            "reuse_deployment_id": body.get("reuse_deployment_id"),
        })
    return entries


_LOCAL_BUILD_STEP_TIMEOUT_SECONDS = 10 * 60


def _safe_app_build_path(workdir: pathlib.Path, rel: str) -> pathlib.Path:
    rel_path = pathlib.PurePosixPath(rel)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise click.ClickException(f"refusing unsafe app build path: {rel}")
    return workdir.joinpath(*rel_path.parts)


def _materialize_local_app(
    workdir: pathlib.Path,
    app: dict,
    sdk_package: bytes,
) -> None:
    """Write one collected app to an isolated local build directory."""
    import base64

    for rel, content in (app.get("src_files") or {}).items():
        target = _safe_app_build_path(workdir, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    for rel, content in (app.get("bin_files") or {}).items():
        target = _safe_app_build_path(workdir, rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            target.write_bytes(base64.b64decode(content, validate=True))
        except (ValueError, TypeError) as exc:
            raise click.ClickException(
                f"app '{app.get('slug')}': invalid base64 asset {rel}"
            ) from exc

    package_path = workdir / "package.json"
    if package_path.exists():
        try:
            package = json.loads(package_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise click.ClickException(
                f"app '{app.get('slug')}': package.json is invalid: {exc}"
            ) from exc
        if not isinstance(package, dict):
            raise click.ClickException(
                f"app '{app.get('slug')}': package.json must contain an object"
            )
    else:
        package = {"name": app.get("slug") or "bifrost-app", "private": True}

    package_dependencies = package.get("dependencies") or {}
    manifest_dependencies = app.get("dependencies") or {}
    if not isinstance(package_dependencies, dict) or not isinstance(
        manifest_dependencies, dict
    ):
        raise click.ClickException(
            f"app '{app.get('slug')}': dependencies must contain an object"
        )
    (workdir / "bifrost-sdk.tgz").write_bytes(sdk_package)
    package["dependencies"] = {
        **package_dependencies,
        **manifest_dependencies,
        "bifrost": "file:./bifrost-sdk.tgz",
    }
    package_path.write_text(json.dumps(package, indent=2), encoding="utf-8")


def _run_local_vite_build(
    workdir: pathlib.Path,
    *,
    npm: str,
    npx: str,
    base: str,
) -> None:
    """Install dependencies and compile one app with the local Node toolchain."""
    from bifrost.app_lockfile import ReproducibleDependencyBuildError, refresh_sdk_lockfile

    locked = (workdir / "package-lock.json").exists()
    if locked:
        try:
            refresh_sdk_lockfile(workdir, npm=npm, timeout=_LOCAL_BUILD_STEP_TIMEOUT_SECONDS, env=dict(os.environ))
        except ReproducibleDependencyBuildError as exc:
            raise click.ClickException(str(exc)) from exc
    subprocess.run(  # noqa: S603 - executable resolved by shutil.which
        [npm, "ci", "--no-audit", "--no-fund"] if locked else
        [npm, "install", "--no-audit", "--no-fund", "--package-lock=false"],
        cwd=str(workdir),
        check=True,
        capture_output=True,
        text=True,
        timeout=_LOCAL_BUILD_STEP_TIMEOUT_SECONDS,
    )
    vite = workdir / "node_modules" / ".bin" / ("vite.cmd" if os.name == "nt" else "vite")
    if locked and not vite.is_file():
        raise click.ClickException("Locked builds require Vite in package-lock.json; add Vite to the app dependencies and update the lockfile.")
    subprocess.run(  # noqa: S603 - executable resolved by shutil.which
        ([str(vite)] if locked else [npx, "vite"]) + ["build", "--base", base],
        cwd=str(workdir),
        check=True,
        capture_output=True,
        text=True,
        timeout=_LOCAL_BUILD_STEP_TIMEOUT_SECONDS,
    )


def _installed_sdk_build_metadata(app_dir: pathlib.Path) -> dict[str, str | int] | None:
    """Return the complete SDK stamp from the package the local build installed."""
    pkg_file = app_dir / "node_modules" / "bifrost" / "package.json"
    try:
        package = json.loads(pkg_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    stamp = package.get("bifrost")
    package_version = package.get("version")
    fingerprint = stamp.get("fingerprint") if isinstance(stamp, dict) else None
    contract_version = stamp.get("contract") if isinstance(stamp, dict) else None
    binding_api_major = stamp.get("binding_api_major") if isinstance(stamp, dict) else None
    if (
        not isinstance(package_version, str)
        or not package_version
        or not isinstance(fingerprint, str)
        or not fingerprint
        or not isinstance(contract_version, int)
        or isinstance(contract_version, bool)
        or (binding_api_major is not None and (type(binding_api_major) is not int or binding_api_major < 1))
    ):
        return None
    return {
        "package_version": package_version,
        "fingerprint": fingerprint,
        "contract_version": contract_version,
        **({"binding_api_major": binding_api_major} if binding_api_major is not None else {}),
    }


def _app_build_files(app: dict) -> dict[str, bytes]:
    import base64

    files = {path: value.encode("utf-8") for path, value in (app.get("src_files") or {}).items()}
    files.update({path: base64.b64decode(value, validate=True) for path, value in (app.get("bin_files") or {}).items()})
    return files


async def _lookup_local_builds(client, apps: list[dict], install_id: str) -> tuple[bytes, dict, dict]:
    from bifrost.app_build_identity import build_identity, build_recipe

    response = await client.get("/api/sdk/download")
    response.raise_for_status()
    sdk = response.content
    recipe = await asyncio.to_thread(build_recipe, sdk, variant="cli-install-v2", environment=dict(os.environ))
    candidates = [{
        "app_id": str(app["id"]),
        "fingerprint": build_identity(
            uuid5(UUID(str(install_id)), str(UUID(str(app["id"])))), _app_build_files(app),
            app.get("dependencies") or {}, recipe, package_name=app.get("slug") or "bifrost-app",
        ),
    } for app in apps]
    response = await client.post(f"/api/solutions/{install_id}/app-builds/lookup", json={"apps": candidates})
    response.raise_for_status()
    return sdk, recipe, response.json()["matches"]


def _prebuild_apps(
    workspace: pathlib.Path,
    apps: list[dict],
    *,
    install_id: str | UUID,
    sdk_package: bytes,
    recipe: dict,
    reuse: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Compile source-backed apps locally and return manifest dist overlays.

    Source remains in the uploaded workspace. Only the generated ``dist`` is
    added to the manifest carried by that upload, allowing the API to take its
    existing prebuilt fast-path without running npm/Vite in the API pod.
    """
    import base64

    del workspace  # collection already confined and materialized the workspace
    source_apps = [
        app
        for app in apps
        if (app.get("src_files") or app.get("bin_files"))
    ]
    if not source_apps:
        return {}

    try:
        install_uuid = UUID(str(install_id))
    except ValueError as exc:
        raise click.ClickException(
            f"Solution install id must be a UUID, got {install_id!r}"
        ) from exc

    npm = shutil.which("npm")
    npx = shutil.which("npx")
    if npm is None or npx is None:
        raise click.ClickException(
            "Solution app builds require npm and npx on this machine. Install "
            "Node.js, then re-run `bifrost solution deploy`."
        )

    built: dict[str, dict[str, Any]] = {}
    for app in source_apps:
        app_id_text = str(app.get("id") or "")
        try:
            manifest_id = UUID(app_id_text)
        except ValueError as exc:
            raise click.ClickException(
                f"app '{app.get('slug')}': id must be a UUID, got {app_id_text!r}"
            ) from exc
        deployed_id = uuid5(install_uuid, str(manifest_id))
        if reuse and app_id_text in reuse:
            built[app_id_text] = {
                "dist_files": {}, "bin_dist_files": {}, "build_recipe": recipe,
                "reuse_deployment_id": reuse[app_id_text],
            }
            click.echo(f"Reusing app {app.get('slug') or app_id_text}...")
            continue
        click.echo(f"Building app {app.get('slug') or app_id_text} locally...")
        try:
            with tempfile.TemporaryDirectory(prefix="bifrost-app-build-") as tmp:
                workdir = pathlib.Path(tmp)
                _materialize_local_app(workdir, app, sdk_package)
                _run_local_vite_build(
                    workdir,
                    npm=npm,
                    npx=npx,
                    base=f"/api/applications/{deployed_id}/dist/",
                )
                sdk_metadata = _installed_sdk_build_metadata(workdir)
                dist_dir = workdir / "dist"
                dist_paths = [p for p in dist_dir.rglob("*") if p.is_file()]
                if not dist_paths:
                    raise click.ClickException(
                        f"app '{app.get('slug')}': local build produced no dist files"
                    )
                dist_files: dict[str, str] = {}
                bin_dist_files: dict[str, str] = {}
                for path in dist_paths:
                    rel = path.relative_to(dist_dir).as_posix()
                    data = path.read_bytes()
                    try:
                        dist_files[rel] = data.decode("utf-8")
                    except UnicodeDecodeError:
                        bin_dist_files[rel] = base64.b64encode(data).decode("ascii")
        except subprocess.TimeoutExpired as exc:
            raise click.ClickException(
                f"app '{app.get('slug')}': local build step timed out after "
                f"{_LOCAL_BUILD_STEP_TIMEOUT_SECONDS // 60} minutes"
            ) from exc
        except subprocess.CalledProcessError as exc:
            output = (exc.stderr or exc.stdout or "").strip()
            detail = output[-2000:] if output else f"command exited {exc.returncode}"
            raise click.ClickException(
                f"app '{app.get('slug')}': local build failed:\n{detail}"
            ) from exc

        built[app_id_text] = {
            "dist_files": dist_files,
            "bin_dist_files": bin_dist_files,
        }
        if sdk_metadata is not None:
            built[app_id_text]["prebuilt_sdk_metadata"] = sdk_metadata
        built[app_id_text]["build_recipe"] = recipe
    return built


def _apps_manifest_with_prebuilt_dist(
    workspace: pathlib.Path,
    prebuilt: dict[str, dict[str, Any]],
) -> str:
    """Overlay local build output into the uploaded apps manifest only."""
    apps_file = _bifrost_manifest(workspace, "apps.yaml")
    if apps_file is None or not apps_file.is_file():
        raise click.ClickException("cannot add local builds: .bifrost/apps.yaml is missing")
    data = yaml.safe_load(apps_file.read_text(encoding="utf-8")) or {}
    entries = data.get("apps") or {}
    if not isinstance(entries, dict):
        raise click.ClickException(".bifrost/apps.yaml: apps must contain an object")

    remaining = set(prebuilt)
    for key, body in entries.items():
        if not isinstance(body, dict):
            continue
        app_id = str(body.get("id", key))
        dist = prebuilt.get(app_id)
        if dist is None:
            continue
        body["dist_files"] = dist["dist_files"]
        body["bin_dist_files"] = dist["bin_dist_files"]
        if "prebuilt_sdk_metadata" in dist:
            body["prebuilt_sdk_metadata"] = dist["prebuilt_sdk_metadata"]
        if "build_recipe" in dist:
            body["build_recipe"] = dist["build_recipe"]
        if "reuse_deployment_id" in dist:
            body["reuse_deployment_id"] = dist["reuse_deployment_id"]
        else:
            body.pop("reuse_deployment_id", None)
        remaining.discard(app_id)
    if remaining:
        raise click.ClickException(
            "local build output has no apps.yaml entry for: "
            + ", ".join(sorted(remaining))
        )
    return yaml.safe_dump(data, sort_keys=False)


class _AmbiguousInstall(Exception):
    """More than one existing install matches (slug, scope); deploy can't pick."""


async def _resolve_install_org(client, org_ref: str | None, is_global: bool) -> str | None:
    """Resolve the unified ``--org`` standard to a concrete install org id.

    Maps the three states to the install kind chosen at deploy time:

    - HOME (omit both)        -> the caller's own org id (``client.organization``).
    - GLOBAL (--global/none)  -> ``None`` (the org-NULL / global install).
    - ORG (--org <id|name>)   -> that org's resolved UUID.

    Unlike the entity commands (where HOME means "send nothing, server fills the
    caller's org"), an install needs a CONCRETE org to match/create against, so
    HOME is resolved to the caller's own org id here.
    """
    from bifrost.refs import RefResolver

    target = await resolve_org_target(org_ref, is_global, RefResolver(client))
    if not target.is_set:  # HOME
        org = client.organization or {}
        return org.get("id")
    return target.organization_id  # GLOBAL (None) or ORG (uuid)


def _resolve_target_install(
    installs: list[dict], slug: str, target_org_id: str | None
) -> str | None:
    """Resolve which existing install a disconnected deploy targets.

    Matches by ``(slug, organization_id)`` against the resolved target org.
    ``target_org_id is None`` means the GLOBAL install (``organization_id is
    None``); a concrete UUID means the install in that org — NOT merely "any
    org-scoped install with this slug". Without that filter a developer in org-B
    running ``bifrost deploy`` of a slug that org-A already installed would
    full-replace org-A's install (Codex R6-P1-b). Each org's install of a slug
    is independent (success-criteria §3.4 / criterion 9), so the caller only ever
    resolves to (or creates) an install in the resolved target org.

    ``target_org_id`` is the install kind chosen at deploy time via the unified
    ``--org`` standard: HOME → the caller's own org id, GLOBAL → ``None``, ORG →
    that org's id. The kind is no longer read from the descriptor.

    Returns the install id if exactly one matches, ``None`` if none match (the
    caller may handle as missing). Raises :class:`_AmbiguousInstall` if MORE
    THAN ONE install matches within the resolved scope — silently full-replacing
    the first would clobber the wrong install. The user must disambiguate with
    ``--solution <id>``.
    """
    matches = [
        s for s in installs
        if s.get("slug") == slug and s.get("organization_id") == target_org_id
    ]
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]["id"]
    scope_label = "global" if target_org_id is None else f"org {target_org_id}"
    listing = "\n".join(
        f"  --solution {m['id']}  (org={m.get('organization_id')})" for m in matches
    )
    raise _AmbiguousInstall(
        f"{len(matches)} installs of '{slug}' exist for {scope_label}. "
        f"Deploy would full-replace one of them — refusing to guess.\n"
        f"Re-run with an explicit target:\n{listing}"
    )


def resolve_install_id_for_workspace(client, solution_root) -> str | None:
    """Best-effort resolve the install id for a checked-out Solution workspace.

    Used by the LOCAL execution paths (``bifrost run``, ``bifrost solution
    start``) so a solution workflow run offline resolves its OWN install-scoped
    data plane (tables/configs) instead of the ``_repo/`` cascade. The server
    engine gets ``solution_id`` from the workflow's DB row; locally there is no
    DB row, so we read the descriptor's (slug, scope) and look up the matching
    install via ``/api/solutions``.

    Fully defensive — returns ``None`` (callers then behave exactly as before)
    when: not a solution workspace, no auth, the list endpoint is forbidden
    (non-admin) or unreachable, no install exists yet, or the match is ambiguous.
    Never raises; the offline loop must keep working even with no resolvable
    install. (Platform-impact audit F1/F2.)
    """
    try:
        from bifrost.solution_descriptor import is_solution_workspace, load_descriptor

        if solution_root is None or not is_solution_workspace(solution_root):
            return None
        descriptor = load_descriptor(solution_root)
        resp = client._sync_http.get("/api/solutions")
        if resp.status_code != 200:
            return None
        installs = resp.json().get("solutions", [])
        org = client.organization or {}
        deployer_org_id = org.get("id")
        try:
            # Offline best-effort: resolve the caller's OWN install (own-first),
            # falling back to a global install of the same slug. There are no
            # --org flags here — this is "my install of this solution".
            own = (
                _resolve_target_install(installs, descriptor.slug, deployer_org_id)
                if deployer_org_id is not None
                else None
            )
            if own is not None:
                return own
            return _resolve_target_install(installs, descriptor.slug, None)
        except _AmbiguousInstall:
            return None
    except Exception:  # noqa: BLE001 — best-effort; never break the local run loop over install resolution
        return None


async def _resolve_solution_install(
    client,
    workspace: pathlib.Path,
    descriptor: SolutionDescriptor,
    solution_ref: str | None,
    *,
    org_ref: str | None = None,
    is_global: bool = False,
    create_scoped_missing: bool = False,
    require_scope_for_missing: bool = False,
):
    binding = read_solution_binding(workspace)
    scope_selected = org_ref is not None or is_global
    if scope_selected and solution_ref is not None:
        raise click.UsageError(
            "--solution cannot be combined with --org or --global"
        )
    if not scope_selected and binding is not None and binding.slug != descriptor.slug:
        raise click.ClickException(
            f"Workspace is bound to Solution slug {binding.slug!r}, but "
            f"{DESCRIPTOR_FILENAME} declares {descriptor.slug!r}. "
            "Re-run `bifrost solution bind --solution <id-or-slug>`."
        )

    resp = await client.get("/api/solutions")
    if resp.status_code != 200:
        raise click.ClickException(
            f"Failed to list installs ({resp.status_code}): {resp.text[:200]}"
        )
    installs = resp.json().get("solutions", [])

    if scope_selected:
        target_org_id = await _resolve_install_org(client, org_ref, is_global)
        try:
            target_id = _resolve_target_install(
                installs, descriptor.slug, target_org_id
            )
        except _AmbiguousInstall as exc:
            raise click.ClickException(str(exc)) from exc
        if target_id is not None:
            return resolve_install_ref(
                installs,
                target_id,
                descriptor_slug=descriptor.slug,
            )
        if not create_scoped_missing:
            scope_label = (
                "global scope" if target_org_id is None else f"org {target_org_id}"
            )
            raise click.ClickException(
                f"No install found for Solution slug {descriptor.slug!r} in {scope_label}."
            )
        create = await _post_create_install_for_descriptor(
            client, descriptor, target_org_id, allow_sdk_access=True
        )
        try:
            created = binding_from_install(
                create.json(), descriptor_slug=descriptor.slug
            )
        except (ValueError, SolutionBindingError) as exc:
            raise click.ClickException(
                "Created Solution install, but failed to read its identity from the "
                f"response: {exc}."
            ) from exc
        click.echo(f"Created Solution install {created.solution_id}.")
        return created

    if (
        require_scope_for_missing
        and solution_ref is None
        and binding is None
        and not any(item.get("slug") == descriptor.slug for item in installs)
    ):
        raise click.ClickException(
            f"No install found for Solution slug {descriptor.slug!r} on the selected "
            "instance. Re-run with --org <id-or-name> or --global to choose where "
            "the new install should be created."
        )

    target_ref = solution_ref or (
        binding.solution_id if binding is not None else descriptor.slug
    )
    try:
        return resolve_install_ref(
            installs,
            target_ref,
            descriptor_slug=descriptor.slug,
        )
    except SolutionBindingError as exc:
        raise click.ClickException(str(exc)) from exc


# Map a pending-capture entity_type to its `.bifrost/*.yaml` manifest file and the
# file's top-level key. The dict under that key is keyed by the entity id (for
# config, the config key) — matching what capture enqueued and the deploy guard
# checks. Keep these strings byte-identical across enqueue/guard/ack/parse.
_PULL_MANIFEST_FILES: dict[str, tuple[str, str]] = {
    "table": (".bifrost/tables.yaml", "tables"),
    "form": (".bifrost/forms.yaml", "forms"),
    "agent": (".bifrost/agents.yaml", "agents"),
    "config": (".bifrost/configs.yaml", "configs"),
    "event": (".bifrost/events.yaml", "events"),
    "claim": (".bifrost/claims.yaml", "claims"),
}


def _entities_in_manifest(workspace: pathlib.Path) -> list[dict[str, str]]:
    """Read the just-written ``.bifrost/*.yaml`` files and return every entity
    present as ``{entity_type, entity_id}`` — the set the server should clear
    from ``pending_captures``. Each manifest file is a top-level key mapping to a
    dict keyed by entity id (config by key)."""
    out: list[dict[str, str]] = []
    for entity_type, (rel, top_key) in _PULL_MANIFEST_FILES.items():
        path = workspace / rel
        if not path.is_file():
            continue
        loaded = yaml.safe_load(path.read_text()) or {}
        entries = loaded.get(top_key) or {}
        for entity_id in entries:
            out.append({"entity_type": entity_type, "entity_id": str(entity_id)})
    return out


@solution_group.command(
    name="pull-manifests",
    help="Pull captured entities into the local .bifrost/ manifest (does not touch source code).",
)
@click.argument("path", type=click.Path(exists=True, file_okay=False), default=".")
@click.option("--solution", "solution_id", default=None, help="Target install id (override when ambiguous).")
@org_option
def pull_cmd(path: str, solution_id: str | None, org: str | None, is_global: bool) -> None:
    """Materialize captured-but-unpulled entities into source ``.bifrost/``.

    Deploy 409-blocks when an entity was captured (UI/CLI) but is absent from the
    source manifest. ``pull`` fetches the install's live-rebuilt bundle from the
    server (``POST /export?mode=shareable`` — no secret values) and unzips ONLY
    its ``.bifrost/*.yaml`` manifest into the workspace, never touching ``apps/``,
    ``functions/``, or any hand-authored source. It then tells the server which
    entities it materialized so the matching ``pending_captures`` rows clear.
    Safe for an agent to run (it only rewrites the generated manifest).
    """
    if click.get_current_context().info_name == "pull":
        click.echo(
            "Warning: `bifrost solution pull` is deprecated; use "
            "`bifrost solution pull-manifests`.",
            err=True,
        )
    workspace = _workspace_from_path_arg(path)
    if not is_solution_workspace(workspace):
        raise click.ClickException(
            f"No {DESCRIPTOR_FILENAME} in {workspace} — not a Solution workspace. "
            f"Run `bifrost solution init` first."
        )
    descriptor = load_descriptor(workspace)

    async def _run() -> int:
        client = BifrostClient.get_instance(require_auth=True)

        target_id = solution_id
        if target_id is None:
            resp = await client.get("/api/solutions")
            if resp.status_code != 200:
                raise click.ClickException(
                    f"Failed to list installs ({resp.status_code}): {resp.text[:200]}"
                )
            installs = resp.json().get("solutions", [])
            target_org_id = await _resolve_install_org(client, org, is_global)
            try:
                target_id = _resolve_target_install(
                    installs, descriptor.slug, target_org_id
                )
            except _AmbiguousInstall as e:
                click.echo(str(e), err=True)
                return 1
            if target_id is None:
                raise click.ClickException(
                    f"No install found for slug '{descriptor.slug}' in this scope. "
                    f"Deploy it first, or pass --solution."
                )

        # Fetch the live-rebuilt bundle (shareable = no secret values).
        export = await client.post(f"/api/solutions/{target_id}/export?mode=shareable")
        if export.status_code != 200:
            click.echo(f"Pull failed: {export.status_code} {export.text}", err=True)
            return 1

        # Unzip ONLY .bifrost/*.yaml entries — never apps/, functions/, or source.
        written = 0
        with zipfile.ZipFile(io.BytesIO(export.content)) as zf:
            for name in zf.namelist():
                if name.startswith(".bifrost/") and name.endswith((".yaml", ".yml")):
                    target = workspace / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(name))
                    written += 1

        # Tell the server which entities are now in source so it clears their
        # pending_captures rows (server-authoritative).
        materialized = _entities_in_manifest(workspace)
        if materialized:
            ack = await client.post(
                f"/api/solutions/{target_id}/pull/ack",
                json={"entities": materialized},
            )
            if ack.status_code != 200:
                click.echo(
                    f"Pulled manifests but failed to clear the capture queue "
                    f"({ack.status_code}): {ack.text[:200]}",
                    err=True,
                )
                return 1
            cleared = ack.json().get("cleared", 0)
        else:
            cleared = 0

        click.echo(
            f"Pulled {written} manifest file(s) into {workspace}/.bifrost/ "
            f"({len(materialized)} entity(ies), {cleared} capture(s) cleared)."
        )
        return 0

    rc = asyncio.run(_run())
    if rc:
        raise SystemExit(rc)


# Kept for released CLI scripts. Both spellings intentionally execute the same
# command callback so the manifest-only behavior cannot drift.
solution_group.add_command(pull_cmd, "pull")


async def _poll_deploy_job(
    client,
    job_id: str,
    *,
    interval: float = 3.0,
    action: str = "Deploy",
    timeout_seconds: float = DEPLOY_JOB_TIMEOUT_SECONDS,
    interactive: bool | None = None,
) -> int:
    """Poll a deploy/install job until terminal with TTY-aware progress.

    The deploy and install endpoints run the (often >30s) work as a background job
    and return immediately, so the CLI polls for the result instead of holding one
    long HTTP request that times out client-side (Task 7 / Task H1). Returns 0 on
    ``succeeded``, 1 on ``failed`` (printing the server-captured error).

    ``action`` is the verb used in the messages ("Deploy" / "Install"); the
    grammar assumes ``<action>ing`` reads naturally ("Deploying" / "Installing").
    Interactive terminals get an in-place spinner between the three-second HTTP
    polls. Redirected/CI output only receives durable phase and terminal lines.
    """
    gerund = f"{action[:-1]}ing" if action.endswith("e") else f"{action}ing"
    if interactive is None:
        interactive = bool(click.get_text_stream("stdout").isatty())
    start = time.monotonic()
    last_phase: str | None = None

    async def _wait_for_next_poll() -> None:
        if interval <= 0:
            return
        if not interactive:
            await asyncio.sleep(interval)
            return

        frames = "|/-\\"
        loop = asyncio.get_running_loop()
        deadline = loop.time() + interval
        width = 0
        frame_index = 0
        try:
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return
                elapsed = int(time.monotonic() - start)
                message = f"{frames[frame_index % len(frames)]} {gerund}... {elapsed}s"
                width = max(width, len(message))
                click.echo(f"\r{message}", nl=False)
                frame_index += 1
                await asyncio.sleep(min(0.08, remaining))
        finally:
            click.echo(f"\r{' ' * width}\r", nl=False)

    def _job_details_url() -> str:
        return f"{client.api_url.rstrip('/')}/api/platform-jobs/{job_id}"

    while True:
        resp = await client.get(f"/api/solutions/deploy-jobs/{job_id}")
        if resp.status_code != 200:
            click.echo(
                f"Failed to read {action.lower()} status "
                f"({resp.status_code}): {resp.text[:200]}",
                err=True,
            )
            click.echo(f"Job details: {_job_details_url()}", err=True)
            return 1
        body = resp.json()
        status = body.get("status")
        if status == "succeeded":
            result = body.get("result") or {}
            sid = result.get("solution_id")
            if sid:
                slug = result.get("slug")
                slug_note = f" (slug={slug})" if slug else ""
                click.echo(f"{action} complete: solution {sid}{slug_note}.")
            else:
                click.echo(f"{action} complete.")
            return 0
        if status == "failed":
            error = body.get("error") or "unknown error"
            error_code: str | None = None
            try:
                platform_response = await client.get(f"/api/platform-jobs/{job_id}")
                if platform_response.status_code == 200:
                    platform_error = platform_response.json().get("error") or {}
                    if isinstance(platform_error, dict):
                        error = platform_error.get("message") or error
                        error_code = platform_error.get("code")
            except Exception:  # noqa: BLE001 - diagnostics must not mask deploy error
                pass
            # The build gates now surface as a failed job — re-attach the
            # deliberate-override hints so the operator knows how to proceed.
            if "older than installed" in error:
                error = f"{error}\nRe-run with --force to downgrade."
            result = body.get("result") or {}
            if result.get("reason") == "inactive_install_exists":
                error = (
                    f"{error}\nRe-run with --reactivate to reactivate it, "
                    "or delete the existing install first."
                )
            elif "overwrite existing" in error:
                error = (
                    f"{error}\nRe-run with --replace-secrets to overwrite "
                    "conflicting config values, or --replace-data for table data."
                )
            code_note = f" [{error_code}]" if error_code else ""
            click.echo(f"{action} failed{code_note}: {error}", err=True)
            click.echo(f"Job details: {_job_details_url()}", err=True)
            return 1
        phase = (body.get("result") or {}).get("phase")
        if isinstance(phase, str) and phase and phase != last_phase:
            click.echo(f"{action} phase: {phase}")
            last_phase = phase
        elapsed_seconds = time.monotonic() - start
        if elapsed_seconds >= timeout_seconds:
            click.echo(
                f"{action} timed out after {int(timeout_seconds)}s "
                f"(job {job_id}). Check the job status before retrying.",
                err=True,
            )
            click.echo(f"Job details: {_job_details_url()}", err=True)
            return 1
        await _wait_for_next_poll()


# Vendoring modules/ + shared/ into a Solution can balloon the bundle; warn the
# operator loudly so an accidental dependency tree doesn't ship silently.
_VENDORED_WARN_THRESHOLD = 200
_ZIP_EPOCH = (1980, 1, 1, 0, 0, 0)


@dataclasses.dataclass
class BundleSummary:
    file_count: int
    size_mb: float
    warn: bool
    message: str


def summarize_bundle(python_files: dict, apps: list, vendored_count: int) -> BundleSummary:
    """Count files + bytes in the assembled deploy bundle and flag oversized
    vendored trees so the operator sees what they're about to upload."""
    app_files = sum(
        len(a.get("src_files", {})) + len(a.get("bin_files", {})) for a in apps
    )
    count = len(python_files) + app_files
    size = sum(len(v.encode()) for v in python_files.values())
    size += sum(
        len(s.encode()) for a in apps for s in a.get("src_files", {}).values()
    )
    mb = round(size / 1_000_000, 1)
    warn = vendored_count > _VENDORED_WARN_THRESHOLD
    if warn:
        msg = (
            f"This deploy includes {vendored_count} vendored files from modules/ and "
            f"shared/. Bundle size: {mb} MB."
        )
    else:
        msg = f"Bundle: {count} files, {mb} MB."
    return BundleSummary(count, mb, warn, msg)


def _workspace_deploy_entries(
    workspace: pathlib.Path,
    workspace_root: pathlib.Path,
    ignore_spec,
) -> dict[str, bytes]:
    entries: dict[str, bytes] = {}
    for path in workspace.rglob("*"):
        rel = path.relative_to(workspace).as_posix()
        # Check both spellings so ignored directory symlinks (for example an
        # entire node_modules tree) remain ignored without dereferencing them.
        if ignore_spec.match_file(rel) or ignore_spec.match_file(f"{rel}/"):
            continue
        if path.is_symlink():
            raise click.ClickException(
                f"refusing symlink in solution deploy workspace: {rel}"
            )
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise click.ClickException(
                f"solution deploy path is unavailable: {rel}"
            ) from exc
        if not resolved.is_relative_to(workspace_root):
            raise click.ClickException(
                f"refusing path outside solution deploy workspace: {rel}"
            )
        if resolved.is_file():
            entries[rel] = resolved.read_bytes()
    return entries


def _build_deploy_zip(
    workspace: pathlib.Path,
    *,
    extra_text_files: dict[str, str],
) -> bytes:
    """Build the workspace zip sent by ``solution deploy``.

    Deploy zips must carry ``.bifrost/`` manifests, unlike normal file sync,
    but must still skip dependency/build output and local secrets.
    """
    import pathspec

    from bifrost.ignore_patterns import DEFAULT_IGNORE_PATTERNS

    patterns = [p for p in DEFAULT_IGNORE_PATTERNS if p != ".bifrost/"]
    patterns.append(".bifrost/secrets.enc")
    ignore_spec = pathspec.GitIgnoreSpec.from_lines(patterns)
    try:
        workspace_root = workspace.resolve(strict=True)
    except OSError as exc:
        raise click.ClickException("solution workspace is unavailable") from exc
    entries = _workspace_deploy_entries(workspace, workspace_root, ignore_spec)

    for rel, content in extra_text_files.items():
        rel_path = pathlib.PurePosixPath(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise click.ClickException(f"refusing unsafe vendored path: {rel}")
        entries[rel_path.as_posix()] = content.encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, data in sorted(entries.items()):
            info = zipfile.ZipInfo(rel, date_time=_ZIP_EPOCH)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)
    return buf.getvalue()


def _unresolved_vendor_failures(
    failures: dict[str, str], bundled: set[str]
) -> dict[str, str]:
    """Failures that actually left a module out of the bundle.

    ``vendor_shared_deps`` probes each module at several candidate paths
    (``pkg.py`` then ``pkg/__init__.py``); a probe that failed on one candidate
    is irrelevant when the module resolved via its sibling — aborting there
    would block a deploy whose bundle is complete.
    """
    out: dict[str, str] = {}
    for path, err in failures.items():
        if path in bundled:
            continue
        if path.endswith("/__init__.py"):
            sibling = path.removesuffix("/__init__.py") + ".py"
        else:
            sibling = path.removesuffix(".py") + "/__init__.py"
        if sibling in bundled:
            continue
        out[path] = err
    return out


def _vendor_repo_reader(client, failures: dict[str, str]):
    """Reader for ``vendor_shared_deps``: 404 is a legitimate miss (a stdlib/
    third-party import probe), but any OTHER failure must be recorded — treating
    it as absence silently drops a shared module from the bundle and the deploy
    "succeeds" broken (issue #465).
    """

    async def _read(path: str) -> str | None:
        resp = await client.post("/api/files/read", json={
            "path": path, "location": "workspace", "mode": "cloud",
        })
        if resp.status_code == 200:
            return resp.json().get("content")
        if resp.status_code != 404:
            failures[path] = f"HTTP {resp.status_code}"
        return None

    return _read


@solution_group.command(
    name="deploy",
    help=(
        "Non-interactive full-replace deploy of the current Solution workspace. "
        "If no install matches, --org or --global is required before one is created."
    ),
)
@click.argument("path", type=click.Path(exists=True, file_okay=False), default=".")
@click.option("--solution", "solution_ref", default=None, help="Install id or unique slug.")
@click.option("--url", "api_url", default=None, help="Bifrost instance URL (default: current profile).")
@click.option("--force", is_flag=True, default=False,
              help="Apply even if the bundle version is older than the installed version (downgrade).")
@org_option
def deploy_cmd(
    path: str,
    solution_ref: str | None,
    api_url: str | None,
    force: bool,
    org: str | None,
    is_global: bool,
) -> None:
    workspace = _workspace_from_path_arg(path)
    if not is_solution_workspace(workspace):
        raise click.ClickException(
            f"No {DESCRIPTOR_FILENAME} in {workspace} — not a Solution workspace. "
            f"Run `bifrost solution init` first."
        )
    from bifrost.solution_definition import read_solution_definition

    click.echo("Scanning solution files...")
    definition = read_solution_definition(workspace)
    descriptor = definition.descriptor
    if descriptor is None:  # guarded by is_solution_workspace above
        raise click.ClickException(f"No {DESCRIPTOR_FILENAME} in {workspace}")
    python_files = _collect_python_files(workspace, definition=definition)
    workflows = _collect_workflows(workspace, definition=definition)
    apps = _collect_apps(workspace, definition=definition)
    forms = _collect_forms(workspace, definition=definition)
    agents = _collect_agents(workspace, definition=definition)
    click.echo(
        f"  found {len(python_files)} python file(s), {len(workflows)} workflow(s), "
        f"{len(apps)} app(s), {len(forms)} form(s), {len(agents)} agent(s)."
    )

    for rel in _unregistered_workflow_files(python_files, workflows):
        click.echo(
            f"  warning: {rel} defines more @workflow function(s) than "
            ".bifrost/workflows.yaml registers for it — it deploys as source only "
            "and its refs will 404 on the install. Add a workflows.yaml entry to "
            "register it.",
            err=True,
        )

    async def _run() -> int:
        client = _client_for_solution_workspace(workspace, api_url)
        binding = await _resolve_solution_install(
            client,
            workspace,
            descriptor,
            solution_ref,
            org_ref=org,
            is_global=is_global,
            create_scoped_missing=True,
            require_scope_for_missing=True,
        )
        target_id = binding.solution_id

        # Vendor referenced _repo/ shared modules into the bundle so the deployed
        # Solution is self-contained (criterion 5). When allow_outbound_access is on
        # the install can reach _repo/ at runtime, so vendoring is skipped.
        bundle_python = python_files
        vendored: dict[str, str] = {}
        if not descriptor.allow_outbound_access:
            from bifrost.solution_vendoring import vendor_shared_deps

            # Vendoring scans imports and reads each referenced _repo/ module
            # over the network one at a time, so it can take a few seconds on a
            # solution with a deep shared-module graph. Announce it up front so
            # the wait isn't a silent gap before the bundle summary.
            click.echo("Vendoring shared dependencies...")

            read_failures: dict[str, str] = {}
            vendored = await vendor_shared_deps(
                python_files, _vendor_repo_reader(client, read_failures)
            )
            read_failures = _unresolved_vendor_failures(
                read_failures, set(python_files) | set(vendored)
            )
            if read_failures:
                detail = ", ".join(
                    f"{p} ({err})" for p, err in sorted(read_failures.items())
                )
                raise click.ClickException(
                    f"Could not read {len(read_failures)} shared module(s) from "
                    f"_repo/: {detail}. Deploying would silently omit them and the "
                    "Solution would break at runtime — retry; if it persists, check "
                    "API connectivity and permissions."
                )
            if vendored:
                click.echo(f"  vendored {len(vendored)} shared dependency file(s).")
                bundle_python = {**python_files, **vendored}
            else:
                click.echo("  no shared dependencies to vendor.")

        # Vendored modules do not pass through the workspace collector. Validate
        # the assembled map before app prebuild or artifact upload so server and
        # local deployment accept the same Python candidate.
        _validate_solution_python_files(bundle_python)

        source_apps = [
            app for app in apps if (app.get("src_files") or app.get("bin_files"))
        ]
        prebuilt = {}
        if source_apps:
            sdk_package, recipe, reuse = await _lookup_local_builds(client, source_apps, str(target_id))
            prebuilt = _prebuild_apps(
                workspace, source_apps, install_id=target_id,
                sdk_package=sdk_package, recipe=recipe, reuse=reuse,
            )
        extra_text_files = dict(vendored)
        if prebuilt:
            extra_text_files[".bifrost/apps.yaml"] = (
                _apps_manifest_with_prebuilt_dist(workspace, prebuilt)
            )

        summary = summarize_bundle(bundle_python, apps, len(vendored))
        click.echo(summary.message, err=summary.warn)
        zip_bytes = _build_deploy_zip(
            workspace,
            extra_text_files=extra_text_files,
        )

        if prebuilt:
            click.echo("Uploading workspace artifact (source + locally built app dist)...")
        else:
            click.echo("Uploading workspace artifact...")
        # Deploy is async server-side; the POST returns a job id quickly. We give
        # the upload itself a generous timeout (large bundles) but never block on
        # the deploy work — that is observed via the poll loop below.
        deploy = await client.post(
            f"/api/solutions/{target_id}/deploy",
            files={
                "file": (
                    f"{descriptor.slug}.zip",
                    zip_bytes,
                    "application/zip",
                )
            },
            params={"force": "true" if force else "false"},
            timeout=600,
        )
        if deploy.status_code != 202:
            # Synchronous refusals (git-connected, captured-but-unpulled entities)
            # come back on the POST itself, before any job is created.
            click.echo(f"Deploy failed: {deploy.status_code} {deploy.text}", err=True)
            return 1
        job_id = deploy.json()["deploy_job_id"]
        click.echo(f"Deploying install {target_id} (job {job_id})...")
        return await _poll_deploy_job(client, job_id)

    rc = asyncio.run(_run())
    if rc:
        raise SystemExit(rc)


@solution_group.command(
    name="install",
    help="Install a Solution from a workspace zip (drag-and-drop equivalent).",
)
@click.argument("zip_path", type=click.Path(exists=True, dir_okay=False))
@org_option
@click.option(
    "--set",
    "set_values",
    multiple=True,
    help="Config value KEY=VALUE (repeatable). Applied atomically with the deploy.",
)
@click.option(
    "--password",
    default=None,
    help="Decryption password for a full-backup zip (required when the zip carries secrets).",
)
@click.option(
    "--replace-secrets",
    is_flag=True,
    default=False,
    help="Overwrite existing config values when the zip carries conflicting secret values.",
)
@click.option(
    "--replace-data",
    is_flag=True,
    default=False,
    help="Overwrite existing table data when the zip carries conflicting rows.",
)
@click.option(
    "--reactivate",
    is_flag=True,
    default=False,
    help="Reactivate an existing inactive (uninstalled) install of the same slug rather than refusing.",
)
@click.option("--allow-sdk-access/--no-allow-sdk-access", default=True, help="Permit calls to published Python exports on a new installation.")
def install_cmd(
    allow_sdk_access: bool,
    zip_path: str,
    org: str | None,
    is_global: bool,
    set_values: tuple[str, ...],
    password: str | None,
    replace_secrets: bool,
    replace_data: bool,
    reactivate: bool,
) -> None:
    """POST a Solution workspace zip to ``/api/solutions/install``.

    The server unzips it, resolves-or-creates the install, deploys the bundle,
    and applies any ``--set`` config values atomically under the install lock.

    Org targeting follows the unified ``--org`` standard: HOME (omit) installs
    into the caller's own org, ``--global`` (or ``--org none|global``) installs
    globally, and ``--org <id|name>`` installs into that org. This is a behavior
    change — a bare ``install`` is no longer a global install.

    Full-backup zips (exported with ``--mode full``) carry an encrypted secrets
    blob; supply ``--password`` to decrypt it.  On a 409 collision the server
    names the conflicting keys — re-run with ``--replace-secrets`` to overwrite.
    A wrong password returns 422.

    If the slug already has an INACTIVE (uninstalled) install in the target org,
    the server returns 409 with ``reason=inactive_install_exists``.  Pass
    ``--reactivate`` to flip that install back to active and redeploy the bundle
    atop the retained frozen data.
    """
    config_values: dict[str, str] = {}
    for pair in set_values:
        if "=" not in pair:
            raise click.ClickException(f"--set expects KEY=VALUE, got: {pair}")
        key, _, value = pair.partition("=")
        config_values[key] = value

    zip_bytes = pathlib.Path(zip_path).read_bytes()

    async def _run() -> int:
        client = BifrostClient.get_instance(require_auth=True)
        form: dict[str, str] = {"config_values": json.dumps(config_values)}
        # HOME/ORG resolve to a concrete org id (sent as organization_id);
        # GLOBAL resolves to None and the field is omitted (the install endpoint
        # treats an absent organization_id as a global install).
        target_org_id = await _resolve_install_org(client, org, is_global)
        if target_org_id is not None:
            form["organization_id"] = target_org_id
        if password is not None:
            form["password"] = password
        # FastAPI Form() parses "true"/"false" for bool fields.
        if replace_secrets:
            form["replace_secrets"] = "true"
        if replace_data:
            form["replace_data"] = "true"
        if not allow_sdk_access:
            form["allow_sdk_access"] = "false"
        url = "/api/solutions/install"
        if reactivate:
            url += "?reactivate=true"
        # Install is async server-side: the POST validates the zip + password
        # synchronously and returns a job id quickly. Give the upload itself a
        # generous timeout (large bundles) but never block on the deploy work —
        # that is observed via the poll loop below.
        resp = await client.post(
            url,
            files={"file": (pathlib.Path(zip_path).name, zip_bytes, "application/zip")},
            data=form,
            timeout=600,
        )
        # Synchronous fail-fast refusals come back on the POST itself, before any
        # job is created (wrong/missing password → 422; bad zip → 422; inactive
        # install of the same slug → structured 409 prompt). The build gates
        # (collision, downgrade, git-connected) surface as a FAILED job, read via
        # the poll loop.
        if resp.status_code == 409:
            detail = resp.json().get("detail", {})
            if isinstance(detail, dict) and detail.get("reason") == "inactive_install_exists":
                click.echo(
                    f"An inactive install of '{detail.get('slug')}' already exists "
                    f"(id={detail.get('solution_id')}).",
                    err=True,
                )
                click.echo(
                    "Re-run with --reactivate to reactivate it, "
                    "or delete the existing install first.",
                    err=True,
                )
            else:
                click.echo(f"Install conflict: {detail}", err=True)
            return 1
        if resp.status_code == 422:
            detail = resp.json().get("detail", resp.text)
            click.echo(f"Install rejected: {detail}", err=True)
            return 1
        if resp.status_code != 202:
            click.echo(f"Install failed: {resp.status_code} {resp.text}", err=True)
            return 1
        job_id = resp.json()["deploy_job_id"]
        click.echo(f"Installing solution (job {job_id})...")
        return await _poll_deploy_job(client, job_id, action="Install")

    rc = asyncio.run(_run())
    if rc:
        raise SystemExit(rc)


@solution_group.command(
    name="export",
    help="Download a Solution's workspace zip (shareable or full backup).",
)
@click.argument("solution_ref")
@click.option(
    "--mode",
    type=click.Choice(["shareable", "full"]),
    default="shareable",
    show_default=True,
    help="shareable (code+schema, no password) or full (+secrets+data, password required).",
)
@click.option(
    "--password",
    default=None,
    help="Required for --mode full; encrypts the secrets blob.",
)
@click.option(
    "--include-data",
    "include_data",
    is_flag=True,
    default=False,
    help="Include table row data and solution files in the encrypted tier. Requires --mode full.",
)
@click.option(
    "--out",
    "out_path",
    default=None,
    help="Output zip path (default: <slug>-<version>.zip in the current directory).",
)
def export_cmd(
    solution_ref: str,
    mode: str,
    password: str | None,
    include_data: bool,
    out_path: str | None,
) -> None:
    """GET /api/solutions/{id}/export and write the zip to disk.

    SOLUTION_REF may be a solution id (UUID) or a slug.  Slugs are resolved
    via the solutions list endpoint.

    Use ``--include-data`` with ``--mode full`` to include table row data and
    solution-owned file sidecars in the encrypted tier.
    """
    if mode == "full" and not password:
        raise click.UsageError("--mode full requires --password")
    if include_data and mode != "full":
        raise click.UsageError("--include-data requires --mode full")

    async def _run() -> int:
        import uuid as _uuid

        client = BifrostClient.get_instance(require_auth=True)

        # Resolve solution_ref: if it's a valid UUID use it directly; otherwise
        # look it up by slug via GET /api/solutions.
        sol_id: str
        sol_slug: str | None = None
        sol_version: str | None = None
        try:
            _uuid.UUID(solution_ref)
            sol_id = solution_ref
        except (ValueError, AttributeError):
            # Slug resolution.
            list_resp = await client.get("/api/solutions")
            if list_resp.status_code != 200:
                raise click.ClickException(
                    f"Failed to list solutions ({list_resp.status_code}): {list_resp.text[:200]}"
                )
            installs = list_resp.json().get("solutions", [])
            match = next((s for s in installs if s.get("slug") == solution_ref), None)
            if match is None:
                raise click.ClickException(
                    f"No solution with slug '{solution_ref}' found. "
                    "Pass the solution UUID or check `bifrost solutions list`."
                )
            sol_id = match["id"]
            sol_slug = match.get("slug")
            sol_version = match.get("version")

        # Password rides in the POST body, never the URL query (query-string
        # secrets leak into access logs / proxies / history). mode is not secret.
        # include_data is also not sensitive so it stays in the query.
        params: dict[str, str] = {"mode": mode}
        if include_data:
            params["include_data"] = "true"
        body: dict[str, str] = {}
        if password is not None:
            body["password"] = password

        resp = await client.post(
            f"/api/solutions/{sol_id}/export", params=params, json=body
        )
        if resp.status_code == 422:
            detail = resp.json().get("detail", resp.text)
            raise click.ClickException(f"Export rejected: {detail}")
        if resp.status_code != 200:
            raise click.ClickException(
                f"Export failed ({resp.status_code}): {resp.text[:200]}"
            )

        # Determine output filename: --out override, or parse Content-Disposition,
        # or fall back to <slug>-<version>.zip.
        dest: pathlib.Path
        if out_path:
            dest = pathlib.Path(out_path)
        else:
            cd = resp.headers.get("content-disposition", "")
            filename: str | None = None
            for part in cd.split(";"):
                part = part.strip()
                if part.startswith("filename="):
                    filename = part[len("filename="):].strip('"')
                    break
            if not filename:
                slug = sol_slug or solution_ref
                version = sol_version or "unversioned"
                filename = f"{slug}-{version}.zip"
            dest = pathlib.Path(filename)

        dest.write_bytes(resp.content)
        click.echo(f"Exported {solution_ref} ({mode}) → {dest}")
        return 0

    rc = asyncio.run(_run())
    if rc:
        raise SystemExit(rc)


def _vite_child_env(
    base_env: dict[str, str],
    *,
    app_id: str,
    org_id: str | None,
    access_token: str,
) -> dict[str, str]:
    """Environment for the `solution start` Vite child.

    The bundle-visible BIFROST_API_URL is `/`, meaning the browser's current
    origin. That origin is the LOCAL PROXY even when an outer development
    proxy remaps its loopback port (for example Codex exposing local :3000 as
    browser-visible :62464). An absolute internal URL would bypass the outer
    proxy from browser JavaScript. Pointing at the upstream API is also wrong:
    the local proxy injects install scope and runs local path::fn refs.
    """
    env = dict(base_env)
    env["VITE_BIFROST_APP_ID"] = app_id
    # Omit the org var entirely for a global install: "" is not null once it
    # reaches the app (`?? null` doesn't catch it), and the proxy config uses
    # None for the same install — the two must agree (issue #463).
    if org_id:
        env["VITE_BIFROST_ORG_ID"] = org_id
    else:
        env.pop("VITE_BIFROST_ORG_ID", None)
    env["BIFROST_API_URL"] = "/"
    env["BIFROST_ACCESS_TOKEN"] = access_token
    return env


async def _bind_dev_app(client, chosen, solution_id):
    """Resolve portable app identity and establish user-bound install provenance."""
    from dataclasses import replace

    from bifrost.solution_dev.session import SolutionDevSession

    session = SolutionDevSession(client, solution_id, chosen.app_id)
    try:
        await session.headers()
    except httpx.HTTPError as exc:
        raise click.ClickException(
            f"Could not establish Solution development context: {exc}"
        ) from exc
    client._solution_dev_session = session
    return replace(chosen, app_id=session.app_id)


@solution_group.command(
    name="start",
    help=(
        "Run the app's dev server + local workflows on one stable origin. "
        "Preview credentials are renewed automatically."
    ),
)
@click.argument("app_slug", required=False)
@click.option("--solution", "solution_ref", default=None, help="Install id or unique slug.")
@click.option("--url", "api_url", default=None, help="Bifrost instance URL (default: current profile).")
@click.option(
    "--port",
    default=3000,
    show_default=True,
    type=int,
    help="Stable local proxy origin port; reuse it across restarts.",
)
@click.option("--host", "bind_host", default="127.0.0.1", show_default=True,
              help="Address for the local origin to bind.")
@click.option("--public-url", default=None,
              help="Browser-visible origin for the local proxy, e.g. https://dev.example.")
def start_cmd(
    app_slug: str | None,
    solution_ref: str | None,
    api_url: str | None,
    port: int,
    bind_host: str,
    public_url: str | None,
) -> None:
    import shutil

    from bifrost.solution_dev.app_select import AppSelectionError, select_app
    from bifrost.solution_dev.function_host import FunctionHost, set_dev_execution_context
    from bifrost.solution_dev.scaffold_check import (
        ORG_NULL_HINT,
        PATCH_HINT,
        MOUNT_RUNTIME_HINT,
        main_tsx_needs_dev_fallback,
        main_tsx_needs_mount_runtime,
        vite_config_needs_org_null,
    )

    # Walk up to the solution root like scaffold-app and `bifrost run` do —
    # requiring cwd == root fails from apps/<slug>/ for no reason (issue #462).
    workspace = find_solution_root(pathlib.Path.cwd())
    if workspace is None:
        raise click.ClickException(
            f"Not inside a Solution workspace (no {DESCRIPTOR_FILENAME} here or in any "
            "parent directory). Run `bifrost solution init` first."
        )
    descriptor = load_descriptor(workspace)

    client = _client_for_solution_workspace(workspace, api_url)
    binding = asyncio.run(
        _resolve_solution_install(client, workspace, descriptor, solution_ref)
    )
    org_info = (
        {"id": binding.organization_id}
        if binding.organization_id is not None
        else None
    )

    try:
        chosen = select_app(workspace, slug=app_slug)
    except AppSelectionError as exc:
        raise click.ClickException(str(exc))

    chosen = asyncio.run(_bind_dev_app(client, chosen, binding.solution_id))

    main_tsx = chosen.app_dir / "src" / "main.tsx"
    if main_tsx_needs_dev_fallback(main_tsx):
        click.echo(PATCH_HINT, err=True)
    if main_tsx_needs_mount_runtime(main_tsx):
        click.echo(MOUNT_RUNTIME_HINT, err=True)
    if vite_config_needs_org_null(chosen.app_dir / "vite.config.ts"):
        click.echo(ORG_NULL_HINT, err=True)

    click.echo(f"Using Solution install id: {binding.solution_id}")

    set_dev_execution_context(
        user=client.user, org=org_info, solution_id=binding.solution_id
    )

    host = FunctionHost(workspace, client=client)
    host.reload()
    refs = host.refs()
    click.echo(f"Discovered {len(refs)} local function(s):")
    for ref in refs:
        click.echo(f"  {ref}")
    for rel, err in sorted(host.failures().items()):
        click.echo(f"  ⚠ import error in {rel}: {err}", err=True)

    # Spawn npm via the RESOLVED path: shutil.which honors PATHEXT (finds
    # `npm.cmd` on Windows) but CreateProcess with a literal "npm" argv[0] does
    # not — a bare "npm" spawn raises FileNotFoundError there.
    npm = shutil.which("npm")
    if npm is None:
        raise click.ClickException("npm not found on PATH — install Node.js to run the dev server.")
    # Cheap, deterministic refusals come BEFORE a possibly-minutes install:
    # aborting on a busy port after the user sat through npm is hostile.
    vite_port = port + 1
    _ensure_port_free(port)
    _ensure_port_free(vite_port)

    legacy_sdk_url = _legacy_sdk_url_for_other_instance(
        chosen.app_dir, client.api_url
    )
    if legacy_sdk_url is not None:
        click.echo(
            "Ignoring the app's legacy instance-specific `bifrost` dependency "
            "and installing the SDK from the selected instance without rewriting "
            "package.json."
        )
    have_node_modules = (chosen.app_dir / "node_modules").is_dir()
    have_sdk = (chosen.app_dir / "node_modules" / "bifrost").is_dir()
    if legacy_sdk_url is not None or not have_node_modules or not have_sdk:
        click.echo("Installing app dependencies and the selected instance's SDK…")
        dep_spec = f"bifrost@{client.api_url.rstrip('/')}{_SDK_DOWNLOAD_SUFFIX}"
        try:
            subprocess.run(
                [
                    npm,
                    "install",
                    "--no-save",
                    "--package-lock=false",
                    dep_spec,
                ],
                cwd=chosen.app_dir,
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            if have_node_modules and have_sdk:
                # Preserve a working offline install. Nothing in the workspace
                # was rewritten, so the next start naturally retries.
                click.echo(
                    "  warning: installing the selected instance's SDK failed — "
                    "continuing with the previously installed dependencies "
                    "(the SDK may be stale until npm install succeeds).",
                    err=True,
                )
            else:
                # First run on a fresh machine is when this most likely fails
                # (registry hiccup, unreachable SDK download) — a one-line
                # error, never a raw traceback (issue #459).
                raise click.ClickException(
                    f"npm install failed in {chosen.app_dir} (exit {exc.returncode}) "
                    "— see the npm output above."
                )

    async def _fetch_server_version() -> tuple[str | None, int | None, int | None, list[int]]:
        resp = await client.get("/api/version")
        if resp.status_code != 200:
            return None, None, None, []
        data = resp.json()
        fp = data.get("sdk_fingerprint")
        fp = fp if isinstance(fp, str) else None
        if fp == "unavailable":
            # Server's own toolchain failed to compute a fingerprint — no
            # signal to compare against, treat like an old server.
            fp = None
        contract = data.get("sdk_contract_version")
        contract = contract if isinstance(contract, int) else None
        major = data.get("sdk_binding_api_major")
        major = major if type(major) is int else None
        supported = data.get("sdk_supported_binding_api_majors", [])
        supported = supported if isinstance(supported, list) and all(type(item) is int for item in supported) else []
        return fp, contract, major, supported

    try:
        server_fp, server_contract, server_binding_major, supported_binding_majors = asyncio.run(_fetch_server_version())
    except Exception:
        # The staleness check must never block `start`: network errors, an
        # old server without this field, bad JSON, or anything else the
        # server does wrong all degrade to "no warning", not a crash.
        server_fp, server_contract, server_binding_major, supported_binding_majors = None, None, None, []

    warning = sdk_staleness_warning(
        installed_sdk_fingerprint(chosen.app_dir),
        server_fp,
        installed_sdk_contract(chosen.app_dir),
        server_contract,
        installed_binding_api_major=installed_sdk_binding_api_major(chosen.app_dir),
        server_binding_api_major=server_binding_major,
        supported_binding_api_majors=supported_binding_majors,
    )
    if warning is not None:
        message, severity = warning
        click.secho(message, fg="red" if severity == "breaking" else "yellow")

    proxy_origin = (public_url or f"http://127.0.0.1:{port}").rstrip("/")
    vite_env = _vite_child_env(
        dict(os.environ),
        app_id=chosen.app_id,
        org_id=(org_info or {}).get("id"),
        access_token=client._access_token,
    )

    # Run `npm run dev` in its OWN process group (start_new_session) so teardown
    # can signal the WHOLE group: `npm` spawns the real `vite` node process as a
    # child, and a plain terminate() of `npm` orphans `vite` (it keeps the port
    # bound). Killing the group reaps both. (POSIX; Windows falls back to a plain
    # terminate of the npm process.)
    vite_proc = subprocess.Popen(
        [npm, "run", "dev", "--", "--port", str(vite_port), "--strictPort"],
        cwd=chosen.app_dir, env=vite_env,
        start_new_session=True,
    )
    try:
        _wait_for_vite(vite_proc, vite_port)
    except BaseException:
        # BaseException: a Ctrl-C during the (up to 60s) readiness wait must
        # tear the detached npm+vite group down too, or it survives orphaned
        # and holds the port for the next start.
        _terminate_process_group(vite_proc)
        raise

    try:
        asyncio.run(
            _serve(
                client,
                chosen,
                org_info,
                host,
                port,
                vite_port,
                workspace,
                binding.solution_id,
                bind_host,
                proxy_origin,
                descriptor.allow_outbound_access,
            )
        )
    finally:
        _terminate_process_group(vite_proc)


# ── capture: adopt loose _repo/ entities into an install (migration) ─────────

# Selector kinds whose values resolve by NAME against the candidates listing.
# (Configs are keyed by their string key directly, so they need no resolution.)
_CAPTURE_NAME_KINDS = ("workflows", "tables", "apps", "forms", "agents", "claims")


def _resolve_capture_selectors(
    candidates: dict, raw: dict[str, tuple[str, ...]]
) -> dict[str, list[str]]:
    """Map user-supplied selector values (NAME or id) to entity ids.

    ``candidates`` is the ``/capture/candidates`` payload — the loose same-scope
    universe the install can adopt. A value that already looks like one of the
    listed ids passes through; otherwise it's matched by ``name``. Unknown values
    raise so the migration fails loudly instead of silently capturing nothing.
    Configs pass through verbatim (they're keyed by string key, not id).
    """
    resolved: dict[str, list[str]] = {}
    for kind in _CAPTURE_NAME_KINDS:
        rows = candidates.get(kind) or []
        by_id = {str(r["id"]): str(r["id"]) for r in rows}
        by_name = {r["name"]: str(r["id"]) for r in rows}
        out: list[str] = []
        for value in raw.get(kind, ()):  # type: ignore[arg-type]
            if value in by_id:
                out.append(by_id[value])
            elif value in by_name:
                out.append(by_name[value])
            else:
                raise click.ClickException(
                    f"no loose {kind[:-1]} named or id'd '{value}' is capturable "
                    f"by this install (not in /capture/candidates for its scope)."
                )
        resolved[kind] = out
    resolved["configs"] = list(raw.get("configs", ()))
    return resolved


def _print_capture_preview(preview: dict) -> None:
    """Render the dependency walker's preview for ``--dry-run``."""
    pulled = preview.get("pulled_in") or []
    outside = preview.get("outside_references") or []
    if pulled:
        click.echo("Will also pull in (forward dependency closure):")
        for d in pulled:
            click.echo(f"  + {d['kind']}: {d['name']}")
    else:
        click.echo("Nothing extra is pulled in beyond your selection.")
    if outside:
        click.echo("")
        click.echo("⚠ Outside references (left loose, will point across the boundary):")
        for r in outside:
            click.echo(
                f"  {r['referencer_kind']} '{r['referencer_name']}' still uses "
                f"{r['target_kind']} '{r['target_name']}'"
            )
    click.echo("")
    click.echo(
        "Note: the dependency scan is static — computed/dynamic refs "
        "(importlib, variable table names) are invisible. Review before applying."
    )


@solution_group.command(
    name="capture",
    help="Adopt loose _repo/ entities into an install (migration). "
    "--dry-run previews the dependency closure + outside references first.",
)
@click.argument("solution_id")
@click.option("--workflow", "workflows", multiple=True, help="Workflow name or id (repeatable).")
@click.option("--table", "tables", multiple=True, help="Table name or id (repeatable).")
@click.option("--app", "apps", multiple=True, help="App name or id (repeatable).")
@click.option("--form", "forms", multiple=True, help="Form name or id (repeatable).")
@click.option("--agent", "agents", multiple=True, help="Agent name or id (repeatable).")
@click.option("--claim", "claims", multiple=True, help="Custom-claim name or id (repeatable).")
@click.option("--config", "configs", multiple=True, help="Config key (repeatable).")
@click.option(
    "--include-imports/--no-include-imports", default=False, show_default=True,
    help="Also bundle the transitive modules/ import closure of captured workflows.",
)
@click.option("--dry-run", is_flag=True, default=False,
              help="Preview the dependency closure + outside references; capture nothing.")
@click.option("--yes", is_flag=True, default=False,
              help="Skip the confirmation prompt (capture is terminal).")
def capture_cmd(
    solution_id: str,
    workflows: tuple[str, ...],
    tables: tuple[str, ...],
    apps: tuple[str, ...],
    forms: tuple[str, ...],
    agents: tuple[str, ...],
    claims: tuple[str, ...],
    configs: tuple[str, ...],
    include_imports: bool,
    dry_run: bool,
    yes: bool,
) -> None:
    raw = {
        "workflows": workflows, "tables": tables, "apps": apps, "forms": forms,
        "agents": agents, "claims": claims, "configs": configs,
    }
    if not any(raw.values()):
        raise click.ClickException(
            "no entities selected — pass at least one of "
            "--workflow/--table/--app/--form/--agent/--claim/--config."
        )

    if not dry_run and not yes:
        # Warning and prompt on the SAME stream (stdout, where click.confirm
        # prompts) — split streams leave a redirected user staring at a
        # seemingly hung terminal with the question in their log file.
        click.echo(
            "Capture is terminal: the selected _repo/ entities are adopted into "
            f"install {solution_id} and stop being loose/global. A later "
            "`bifrost deploy` of this Solution replaces captured state that was "
            "never pulled into the workspace. This cannot be undone by "
            "uninstall. Use --dry-run to preview first."
        )
        try:
            proceed = click.confirm("Proceed with capture?")
        except click.exceptions.Abort:
            # EOF / Ctrl-C on the prompt (e.g. scripted use without --yes):
            # decline, don't traceback — handle_solution doesn't catch Abort.
            proceed = False
        if not proceed:
            click.echo("Aborted — nothing was captured. Re-run with --yes to skip the prompt.")
            # Non-zero: a scripted `capture && deploy` chain must not roll on
            # past a capture that never happened.
            raise SystemExit(1)

    async def _run() -> int:
        client = BifrostClient.get_instance(require_auth=True)
        cand = await client.get(f"/api/solutions/{solution_id}/capture/candidates")
        if cand.status_code != 200:
            raise click.ClickException(
                f"Failed to list capture candidates ({cand.status_code}): "
                f"{cand.text[:200]}"
            )
        selectors = _resolve_capture_selectors(cand.json(), raw)
        body = {**selectors, "include_imports": include_imports}

        if dry_run:
            preview = await client.post(
                f"/api/solutions/{solution_id}/capture/preview", json=body
            )
            if preview.status_code != 200:
                raise click.ClickException(
                    f"Preview failed ({preview.status_code}): {preview.text[:200]}"
                )
            _print_capture_preview(preview.json())
            click.echo("Dry run — nothing was captured.")
            return 0

        resp = await client.post(
            f"/api/solutions/{solution_id}/capture", json=body
        )
        if resp.status_code not in (200, 201):
            raise click.ClickException(
                f"Capture failed ({resp.status_code}): {resp.text[:300]}"
            )
        r = resp.json()
        click.echo(
            f"Captured into install {solution_id}: "
            f"{r.get('workflows_captured', 0)} workflow(s), "
            f"{r.get('tables_captured', 0)} table(s), "
            f"{r.get('apps_captured', 0)} app(s), "
            f"{r.get('forms_captured', 0)} form(s), "
            f"{r.get('agents_captured', 0)} agent(s), "
            f"{r.get('claims_captured', 0)} claim(s), "
            f"{r.get('config_declarations_captured', 0)} config declaration(s)."
        )
        return 0

    rc = asyncio.run(_run())
    if rc:
        raise SystemExit(rc)


@solution_group.command(
    name="migrate-app",
    help="Migrate a v1 inline App directory to a scaffolded V2 App: scaffold "
    "+ port source + rewrite imports + install shadcn. STOPS before build/wire and "
    "prints a checklist of the judgment steps left to you.",
)
@click.argument("source", type=click.Path(exists=True, file_okay=False))
@click.argument("v2_slug")
@click.option("--title", default=None, help="App display title (default: the v2 slug).")
def migrate_app_cmd(source: str, v2_slug: str, title: str | None) -> None:
    """Deterministic 80% of a v1→v2 app migration. The judgment 20% (multi-route
    wiring, unresolved imports, no-v2-equivalent hooks, in-browser design check,
    deploy/cutover/capture) is PRINTED as a checklist, never silently done.

    SOURCE is the v1 app dir (e.g. a pulled ``_repo/apps/<slug>``). Assumes the
    v1 layout (``pages/`` + ``components/``); anything else is reported, not
    guessed.
    """
    src_dir = pathlib.Path(source).resolve()
    title = title or v2_slug
    app_dir = _scaffold_app(v2_slug, None)
    from bifrost.app_migration import migrate_v1_source

    migrate_v1_source(src_dir, app_dir, title=title, lifecycle="solution")


@solution_group.command(
    name="swap-slugs",
    help="Atomically exchange two apps' slugs (v1→v2 migration cutover).",
)
@click.argument("app_a")
@click.argument("app_b")
def swap_slugs_cmd(app_a: str, app_b: str) -> None:
    """Give the v2 app the live slug and park the v1 app under the other slug.

    Accepts app ids or slugs for both arguments. The swap is one transaction
    holding the slug advisory lock, so ``/apps/{slug}`` bookmarks survive the
    cutover with no unowned-slug window. Solution-managed apps are refused (slug
    is a deploy-owned property for those).
    """

    from bifrost.commands.app import swap_app_slugs

    asyncio.run(
        swap_app_slugs(
            BifrostClient.get_instance(require_auth=True), app_a, app_b
        )
    )


_SDK_DOWNLOAD_SUFFIX = "/api/sdk/download"


def _legacy_sdk_url_for_other_instance(
    app_dir: pathlib.Path,
    api_url: str,
) -> str | None:
    """Return a legacy scaffold's stale SDK URL without rewriting user source.

    Older scaffolds persisted ``<instance>/api/sdk/download`` in package.json.
    New scaffolds omit the instance-specific SDK dependency entirely. Start
    recognizes the old shape so it can pass the selected instance's SDK as a
    transient ``npm install --no-save`` argument.
    """
    pkg_file = app_dir / "package.json"
    try:
        pkg = json.loads(pkg_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    deps = pkg.get("dependencies")
    if not isinstance(deps, dict):
        return None
    current = deps.get("bifrost")
    expected = f"{api_url.rstrip('/')}{_SDK_DOWNLOAD_SUFFIX}"
    if (
        not isinstance(current, str)
        or not current.endswith(_SDK_DOWNLOAD_SUFFIX)
        or current == expected
    ):
        return None
    return current


def installed_sdk_fingerprint(app_dir: pathlib.Path) -> str | None:
    """Read the ``bifrost.fingerprint`` stamp from the installed SDK's
    ``package.json``, or ``None`` if it's missing, unreadable, or unstamped
    (an old SDK predating the staleness gate). Pure/no-network — Task 6
    reuses this to decide whether the app's SDK needs `sdk update`."""
    pkg_file = app_dir / "node_modules" / "bifrost" / "package.json"
    try:
        pkg = json.loads(pkg_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    stamp = pkg.get("bifrost")
    if not isinstance(stamp, dict):
        return None
    fingerprint = stamp.get("fingerprint")
    return fingerprint if isinstance(fingerprint, str) else None


def installed_sdk_binding_api_major(app_dir: pathlib.Path) -> int | None:
    """Read the public major from the installed binding, not a server wire version."""
    metadata = _installed_sdk_build_metadata(app_dir)
    value = metadata.get("binding_api_major") if metadata else None
    return value if type(value) is int and value > 0 else None


def sdk_staleness_warning(
    installed_fp: str | None,
    server_fp: str | None,
    installed_contract: int | None,
    server_contract: int | None,
    *,
    installed_binding_api_major: int | None = None,
    server_binding_api_major: int | None = None,
    supported_binding_api_majors: list[int] | None = None,
) -> tuple[str, str] | None:  # (message, severity: "warn"|"breaking") or None
    """Decide whether `solution start` should warn that the locally-installed
    web SDK is stale relative to the server. Pure/no-network — callers own
    fetching `server_fp`/`server_contract` from `GET /api/version` and reading
    `installed_fp`/`installed_contract` via `installed_sdk_fingerprint` /
    `installed_sdk_contract`.

    Tiered: "no change" is silent, "non-breaking" is gentle (yellow), a
    contract mismatch is loud (red) since hooks may actually fail.
    """
    if server_fp is None:
        # Old server (predates the staleness gate), fetch failure, or the
        # server's own toolchain couldn't compute a fingerprint — no signal,
        # so stay silent rather than nag.
        return None
    if installed_binding_api_major is not None:
        if installed_binding_api_major not in (supported_binding_api_majors or []):
            return (
                f"This instance does not support App SDK major {installed_binding_api_major}. "
                "Use a compatible instance or migrate the App's SDK major explicitly.",
                "breaking",
            )
        if installed_binding_api_major != server_binding_api_major or installed_fp == server_fp:
            return None
        return ("App SDK binding update available. Run: bifrost solution sdk update", "warn")
    if installed_fp is not None and installed_fp == server_fp:
        return None  # nothing changed -> never prompts

    update_hint = "Run: bifrost solution sdk update"
    if (
        installed_contract is not None
        and server_contract is not None
        and installed_contract != server_contract
    ):
        return (
            f"Web SDK is incompatible with this server (SDK contract "
            f"v{installed_contract}, server v{server_contract}) — hooks may "
            f"fail. {update_hint}",
            "breaking",
        )

    return (
        f"Web SDK update available (non-breaking). {update_hint}",
        "warn",
    )


def installed_sdk_contract(app_dir: pathlib.Path) -> int | None:
    """Read the ``bifrost.contract`` stamp from the installed SDK's
    ``package.json``, or ``None`` if missing/unreadable/unstamped. Sibling to
    ``installed_sdk_fingerprint``; Task 6 reuses this for the CLI/SDK contract
    version gate."""
    pkg_file = app_dir / "node_modules" / "bifrost" / "package.json"
    try:
        pkg = json.loads(pkg_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    stamp = pkg.get("bifrost")
    if not isinstance(stamp, dict):
        return None
    contract = stamp.get("contract")
    return contract if isinstance(contract, int) else None


@click.group(name="sdk", help="Discover Solution SDKs and manage vendored App SDKs.")
def sdk_group() -> None:
    pass


solution_group.add_command(sdk_group)


def render_solution_sdk_stub(
    sdk_exports: Mapping[str, Mapping[str, Mapping[str, str]]],
) -> str:
    """Render a compact ``.pyi`` surface for deploy-discovered SDK exports.

    The metadata is intentionally descriptive rather than executable. A stub
    lets editors type-check a consuming workflow without importing the remote
    Solution at authoring time.
    """
    lines = ["# Generated by `bifrost solution sdk stubs`. Do not edit.", "from typing import Any", ""]
    namespaces: dict[str, list[tuple[str, str]]] = {}

    for namespace, exports in sdk_exports.items():
        for function_name, metadata in exports.items():
            signature = metadata.get("signature", "")
            if signature.endswith(")"):
                signature += " -> Any"
            namespaces.setdefault(namespace, []).append((function_name, signature))

    for namespace, functions in sorted(namespaces.items()):
        if namespace:
            class_name = "_" + "".join(part.capitalize() for part in namespace.split("_"))
            lines.append(f"class {class_name}:")
            for function_name, signature in sorted(functions):
                open_paren = 0
                close_paren = signature.rfind(") -> ")
                parameters = signature[open_paren + 1:close_paren]
                return_type = signature[close_paren + len(") -> "):]
                self_and_parameters = (
                    "self" if not parameters else f"self, {parameters}"
                )
                lines.append(
                    f"    async def {function_name}({self_and_parameters}) -> {return_type}: ..."
                )
            lines.extend(["", f"{namespace}: {class_name}", ""])
        else:
            for function_name, signature in sorted(functions):
                lines.append(f"async def {function_name}{signature}: ...")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


async def _solution_sdk_metadata(solution_ref: str) -> dict[str, Any]:
    client = BifrostClient.get_instance(require_auth=True)
    solution_id = await RefResolver(client).resolve("solution", solution_ref)
    response = await client.get(f"/api/solutions/{solution_id}")
    response.raise_for_status()
    solution = response.json()
    exports = solution.get("sdk_exports", {})
    if not isinstance(exports, dict):
        raise click.ClickException("Solution SDK metadata returned an invalid sdk_exports value.")
    return {
        "solution_id": str(solution_id),
        "slug": solution.get("slug"),
        "module_name": solution.get("module_name"),
        "allow_sdk_access": solution.get("allow_sdk_access", True),
        "sdk_exports": exports,
    }


@sdk_group.command("discover")
@click.argument("solution_ref")
@json_output_option
@click.pass_context
def sdk_discover_cmd(ctx: click.Context, solution_ref: str) -> None:
    """Show the public Python SDK discovered for a deployed Solution."""
    output_result(asyncio.run(_solution_sdk_metadata(solution_ref)), ctx=ctx)


@sdk_group.command("stubs")
@click.argument("solution_ref")
@click.option(
    "--output",
    "output_path",
    type=click.Path(dir_okay=False, path_type=pathlib.Path),
    help="Write the generated .pyi stub to this path instead of stdout.",
)
def sdk_stubs_cmd(solution_ref: str, output_path: pathlib.Path | None) -> None:
    """Generate a typed ``.pyi`` stub for a deployed Solution SDK."""
    metadata = asyncio.run(_solution_sdk_metadata(solution_ref))
    if not metadata["allow_sdk_access"]:
        raise click.ClickException(
            "SDK access is disabled for this Solution; enable allow_sdk_access first."
        )
    stub = render_solution_sdk_stub(metadata["sdk_exports"])
    if output_path is None:
        click.echo(stub, nl=False)
        return
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(stub, encoding="utf-8")
    click.echo(f"Wrote {output_path}")


@sdk_group.command(
    name="update",
    help="Re-vendor the Bifrost SDK into the app (re-download + reinstall).",
)
@click.argument("path", type=click.Path(exists=True, file_okay=False), default=".")
@click.option(
    "--app",
    "app_slug",
    default=None,
    help="standalone_v2 app slug (required when the Solution has multiple apps).",
)
@click.option("--url", "api_url", default=None, help="Bifrost instance URL (default: current profile).")
def sdk_update_cmd(path: str, app_slug: str | None, api_url: str | None) -> None:
    import shutil

    from bifrost.solution_dev.app_select import AppSelectionError, select_app

    workspace = _workspace_from_path_arg(path)
    if not is_solution_workspace(workspace):
        raise click.ClickException(
            f"No {DESCRIPTOR_FILENAME} in {workspace} — not a Solution workspace. "
            f"Run `bifrost solution init` first."
        )
    descriptor = load_descriptor(workspace)

    client = _client_for_solution_workspace(workspace, api_url)
    binding = asyncio.run(
        _resolve_solution_install(client, workspace, descriptor, None)
    )
    click.echo(f"Using Solution install id: {binding.solution_id}")

    try:
        chosen = select_app(workspace, slug=app_slug)
    except AppSelectionError as exc:
        message = str(exc)
        if app_slug is None and message.startswith("Multiple apps found"):
            message = f"{message} For SDK updates, pass --app <slug>."
        raise click.ClickException(message)

    async def _fetch_server_fingerprint() -> str | None:
        resp = await client.get("/api/version")
        if resp.status_code != 200:
            click.echo(
                f"  warning: could not reach /api/version ({resp.status_code}) — "
                "continuing without server-side verification.",
                err=True,
            )
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        fingerprint = data.get("sdk_fingerprint")
        return fingerprint if isinstance(fingerprint, str) else None

    server_fingerprint = asyncio.run(_fetch_server_fingerprint())
    if server_fingerprint is None:
        click.echo(
            "  note: this server does not report sdk_fingerprint (predates the "
            "staleness gate) — updating without verification."
        )
    elif server_fingerprint == "unavailable":
        click.echo(
            "  note: server could not compute its own SDK fingerprint "
            "(toolchain failure) — updating without verification."
        )
        server_fingerprint = None

    old_fingerprint = installed_sdk_fingerprint(chosen.app_dir)

    if server_fingerprint is not None and old_fingerprint == server_fingerprint:
        click.echo(f"SDK already up to date ({old_fingerprint})")
        return

    bifrost_modules = chosen.app_dir / "node_modules" / "bifrost"
    if bifrost_modules.is_dir():
        shutil.rmtree(bifrost_modules)

    npm = shutil.which("npm")
    if npm is None:
        raise click.ClickException("npm not found on PATH — install Node.js to run this command.")

    dep_spec = f"bifrost@{client.api_url.rstrip('/')}{_SDK_DOWNLOAD_SUFFIX}"
    click.echo(f"Reinstalling {dep_spec}...")
    try:
        subprocess.run(
            [
                npm,
                "install",
                "--force",
                "--no-save",
                "--package-lock=false",
                dep_spec,
            ],
            cwd=chosen.app_dir,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        raise click.ClickException(
            f"npm install failed in {chosen.app_dir} (exit {exc.returncode}) "
            "— see the npm output above."
        )

    new_fingerprint = installed_sdk_fingerprint(chosen.app_dir)

    if server_fingerprint is not None and new_fingerprint != server_fingerprint:
        raise click.ClickException(
            f"SDK still stale after reinstall: was {old_fingerprint!r}, now "
            f"{new_fingerprint!r}, server wants {server_fingerprint!r}. The npm "
            "registry/cache may be serving an old tarball — try again or check "
            "the SDK download endpoint."
        )

    click.echo(f"SDK updated: {old_fingerprint} -> {new_fingerprint}")


@sdk_group.command("deployed-status")
@click.argument("solution_ref")
@click.pass_context
def sdk_deployed_status_cmd(ctx: click.Context, solution_ref: str) -> None:
    """Show deployed SDK status for Apps owned by a Solution install."""

    async def run() -> dict[str, Any]:
        client = BifrostClient.get_instance(require_auth=True)
        solution_id = await RefResolver(client).resolve("solution", solution_ref)
        response = await client.get(f"/api/solutions/{solution_id}/sdk/status")
        response.raise_for_status()
        return response.json()

    output_result(asyncio.run(run()), ctx=ctx)


@sdk_group.command("deployed-update")
@click.argument("solution_ref")
@click.pass_context
def sdk_deployed_update_cmd(ctx: click.Context, solution_ref: str) -> None:
    """Queue deployed SDK update jobs for Apps owned by a Solution install."""

    async def run() -> dict[str, Any]:
        client = BifrostClient.get_instance(require_auth=True)
        solution_id = await RefResolver(client).resolve("solution", solution_ref)
        response = await client.post(f"/api/solutions/{solution_id}/sdk/update")
        response.raise_for_status()
        body = response.json()

        skipped = body.get("skipped", [])
        for item in skipped:
            click.echo(
                f"Skipped {item.get('application_id')}: {item.get('reason')}",
                err=True,
            )

        completed_jobs: list[dict[str, Any]] = []
        failed_jobs: list[str] = []
        for item in body.get("accepted", []):
            job_id = str(item["job_id"])
            click.echo(f"Queued Solution App SDK update job {job_id}", err=True)
            try:
                completed_jobs.append(
                    await poll_platform_job(
                        client,
                        job_id,
                        label="SDK update",
                        failure_label="Solution App SDK update",
                    )
                )
            except click.ClickException as exc:
                failed_jobs.append(f"{job_id}: {exc.message}")

        result = dict(body)
        result["jobs"] = completed_jobs
        if failed_jobs:
            raise click.ClickException(
                f"{len(failed_jobs)} Solution App SDK update job(s) failed: "
                + "; ".join(failed_jobs)
            )
        return result

    output_result(asyncio.run(run()), ctx=ctx)


def _ensure_port_free(port: int) -> None:
    """Refuse to spawn vite onto a port something already serves.

    An orphaned dev server from a previous run holding the port makes the new
    child die under ``--strictPort`` while readiness probes happily connect to
    the LEFTOVER — `start` would silently serve the stale app (live-drive
    finding). Checking before the spawn is deterministic; probing after it is
    a race against npm's cold start.
    """
    import socket

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            pass
    except OSError:
        return
    raise click.ClickException(
        f"Port {port} is already in use — an orphaned app dev server from a "
        "previous run is the usual cause. Kill the process holding it (or "
        "pass --port to pick a different pair) and re-run."
    )


def _wait_for_vite(proc: "subprocess.Popen", port: int, timeout: float = 60.0) -> None:
    """Block until the Vite child accepts TCP connections; fail fast if it dies.

    ``--strictPort`` makes Vite exit when its port is taken; without this
    check the proxy serves unexplained 502s while the only clue scrolls past
    in npm output (issue #460). ``_ensure_port_free`` ran before the spawn,
    so a connect success here can only be our child.
    """
    import socket

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            raise click.ClickException(
                f"The app dev server (vite) exited with code {code} before "
                f"serving — see its output above."
            )
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.25)
    raise click.ClickException(
        f"vite did not start listening on port {port} within {int(timeout)}s — "
        "see its output above."
    )


def _terminate_windows_tree(proc: "subprocess.Popen") -> None:
    """Kill the npm process AND its children on Windows.

    There are no process groups there: a bare terminate() reaps npm but
    orphans its vite child, which keeps the port bound and breaks the next
    start under --strictPort (issue #461). ``taskkill /T`` kills the tree.
    """
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    except OSError:
        # taskkill missing from PATH (stripped CI shell): at minimum reap the
        # direct child like the pre-taskkill code did, rather than crash the
        # teardown and leave the whole tree running.
        proc.terminate()


def _terminate_process_group(proc: "subprocess.Popen") -> None:
    """Stop a child and any grandchildren it spawned in its process group.

    `npm run dev` forks `vite`; killing only `npm` leaves `vite` holding the
    port. SIGTERM the group, wait briefly, then SIGKILL the group if needed.
    """
    import signal

    if not hasattr(os, "killpg"):
        # Windows: no process groups — taskkill the whole tree instead.
        _terminate_windows_tree(proc)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # taskkill /F already force-killed the tree; a wait timing out
            # here means Windows is slow to reap — nothing more to do, and
            # teardown must not raise.
            pass
        return

    def _signal_group(sig: int) -> None:
        # start_new_session=True guarantees pgid == proc.pid, and the group
        # outlives a reaped leader: os.getpgid(pid) raises ESRCH once poll()
        # reaps npm, silently skipping the kill while vite lives on. Signal
        # the group id directly.
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass  # whole group already gone / not ours

    _signal_group(signal.SIGTERM)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        _signal_group(signal.SIGKILL)


def _dev_proxy_config(client, chosen, org_info, solution_id, global_repo_access):
    from bifrost.solution_dev.proxy import DevProxyConfig

    return DevProxyConfig(
        upstream_url=client.api_url.rstrip("/"),
        token=client._access_token,
        app_id=chosen.app_id,
        org_id=(org_info or {}).get("id"),
        solution_id=solution_id,
        global_repo_access=global_repo_access,
        refresh_token=client.refresh_access_token,
        dev_context_headers=(
            client._solution_dev_session.headers
            if getattr(client, "_solution_dev_session", None) is not None
            else None
        ),
    )


async def _serve(
    client,
    chosen,
    org_info,
    host,
    port,
    vite_port,
    workspace,
    solution_id,
    bind_host,
    proxy_origin,
    global_repo_access,
):
    from aiohttp import web

    from bifrost.solution_dev.proxy import build_dev_app
    from bifrost.solution_dev.reload import start_function_watch

    cfg = _dev_proxy_config(
        client, chosen, org_info, solution_id, global_repo_access
    )
    app = build_dev_app(cfg, host, vite_url=f"http://127.0.0.1:{vite_port}")
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, bind_host, port)
    await site.start()
    observer = start_function_watch(workspace, host)
    click.echo(f"\n  Bifrost solution dev server → {proxy_origin}\n")
    click.echo(f"  Bound to {bind_host}:{port}\n")
    click.echo("  Press Ctrl-C to stop.\n")
    try:
        while True:
            await asyncio.sleep(3600)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        observer.stop()
        observer.join(timeout=2)
        await runner.cleanup()


def _workspace_import_decisions(
    preview: dict[str, Any], *, keep_all: bool, replace_all: bool,
    decisions_path: pathlib.Path | None, json_output: bool,
) -> list[dict[str, str]]:
    conflicts = [item for item in preview.get("items", []) if item.get("classification") == "conflict"]
    if keep_all and replace_all:
        raise click.UsageError("--keep-all and --replace-all cannot be combined")
    if decisions_path is not None:
        raw = json.loads(decisions_path.read_text())
        values = raw.get("decisions", raw) if isinstance(raw, dict) else raw
        if not isinstance(values, list):
            raise click.ClickException("--decisions must contain a JSON list or {\"decisions\": [...]} object")
        supplied = {item.get("item_id"): item for item in values if isinstance(item, dict)}
        if set(supplied) != {item["id"] for item in conflicts}:
            raise click.ClickException("--decisions must explicitly cover every conflict")
        return values
    if keep_all or replace_all:
        action = "keep" if keep_all else "replace"
        return [{"item_id": item["id"], "action": action} for item in conflicts]
    if not conflicts:
        return []
    if json_output or not click.get_text_stream("stdin").isatty():
        raise click.ClickException("Use --keep-all, --replace-all, or --decisions for noninteractive workspace imports.")
    click.echo("Warning: workspace import creates uncommitted changes; review references and run compatibility checks before committing.")
    decisions: list[dict[str, str]] = []
    remaining_action: str | None = None
    for item in conflicts:
        choice = remaining_action or click.prompt(
            f"{item['kind']} {item['name']} [k]eep/[r]eplace/[K]eep all/[R]eplace all",
            type=click.Choice(["k", "r", "K", "R"]),
        )
        if choice == "K":
            remaining_action = "keep"
            choice = "keep"
        elif choice == "R":
            remaining_action = "replace"
            choice = "replace"
        decisions.append({"item_id": item["id"], "action": "keep" if choice in {"k", "keep"} else "replace"})
    return decisions


def _print_workspace_import_preview(preview: dict[str, Any]) -> None:
    """Render the staged workspace changes before any decisions are applied."""
    items = preview.get("items", [])
    conflicts = sum(item.get("classification") == "conflict" for item in items)
    creates = sum(item.get("classification") == "create" for item in items)
    unchanged = sum(item.get("classification") == "unchanged" for item in items)
    if preview.get("source_kind") == "repo" or preview.get("repo_url"):
        coords = " ".join(
            part for part in (
                f"repo {preview.get('repo_url')}" if preview.get("repo_url") else None,
                f"ref {preview.get('git_ref')}" if preview.get("git_ref") else None,
                f"path {preview.get('repo_subpath')}" if preview.get("repo_subpath") else None,
                f"commit {preview.get('resolved_commit')}" if preview.get("resolved_commit") else None,
            ) if part
        )
        if coords:
            click.echo(f"Source: {coords} (one-time snapshot; no ongoing connection).")
    scope = preview.get("organization_id")
    click.echo(
        f"Scope: {'organization ' + scope if scope else 'global workspace content'} "
        "(files, integrations, and roles are always global)."
    )
    click.echo(
        "Review compatibility: package definitions were designed together; "
        "mixed keep/replace choices can change references."
    )
    click.echo(
        "Workspace import preview: "
        f"{conflicts} conflict{'s' if conflicts != 1 else ''}, "
        f"{creates} create{'s' if creates != 1 else ''}, "
        f"{unchanged} unchanged."
    )
    for warning in preview.get("warnings", []):
        click.echo(f"Warning: {warning}")
    click.echo("Warning: the result is unattached workspace content and creates uncommitted workspace Git changes.")
    for item in items:
        click.echo(
            f"{item['classification']:<9} {item['kind']:<12} {item['name']}"
        )
        details = []
        if item.get("match_key"):
            details.append(f"matched by {item['match_key']}")
        if item.get("target_id"):
            details.append(f"replace preserves destination ID {item['target_id']}")
        if details:
            click.echo(f"  {'; '.join(details)}")


@solution_group.command("import-workspace", help="Import a Solution package as unattached workspace content (one-time snapshot).")
@click.argument("archive", type=click.Path(exists=True, dir_okay=False, path_type=pathlib.Path), required=False)
@click.option("--repo", "repo_url", default=None, help="Solution git repository URL (snapshot import; mutually exclusive with ARCHIVE).")
@click.option("--ref", "git_ref", default=None, help="Git ref to import (default branch when omitted).")
@click.option("--path", "repo_subpath", default=None, help="Package subfolder within the repository.")
@click.option("--org", "org_ref", default=None, help="Target organization name or UUID for scoped definitions. Omit for global workspace content.")
@click.option("--global", "is_global", is_flag=True, help="Target global workspace content (the default).")
@click.option("--keep-all", is_flag=True, help="Keep every conflicting destination item.")
@click.option("--replace-all", is_flag=True, help="Replace every conflicting destination item.")
@click.option("--decisions", type=click.Path(exists=True, dir_okay=False, path_type=pathlib.Path))
@click.option("--preview", "preview_only", is_flag=True, help="Print the staged collision preview without queuing an import.")
@click.option("--json", "json_output", is_flag=True, help="Emit raw preview and terminal job JSON.")
@click.option("--git-source-id", default=None, help="Authorized Solution GitHub App source UUID; requires --repo.")
def import_workspace_cmd(
    archive: pathlib.Path | None, repo_url: str | None, git_ref: str | None,
    repo_subpath: str | None, org_ref: str | None, is_global: bool,
    keep_all: bool, replace_all: bool,
    decisions: pathlib.Path | None, preview_only: bool, json_output: bool,
    git_source_id: str | None,
) -> None:
    """Preview, explicitly decide conflicts, and queue a workspace import."""
    if archive is not None and repo_url is not None:
        raise click.UsageError("ARCHIVE and --repo are mutually exclusive.")
    if archive is None and repo_url is None:
        raise click.UsageError("Provide ARCHIVE or --repo.")
    if repo_url is None and (git_ref is not None or repo_subpath is not None or git_source_id is not None):
        raise click.UsageError("--ref, --path and --git-source-id require --repo.")
    async def _run() -> dict[str, Any]:
        from bifrost.org_target import resolve_org_target

        client = BifrostClient.get_instance(require_auth=True)
        # Unlike entity commands (omit = your org), a workspace import defaults
        # to global content; --org opts a single organization into scope.
        try:
            target = await resolve_org_target(org_ref, is_global, RefResolver(client))
        except ValueError as exc:
            raise click.UsageError(str(exc)) from exc
        organization_id = target.organization_id
        if repo_url is not None:
            response = await client.post(
                "/api/solutions/import-workspace/preview-repo",
                json={
                    "repo_url": repo_url,
                    **({"git_source_id": git_source_id} if git_source_id is not None else {}),
                    "git_ref": git_ref,
                    "repo_subpath": repo_subpath,
                    "organization_id": organization_id,
                }, timeout=600,
            )
        else:
            assert archive is not None
            with archive.open("rb") as stream:
                response = await client.post(
                    "/api/solutions/import-workspace/preview",
                    files={"file": (archive.name, stream, "application/zip")},
                    data=(
                        {"organization_id": organization_id}
                        if organization_id is not None else {}
                    ),
                    timeout=600,
                )
        if response.status_code != 200:
            raise click.ClickException(f"Workspace preview failed: {response.status_code} {response.text}")
        preview = response.json()
        if preview_only:
            if not json_output:
                _print_workspace_import_preview(preview)
            return {"preview": preview}
        if not json_output:
            click.echo("Warning: package cohesion may change in workspace scope; review references and run compatibility checks.")
        selected = _workspace_import_decisions(
            preview, keep_all=keep_all, replace_all=replace_all,
            decisions_path=decisions, json_output=json_output,
        )
        if not json_output:
            for item in preview.get("items", []):
                click.echo(f"{item['classification']:9} {item['kind']:12} {item['name']}")
        queued = await client.post("/api/solutions/import-workspace", json={
            "preview_token": preview["preview_token"], "decisions": selected,
        })
        if queued.status_code != 202:
            raise click.ClickException(f"Workspace import enqueue failed: {queued.status_code} {queued.text}")
        job = await poll_platform_job(
            client, str(queued.json()["job_id"]), label="Workspace import",
            timeout_operation="workspace import",
        )
        return {"preview": preview, "job": job}

    result = asyncio.run(_run())
    if json_output:
        click.echo(json.dumps(result, default=str))
    elif preview_only:
        click.echo("Workspace import preview complete; no changes were queued.")
    else:
        click.echo("Workspace import completed with uncommitted workspace changes; review references and run compatibility checks before committing.")


def handle_solution(args: list[str]) -> int:
    """Dispatch ``bifrost solution ...`` from :func:`bifrost.cli.main`."""
    try:
        solution_group.main(args=args, standalone_mode=False, prog_name="bifrost solution")
        return 0
    except click.exceptions.Exit as exc:
        return exc.exit_code
    except click.exceptions.UsageError as exc:
        exc.show()
        return exc.exit_code
    # ClickException covers UsageError's siblings too (e.g. the ClickException
    # that start_cmd/deploy_cmd/install_cmd raise on a handled error). Without
    # this, standalone_mode=False lets it escape as an uncaught traceback instead
    # of the intended one-line "Error: ..." message.
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1


def handle_deploy(args: list[str]) -> int:
    """Dispatch the top-level ``bifrost deploy`` (alias of ``solution deploy``)."""
    try:
        deploy_cmd.main(args=args, standalone_mode=False, prog_name="bifrost deploy")
        return 0
    except click.exceptions.Exit as exc:
        return exc.exit_code
    except click.exceptions.UsageError as exc:
        exc.show()
        return exc.exit_code
    except click.ClickException as exc:
        exc.show()
        return exc.exit_code
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1


__all__ = ["solution_group", "handle_solution", "handle_deploy"]
