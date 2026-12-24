"""Scoped GitHub App connections for Solution reads and reviewed workspace setup."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypeVar
from uuid import UUID, uuid4

from sqlalchemy import and_, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from cryptography.fernet import InvalidToken

from shared.github_git_app import GitAppCredentials, SETUP_TTL, _pages, _request, app_jwt, existing_app, fail
from shared.models import (
    GitAppInstallation,
    GitAppSetupResponse,
    GitAppRepository,
    GitHubConnectionAccess,
    GitHubSolutionBinding,
    SolutionTokenRequest,
    SolutionGitReference,
    SolutionGitReferences,
    SolutionGitSource,
)
from src.core.constants import PROVIDER_ORG_ID
from src.models.orm.config import SystemConfig
from src.services.authorization.reach import OrgReach
from src.services.github_config import GitHubConfig, _get_fernet, get_github_config, lock_github_config

CATEGORY = "github_solution_source"
REPOSITORY_PAGE_SIZE = 100
INVENTORY_CHECK_SECONDS = 10
_Entry = TypeVar("_Entry")


async def _check_inventory(
    entries: Sequence[_Entry], check: Callable[[_Entry], Awaitable[None]], deadline: float,
) -> None:
    """Keep GitHub I/O request-scoped. Callers default unfinished checks to unknown."""
    try:
        async with asyncio.timeout_at(deadline):
            for start in range(0, len(entries), 4):
                if asyncio.get_running_loop().time() >= deadline:
                    return
                await asyncio.gather(*(check(item) for item in entries[start:start + 4]))
    except TimeoutError:
        return


def query_scope(value: str | None, home_scope: UUID | None) -> UUID | None:
    if value is None:
        return home_scope
    if value == "GLOBAL":
        return None
    try:
        return UUID(value)
    except ValueError:
        raise fail("Select a valid organization or Global scope.", 422) from None


async def authorize_source_scope(db: AsyncSession, user, scope: UUID | None) -> None:
    from src.services.solutions.authorization import authorize_scope
    from src.models.orm.organizations import Organization
    await authorize_scope(db, user, scope, "solutions.readwrite")
    if scope is not None and await db.get(Organization, scope) is None:
        raise fail("The source organization does not exist.", 404)


def repository_name(url: str) -> str:
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9_.-]+?)(?:\.git)?/?", url)
    if not match or match[2] in {".", ".."}:
        raise fail("Select a canonical GitHub HTTPS repository URL without credentials, query or fragment.")
    return f"{match[1]}/{match[2]}"


def _payload(row: SystemConfig) -> dict:
    if not row.value_bytes:
        raise fail("The Solution GitHub source needs reconfiguration.", 409)
    try:
        return json.loads(_get_fernet().decrypt(row.value_bytes))
    except (InvalidToken, ValueError, TypeError):
        raise fail("The Solution GitHub source needs reconfiguration.", 409) from None


def _public(row: SystemConfig, payload: dict) -> SolutionGitSource:
    app = payload.get("app", {})
    label = app.get("name") or "Personal Access Token"
    return SolutionGitSource(id=row.id, app_name=label, app_id=app.get("id"),
        auth_kind=payload.get("auth_kind", "app"), webhook_enabled=bool(app.get("webhook_secret")),
        installation_id=payload["installation_id"], organization_id=row.organization_id,
        installation_account=payload.get("installation_account"),
        enabled=payload["enabled"], repositories=payload["repositories"] if payload.get("auth_kind") == "pat" else [],
        name=payload.get("name") or label,
        can_write=bool(payload.get("can_write")),
        workspace_bound=bool(payload.get("workspace_bound")))


def _workspace_payload(row: SystemConfig) -> dict | None:
    """Build admin inventory metadata without making a workspace a Solution source."""
    value = row.value_json or {}
    if value.get("auth_kind") != "app" or not value.get("repo_url") or not value.get("encrypted_app"):
        return None
    try:
        app = json.loads(_get_fernet().decrypt(value["encrypted_app"].encode()))
        full_name = repository_name(value["repo_url"])
        repository = {
            "id": app["repository_id"], "full_name": full_name,
            "private": True, "default_branch": value.get("branch", "main"),
        }
        installation_id = app["installation_id"]
    except (InvalidToken, KeyError, TypeError, ValueError):
        return None
    return {
        "app": app, "installation_id": installation_id, "repositories": [repository],
        "generation": value.get("generation", str(row.id)), "enabled": True,
        "can_write": True, "workspace_bound": True,
        "name": app.get("name") or "Workspace GitHub App",
    }


async def load_source(db: AsyncSession, source_id: UUID, scope: UUID | None, *, allow_disabled: bool = False, for_update: bool = False) -> tuple[SystemConfig, dict]:
    query = select(SystemConfig).where(
        SystemConfig.id == source_id, SystemConfig.category == CATEGORY,
        SystemConfig.organization_id == scope,
    ).execution_options(populate_existing=True)
    row = (await db.execute(query.with_for_update() if for_update else query)).scalar_one_or_none()
    if row is None:
        raise fail("The Solution GitHub source is not available in this scope.", 404)
    payload = _payload(row)
    if not allow_disabled and not payload["enabled"]:
        raise fail("The Solution GitHub source is disconnected. Reconnect it before fetching.", 409)
    return row, payload


async def list_sources(db: AsyncSession, scope: UUID | None) -> list[SolutionGitSource]:
    rows = (await db.execute(select(SystemConfig).where(
        SystemConfig.category == CATEGORY, SystemConfig.organization_id == scope,
    ).order_by(SystemConfig.created_at))).scalars().all()
    sources = [_public(row, _payload(row)) for row in rows]
    await reconcile_connection_access(db, sources)
    return sources


async def list_connections(db: AsyncSession, scope: UUID | None) -> list[SolutionGitSource]:
    """Admin inventory; includes the workspace App only as a non-shareable projection."""
    rows = (await db.execute(select(SystemConfig).where(
        or_(
            SystemConfig.category == CATEGORY,
            and_(SystemConfig.category == "github", SystemConfig.key == "integration"),
        ),
        SystemConfig.organization_id == scope,
    ).order_by(SystemConfig.created_at))).scalars().all()
    sources = await _with_bindings(db, _connection_inventory(rows, scope))
    await reconcile_connection_access(db, sources)
    return sources


def _connection_inventory(
    rows: Sequence[SystemConfig], workspace_scope: UUID | None,
) -> list[SolutionGitSource]:
    """Project queried source rows without exposing Workspace fallback elsewhere."""
    sources: list[SolutionGitSource] = []
    sources_by_id: dict[str, SolutionGitSource] = {}
    workspace_rows: list[tuple[SystemConfig, dict]] = []
    for row in rows:
        if row.category == CATEGORY:
            source = _public(row, _payload(row))
            sources.append(source)
            sources_by_id[str(source.id)] = source
        elif row.organization_id == workspace_scope and (payload := _workspace_payload(row)):
            workspace_rows.append((row, payload))

    for row, payload in workspace_rows:
        bound_id = payload["app"].get("connection_source_id")
        bound_source = sources_by_id.get(bound_id)
        if bound_source is not None:
            bound_source.workspace_bound = True
            if payload.get("repositories"):
                bound_source.workspace_repository = payload["repositories"][0]["full_name"]
        else:
            sources.append(_public(row, payload))
    return sources


async def list_connections_in_authorized_scopes(
    db: AsyncSession,
    permission_reach: OrgReach,
    user_scope_reach: OrgReach,
    workspace_scope: UUID | None,
) -> list[SolutionGitSource]:
    """List named connections within the caller's current reach in one query.

    Workspace App rows remain limited to the active context because their
    fallback credentials are resolved from that scope.
    """
    filters = [or_(
        SystemConfig.category == CATEGORY,
        and_(
            SystemConfig.category == "github",
            SystemConfig.key == "integration",
            SystemConfig.organization_id == workspace_scope,
        ),
    )]
    for reach in (permission_reach, user_scope_reach):
        predicate = reach.where(SystemConfig.organization_id)
        if predicate is not None:
            filters.append(predicate)
    rows = (await db.execute(
        select(SystemConfig).where(*filters).order_by(SystemConfig.created_at)
    )).scalars().all()

    return await _with_bindings(db, _connection_inventory(rows, workspace_scope))


async def _inventory_payloads(
    db: AsyncSession, inventory: Sequence[SolutionGitSource],
) -> dict[UUID, dict]:
    """Load credentials only for the already-authorized inventory rows."""
    source_ids = [
        source.id for source in inventory
        if source.enabled and source.auth_kind == "app"
    ]
    if not source_ids:
        return {}
    rows = (await db.execute(select(SystemConfig).where(
        SystemConfig.id.in_(source_ids),
        or_(
            SystemConfig.category == CATEGORY,
            and_(SystemConfig.category == "github", SystemConfig.key == "integration"),
        ),
    ))).scalars().all()
    payloads: dict[UUID, dict] = {}
    for row in rows:
        payload = _workspace_payload(row) if row.category == "github" else _payload(row)
        if payload is not None:
            payloads[row.id] = payload
    return payloads


def _live_installation_fields(
    installation: dict, installation_id: int,
) -> tuple[str | None, Literal["all", "selected"] | None, Literal["read", "write"] | None, str | None]:
    """Accept only an exact installation response and safe public fields."""
    if installation.get("id") != installation_id:
        raise ValueError("GitHub returned a different installation")
    account = installation.get("account")
    account_name = account.get("login") if isinstance(account, dict) else None
    if not isinstance(account_name, str):
        account_name = None
    selection = installation.get("repository_selection")
    if selection not in {"all", "selected", None}:
        raise ValueError("GitHub returned an invalid repository selection")
    contents = installation.get("permissions", {}).get("contents")
    if contents not in {"read", "write", "none", None}:
        raise ValueError("GitHub returned an invalid contents permission")
    settings_url = installation.get("html_url")
    if not isinstance(settings_url, str) or not re.fullmatch(
        rf"https://github[.]com/(?:organizations/[a-zA-Z0-9_-]+/)?settings/installations/{installation_id}",
        settings_url,
    ):
        settings_url = None
    return account_name, selection, contents if contents in {"read", "write"} else None, settings_url


async def _reconcile_app_connection(
    source: SolutionGitSource, payload: dict,
) -> GitHubConnectionAccess:
    """Check the saved installation and retrieve its current GitHub grant."""
    app = payload.get("app")
    if not isinstance(app, dict) or payload.get("installation_id") != source.installation_id:
        raise ValueError("saved App connection does not match its inventory entry")
    installation = await _request(
        "GET", f"/app/installations/{source.installation_id}", app_jwt(app)
    )
    if installation.get("app_id", app["id"]) != app["id"]:
        raise ValueError("Unexpected installation owner")
    account, selection, contents, settings_url = _live_installation_fields(
        installation, source.installation_id,
    )
    access = GitHubConnectionAccess(
        status="verified",
        account=account,
        selection=selection,
        contents=contents,
        settings_url=settings_url,
    )
    if installation.get("suspended_at") or installation.get("permissions", {}).get("contents") == "none":
        access.status = "revoked"
        return access
    if contents is None:
        raise ValueError("GitHub did not confirm Contents access")

    source.repositories = await _installation_repositories(payload)
    return access


async def _installation_repositories(payload: dict) -> list[GitAppRepository]:
    """List only the current installation's metadata. Content tokens stay repo-specific."""
    installation_id = payload["installation_id"]
    result = await _request(
        "POST", f"/app/installations/{installation_id}/access_tokens", app_jwt(payload["app"]),
        data={"permissions": {"metadata": "read"}},
    )
    token = result.get("token")
    if not isinstance(token, str) or not token:
        raise fail("GitHub did not confirm repository access.", 502)
    repositories: list[GitAppRepository] = []
    seen: set[int] = set()
    total = None
    while True:
        page = await _request("GET", "/installation/repositories", token,
                              params={"page": len(repositories) // REPOSITORY_PAGE_SIZE + 1,
                                      "per_page": REPOSITORY_PAGE_SIZE})
        items = page.get("repositories")
        count = page.get("total_count")
        if (type(count) is not int or count < 0 or (total is not None and count != total)
                or not isinstance(items, list) or len(items) != min(REPOSITORY_PAGE_SIZE, count - len(repositories))):
            raise fail("GitHub returned incomplete repository access.", 502)
        total = count
        for raw in items:
            repo = GitAppRepository.model_validate(raw)
            if repo.id in seen or repo.id <= 0:
                raise fail("GitHub returned inconsistent repository access.", 502)
            seen.add(repo.id)
            repositories.append(repo)
        if len(repositories) == total:
            return repositories


async def _repository_for_source(payload: dict, name: str) -> dict | None:
    if payload.get("auth_kind", "app") == "app":
        repos = await _installation_repositories(payload)
        return next((r.model_dump() for r in repos if r.full_name.casefold() == name.casefold()), None)
    return next((item for item in payload["repositories"] if item["full_name"].casefold() == name.casefold()), None)


async def verify_installation_repository(
    app: dict, installation_id: int, repository_id: int, name: str,
) -> None:
    """Check one signed delivery against the current grant without listing unrelated repositories."""
    result = await _request(
        "POST", f"/app/installations/{installation_id}/access_tokens", app_jwt(app),
        data={"repository_ids": [repository_id], "permissions": {"metadata": "read"}},
    )
    token = result.get("token")
    if not isinstance(token, str) or not token:
        raise fail("GitHub did not confirm repository access.", 502)
    page = await _request("GET", "/installation/repositories", token, params={"page": 1, "per_page": 1})
    items = page.get("repositories")
    if (page.get("total_count") != 1 or not isinstance(items, list) or len(items) != 1
            or not isinstance(items[0], dict) or items[0].get("id") != repository_id
            or not isinstance(items[0].get("full_name"), str) or items[0]["full_name"].casefold() != name.casefold()):
        raise fail("Repository is unavailable to this installation.", 403)


async def discover_installations(
    db: AsyncSession, inventory: list[SolutionGitSource],
    access: dict[str, GitHubConnectionAccess], updated_by: str,
) -> dict[str, list[GitAppInstallation] | None]:
    """Reconcile an administrator’s inventory. Only Provider registrations own App-wide access."""
    groups: dict[int, list[SolutionGitSource]] = {}
    for source in inventory:
        if (source.auth_kind == "app" and source.enabled and source.app_id
                and source.organization_id == PROVIDER_ORG_ID
                and not (source.workspace_bound and not source.workspace_repository)):
            groups.setdefault(source.app_id, []).append(source)
    # An App shared across scopes has no unambiguous owner for new installations.
    for item in inventory:
        if item.app_id and item.organization_id != PROVIDER_ORG_ID:
            groups.pop(item.app_id, None)
    result: dict[str, list[GitAppInstallation] | None] = {}
    representatives = [
        next((s for s in group if access[str(s.id)].status == "verified"), group[0])
        for group in groups.values()
    ]
    payloads = await _inventory_payloads(db, representatives)

    async def check(source: SolutionGitSource) -> None:
        assert source.app_id is not None
        group = groups[source.app_id]
        try:
            app = payloads[source.id]["app"]
            if app["id"] != source.app_id:
                raise ValueError("Unexpected GitHub App")
            entries = await _pages("/app/installations", app_jwt(app), "installations")
            live: dict[int, GitAppInstallation] = {}
            for entry in entries:
                if entry["app_id"] != source.app_id or entry["id"] in live or type(entry["id"]) is not int or entry["id"] <= 0:
                    raise ValueError("Inconsistent installation list")
                login = entry["account"]["login"]
                if not isinstance(login, str) or not login:
                    raise ValueError("Missing GitHub account")
                if not entry.get("suspended_at"):
                    live[entry["id"]] = GitAppInstallation(id=entry["id"], account=login)
            if any(access[str(s.id)].status == "verified" and s.installation_id not in live for s in group):
                raise ValueError("GitHub returned conflicting installation data")
        except Exception:
            result[str(source.app_id)] = None
            return
        result[str(source.app_id)] = list(live.values())
        slug = app.get("slug")
        if isinstance(slug, str) and re.fullmatch(r"[A-Za-z0-9_-]+", slug):
            for item in group:
                item.installation_slug = slug
        for item in group:
            key = str(item.id)
            if item.installation_id not in live:
                access[key] = GitHubConnectionAccess(status="revoked")
                item.repositories = []

    deadline = asyncio.get_running_loop().time() + INVENTORY_CHECK_SECONDS
    result.update({str(source.app_id): None for source in representatives})
    await _check_inventory(representatives, check, deadline)
    for source in representatives:
        live = result.get(str(source.app_id))
        if not live:
            continue
        siblings = [item for item in inventory if item.app_id == source.app_id]
        payload = payloads[source.id]
        existing = {item.installation_id for item in siblings}
        missing = [item for item in live if item.id not in existing]
        if not missing:
            continue
        # Confirm repository access before caching a stable ID for Solution references.
        # Never inherit Workspace eligibility, bindings or user OAuth credentials.
        app = payload["app"]
        verified: list[tuple[GitAppInstallation, list[GitAppRepository], GitHubConnectionAccess]] = []

        async def verify(item: GitAppInstallation) -> None:
            candidate = source.model_copy(update={"installation_id": item.id, "repositories": []})
            try:
                state = await _reconcile_app_connection(candidate, {"app": app, "installation_id": item.id})
            except Exception:
                return
            if state.status == "verified" and state.account == item.account:
                verified.append((item, candidate.repositories, state))

        await _check_inventory(missing, verify, deadline)
        if not verified:
            continue
        # Recheck the registration under lock after network I/O. A concurrent
        # disconnect or credential replacement must win over this snapshot.
        row, current = await load_source(db, source.id, PROVIDER_ORG_ID, for_update=True)
        if current["app"] != app or current["generation"] != payload["generation"]:
            raise fail("The GitHub connection changed while checking access.", 409)
        for item, repositories, state in sorted(verified, key=lambda entry: entry[0].id):
            saved = await save_installation_source(db, {
                "app": app, "installation_id": item.id, "connection_name": item.account,
                "installations": [item.model_dump()],
            }, row.organization_id, updated_by)
            saved.installation_slug = source.installation_slug
            saved.repositories = repositories
            access[str(saved.id)] = state
            inventory.append(saved)
        await db.commit()
    return result


async def reconcile_connection_access(
    db: AsyncSession, inventory: Sequence[SolutionGitSource],
) -> dict[str, GitHubConnectionAccess]:
    """Reconcile each enabled installation without writing to stored connections."""
    payloads = await _inventory_payloads(db, inventory)
    access: dict[str, GitHubConnectionAccess] = {}

    async def check(source: SolutionGitSource) -> None:
        try:
            access[str(source.id)] = await _reconcile_app_connection(source, payloads[source.id])
        except Exception:
            # A failed provider check never confirms revocation.
            return

    # No database work runs concurrently. Keep provider fan-out bounded per request.
    enabled = [source for source in inventory if source.enabled and source.auth_kind == "app"]
    for source in enabled:
        source.repositories = []
        access[str(source.id)] = GitHubConnectionAccess(status="unverified")
    await _check_inventory(enabled, check, asyncio.get_running_loop().time() + INVENTORY_CHECK_SECONDS)
    return access


async def _with_bindings(db: AsyncSession, inventory: list[SolutionGitSource]) -> list[SolutionGitSource]:
    """Only include bindings in the source's own already-authorized scope."""
    from src.models.orm.solutions import Solution

    sources = {item.id: item for item in inventory}
    if sources:
        rows = await db.execute(select(
            Solution.id, Solution.name, Solution.git_source_id, Solution.organization_id, Solution.git_repo_url,
        ).where(Solution.git_source_id.in_(sources.keys()), Solution.git_connected.is_(True)).order_by(Solution.name))
        for solution in rows:
            source = sources[solution.git_source_id]
            if solution.organization_id == source.organization_id and solution.git_repo_url:
                source.solution_bindings.append(GitHubSolutionBinding(
                    id=solution.id, name=solution.name, repository=repository_name(solution.git_repo_url),
                ))
    return inventory


async def save_verified_source(db: AsyncSession, setup: dict, scope: UUID | None, updated_by: str) -> SolutionGitSource:
    """Save only the repository selected through the user-bound App setup."""
    if setup.get("purpose") != "solution" or setup["stage"] != "ready":
        raise fail("Verify a Solution repository before saving a source.", 409)
    repository_name("https://github.com/" + setup["repository"]["full_name"])
    return await _save_app_source(db, setup, scope, updated_by, repository=setup["repository"])


async def save_installation_source(db: AsyncSession, setup: dict, scope: UUID | None, updated_by: str) -> SolutionGitSource:
    """The installation owns its repository grant. Never persist a live repository snapshot."""
    return await _save_app_source(db, setup, scope, updated_by, repository=None)


async def _save_app_source(
    db: AsyncSession, setup: dict, scope: UUID | None, updated_by: str, *, repository: dict | None,
) -> SolutionGitSource:
    key = f"{setup['app']['id']}:{setup['installation_id']}"
    lock_id = int.from_bytes(hashlib.sha256(f"solution-github:{scope}:{key}".encode()).digest()[:8], signed=True)
    await db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": lock_id})
    row = (await db.execute(select(SystemConfig).where(
        SystemConfig.category == CATEGORY, SystemConfig.key == key, SystemConfig.organization_id == scope,
    ).execution_options(populate_existing=True))).scalar_one_or_none()
    if row is None:
        row = SystemConfig(id=uuid4(), category=CATEGORY, key=key, organization_id=scope, created_by=updated_by)
        db.add(row)
        existing_payload = {}
    else:
        existing_payload = _payload(row)
        if repository is None and setup.get("reuse_installation_id") != setup["installation_id"]:
            if existing_payload.get("enabled"):
                return _public(row, existing_payload)
            raise fail("This installation is already saved here. Manage the existing connection instead.", 409)
    account = next((item["account"] for item in setup.get("installations", [])
                    if item["id"] == setup["installation_id"]), existing_payload.get("installation_account"))
    app = dict(setup["app"])
    # Adding another repository can reuse an older registration snapshot.
    if secret := existing_payload.get("app", {}).get("webhook_secret"):
        app["webhook_secret"] = secret
    payload = {"app": app, "installation_id": setup["installation_id"], "installation_account": account,
               "repositories": [], "generation": str(uuid4()), "enabled": True,
               "name": existing_payload.get("name") or setup.get("connection_name") or setup["app"]["name"],
               "can_write": bool(existing_payload.get("can_write")) or bool(setup.get("allow_workspace_write")),
               "workflows": bool(existing_payload.get("workflows")) or bool(setup.get("allow_workspace_write") and setup.get("workflows"))}
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    row.value_json = None
    row.updated_by = updated_by
    await db.flush()
    return _public(row, payload)


async def disable_source(db: AsyncSession, source_id: UUID, scope: UUID | None, updated_by: str) -> None:
    row, payload = await load_source(db, source_id, scope, allow_disabled=True)
    await lock_github_config(db, scope)
    current = await get_github_config(db, scope)
    if current and current.scope == scope and current.app.get("connection_source_id") == str(source_id):
        raise fail("Disconnect Workspace Sync before disabling its GitHub connection.", 409)
    payload.update(enabled=False, generation=str(uuid4()))
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    row.updated_by = updated_by
    await db.commit()


async def remove_source(db: AsyncSession, source_id: UUID, scope: UUID | None) -> None:
    """Delete a disconnected source and the App credentials it stores."""
    row, payload = await load_source(db, source_id, scope, allow_disabled=True)
    if payload["enabled"]:
        raise fail("Disconnect this source before removing it.", 409)
    await db.delete(row)
    await db.commit()


async def rename_source(db: AsyncSession, source_id: UUID, scope: UUID | None, name: str, updated_by: str) -> SolutionGitSource:
    row, payload = await load_source(db, source_id, scope, allow_disabled=True)
    if not name.strip():
        raise fail("Enter a connection name.")
    payload["name"] = name.strip()
    payload["generation"] = str(uuid4())
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    row.updated_by = updated_by
    await db.commit()
    return _public(row, payload)


async def workspace_setup_from_source(
    db: AsyncSession,
    source_id: UUID,
    scope: UUID | None,
    repository_input: str,
    user_id: str,
) -> GitAppSetupResponse:
    """Create one ready Workspace setup from an explicit write-enabled App source."""
    repository_url = repository_input if repository_input.startswith("https://") else f"https://github.com/{repository_input}"
    name = repository_name(repository_url)
    row, payload = await load_source(db, source_id, scope)
    if not payload.get("can_write"):
        raise fail("This GitHub connection was not approved for Workspace write access.", 409)
    repository = await _repository_for_source(payload, name)
    if repository is None:
        raise fail("This repository is not authorized by the selected GitHub connection.", 403)

    current = await get_github_config(db, scope)
    if current and current.repo_url:
        raise fail("Workspace Sync is already connected. Disconnect it before binding a saved GitHub connection.", 409)

    credentials = SolutionGitCredentials(db, row, payload, repository, contents="write")
    installation = await _request(
        "GET", f"/app/installations/{payload['installation_id']}", app_jwt(payload["app"])
    )
    if installation.get("suspended_at") or installation.get("permissions", {}).get("contents") != "write":
        raise fail("The GitHub installation no longer grants Contents write access.", 403)
    await credentials.get_token()

    from shared.github_git_app import _save

    setup_id = uuid4()
    setup = {
        "app": copy.deepcopy(payload["app"]), "purpose": "workspace", "stage": "ready",
        "allow_workspace_write": True, "workflows": bool(payload.get("workflows")),
        "expires_at": (datetime.now(timezone.utc) + SETUP_TTL).isoformat(),
        "prior_generation": current.generation if current else None,
        "installation_id": payload["installation_id"], "repository": repository,
        "connection_source_id": str(source_id), "connection_source_scope": str(scope) if scope else None,
        "connection_source_generation": payload["generation"],
    }
    setup["app"]["connection_source_id"] = str(source_id)
    setup_row = SystemConfig(
        category="github_setup", key=str(setup_id), organization_id=scope, created_by=user_id,
    )
    db.add(setup_row)
    await _save(db, setup_row, setup)
    return GitAppSetupResponse(
        purpose="workspace", setup_id=setup_id, stage="ready", expires_at=setup["expires_at"],
        app_name=payload["app"].get("name"), installations=[], repositories=[repository],
    )


async def installation_settings_url(
    db: AsyncSession, source_id: UUID, scope: UUID | None, home: UUID | None,
) -> str:
    """Resolve the exact installation on demand, including legacy workspace rows."""
    categories = [CATEGORY]
    if scope == home:
        categories.append("github")
    row = (await db.execute(select(SystemConfig).where(
        SystemConfig.id == source_id, SystemConfig.organization_id == scope,
        SystemConfig.category.in_(categories),
    ))).scalar_one_or_none()
    if row is None or (row.category == "github" and row.key != "integration"):
        raise fail("GitHub connection not found.", 404)
    payload = _workspace_payload(row) if row.category == "github" else _payload(row)
    if not payload or not payload.get("enabled") or payload.get("auth_kind") == "pat":
        raise fail("Select a connected GitHub App installation.", 409)
    installation_id = payload["installation_id"]
    installation = await _request("GET", f"/app/installations/{installation_id}", app_jwt(payload["app"]))
    url = installation.get("html_url")
    if (installation.get("id") != installation_id or not isinstance(url, str)
            or not re.fullmatch(rf"https://github[.]com/(?:organizations/[a-zA-Z0-9_-]+/)?settings/installations/{installation_id}", url)):
        raise fail("GitHub did not return a valid settings link for this installation.", 502)
    return url


async def reuse_app(db: AsyncSession, source_id: UUID | None, user_id: str, scope: UUID | None, target_scope: UUID | None) -> GitAppSetupResponse:
    if source_id:
        _, payload = await load_source(db, source_id, target_scope, allow_disabled=True)
        if payload.get("auth_kind") == "pat":
            raise fail("Select a GitHub App connection to manage repositories.", 409)
        app = payload["app"]
        installation_id = payload["installation_id"]
        allow_workspace_write = bool(payload.get("can_write")) and target_scope == scope
    else:
        config = await get_github_config(db, scope)
        if config is None or config.scope != scope or config.auth_kind != "app":
            raise fail("No workspace App is configured in this scope.", 409)
        app = config.app
        installation_id = app["installation_id"]
        allow_workspace_write = target_scope == scope
    # Reuse registration credentials, then require fresh GitHub user consent
    # and repository selection. Never reuse the workspace repository binding.
    return await existing_app(db, {key: value for key, value in copy.deepcopy(app).items()
                                  if key in {"id", "client_id", "private_key", "client_secret", "webhook_secret"}}, user_id, scope,
                              purpose="solution", source_scope=target_scope,
                              reuse_installation_id=installation_id,
                              allow_workspace_write=allow_workspace_write)


class SolutionGitCredentials(GitAppCredentials):
    def __init__(self, db: AsyncSession, row: SystemConfig, payload: dict, repository: dict, *, contents: str = "read"):
        self.source_id = row.id
        self.source_generation = payload["generation"]
        self.repository = repository
        self.repo_url = "https://github.com/" + repository_name("https://github.com/" + repository["full_name"])
        config = GitHubConfig(repo_url=self.repo_url, token=None, branch=repository["default_branch"],
            auth_kind="app", status="connected", generation=f"solution:{row.id}:{self.source_generation}", scope=row.organization_id,
            app={**payload["app"], "installation_id": payload["installation_id"], "repository_id": repository["id"],
                 "workflows": bool(payload.get("workflows"))})
        super().__init__(db, config, contents=contents)

    async def _current(self) -> None:
        _, payload = await load_source(self.db, self.source_id, self.config.scope)
        if payload["generation"] != self.source_generation:
            raise fail("The Solution GitHub source changed. Preview it again before fetching.", 409)

    async def verify(self) -> str:
        installation = await _request("GET", f"/app/installations/{self.config.app['installation_id']}", app_jwt(self.config.app))
        if installation.get("suspended_at") or installation.get("permissions", {}).get("contents") not in {"read", "write"}:
            raise fail("The Solution GitHub installation no longer grants Contents read access.", 403)
        token = await self.get_token()
        repos = await _pages("/installation/repositories", token, "repositories")
        if not any(repo.get("id") == self.repository["id"] and repo.get("full_name", "").casefold() == self.repository["full_name"].casefold() for repo in repos):
            raise fail("The Solution repository is no longer available to this installation.", 403)
        await self._current()
        return token


class SolutionTokenCredentials:
    """A dedicated Solution PAT, bound to one verified repository in one scope."""

    def __init__(self, db: AsyncSession, row: SystemConfig, payload: dict, repository: dict):
        self.db, self.row, self.repository = db, row, repository
        self.generation = payload["generation"]
        self.repo_url = "https://github.com/" + repository_name("https://github.com/" + repository["full_name"])

    async def _current(self) -> dict:
        _, payload = await load_source(self.db, self.row.id, self.row.organization_id)
        if payload["generation"] != self.generation:
            raise fail("The connection changed. Preview the repository again.", 409)
        return payload

    async def verify(self) -> str:
        token = (await self._current())["token"]
        repo = await _token_repository(token, self.repository["full_name"])
        if repo["id"] != self.repository["id"]:
            raise fail("The selected repository was replaced. Reconnect it before fetching.", 403)
        return token


async def _token_repository(token: str, name: str) -> dict:
    from src.services.github_api import GitHubAPIClient, GitHubAPIError
    try:
        repo = await GitHubAPIClient(token).repository_metadata(name)
    except GitHubAPIError:
        raise fail("Check the repository name and the token's repository access.", 403) from None
    if repo["full_name"].casefold() != name.casefold():
        raise fail("Select the repository using its current owner and name.", 403)
    return {key: repo[key] for key in ("id", "full_name", "private", "default_branch")}


async def save_token_source(db: AsyncSession, body: SolutionTokenRequest, scope: UUID | None, updated_by: str) -> SolutionGitSource:
    name = repository_name("https://github.com/" + body.repository.strip().removeprefix("https://github.com/"))
    token = body.token.get_secret_value().strip()
    if not token or not body.name.strip():
        raise fail("Enter a connection name and personal access token.", 422)
    repo = await _token_repository(token, name)
    row = SystemConfig(id=uuid4(), category=CATEGORY, key=f"pat:{uuid4()}", organization_id=scope, created_by=updated_by)
    payload = {"auth_kind": "pat", "token": token, "installation_id": 0, "name": body.name.strip(),
               "repositories": [repo], "enabled": True, "generation": str(uuid4())}
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    db.add(row)
    await db.commit()
    return _public(row, payload)


async def resolve_credentials(db: AsyncSession, source_id: UUID, scope: UUID | None, repo_url: str) -> SolutionGitCredentials | SolutionTokenCredentials:
    name = repository_name(repo_url)
    row, payload = await load_source(db, source_id, scope)
    repository = await _repository_for_source(payload, name)
    if repository is None:
        raise fail("This repository is not authorized by the selected Solution source.", 403)
    if payload.get("auth_kind") == "pat":
        return SolutionTokenCredentials(db, row, payload, repository)
    return SolutionGitCredentials(db, row, payload, repository)


async def list_repository_references(
    db: AsyncSession | None,
    source_id: UUID | None,
    scope: UUID | None,
    repo_url: str,
) -> SolutionGitReferences:
    """List checkoutable Solution refs through exactly the selected access path."""
    from src.services.github_api import GitHubAPIError

    repository = repository_name(repo_url)
    try:
        client = await github_client_for_repository(db, source_id, scope, repo_url)
        branches, tags, releases, latest = await asyncio.gather(
            client.list_branches(repository), client.list_tags(repository), client.list_releases(repository),
            client.latest_stable_release(repository),
        )
    except GitHubAPIError as exc:
        raise fail("GitHub could not list Solution references for this repository.", 502) from exc
    return SolutionGitReferences(
        repository=repository, latest_release=latest,
        branches=[SolutionGitReference(name=item["name"], value=item["name"], protected=item["protected"]) for item in branches],
        tags=[SolutionGitReference(name=item["name"], value=item["name"]) for item in tags],
        releases=[SolutionGitReference(name=item["name"], value=item["tag_name"], tag_name=item["tag_name"],
                                       prerelease=item["prerelease"], draft=item["draft"]) for item in releases],
    )


async def clone_authenticated(db: AsyncSession, source_id: UUID, scope: UUID | None, repo_url: str, dest: Path, ref: str | None) -> None:
    from git import Repo
    from src.services.github_sync import _git_auth_env

    credentials = await resolve_credentials(db, source_id, scope, repo_url)
    token = await credentials.verify()
    env = {**_git_auth_env(token), "GIT_CONFIG_COUNT": "3",
           "GIT_CONFIG_KEY_2": "http.followRedirects", "GIT_CONFIG_VALUE_2": "false"}
    try:
        if ref is None:
            repo = await asyncio.to_thread(Repo.clone_from, credentials.repo_url, str(dest), depth=1, env=env)
        else:
            repo = await asyncio.to_thread(Repo.clone_from, credentials.repo_url, str(dest), depth=1, branch=ref, env=env)
        repo.close()
    except Exception:
        # Git exceptions can include transport details. Report no credential or
        # provider output to the API, job error, or structured logs.
        raise fail("Could not fetch the private Solution repository. Check App access and the selected ref.", 422) from None
    await credentials._current()


async def clone_solution_repository(db: AsyncSession | None, source_id: UUID | None, scope: UUID | None, repo_url: str, dest: Path, ref: str | None) -> None:
    """Explicit public or App-authenticated source selection, with no fallback."""
    if source_id is not None:
        if db is None:
            raise fail("An authenticated database scope is required for the selected GitHub source.", 409)
        await clone_authenticated(db, source_id, scope, repo_url, dest, ref)
    else:
        from src.services.solutions.git_sync import clone_repo_to_dir
        await clone_repo_to_dir(repo_url, dest, ref=ref)


async def github_client_for_repository(db: AsyncSession | None, source_id: UUID | None, scope: UUID | None, repo_url: str):
    from src.services.github_api import GitHubAPIClient

    repository_name(repo_url)
    if source_id is None:
        return GitHubAPIClient()
    if db is None:
        raise fail("An authenticated database scope is required for this connection.", 409)
    credentials = await resolve_credentials(db, source_id, scope, repo_url)
    return GitHubAPIClient(await credentials.verify())


async def resolve_tracking_ref(db: AsyncSession, source_id: UUID | None, scope: UUID | None, repo_url: str,
                               tracking: str, ref: str | None) -> str | None:
    if tracking != "latest_release":
        return ref
    from src.services.github_api import GitHubAPIError

    client = await github_client_for_repository(db, source_id, scope, repo_url)
    try:
        tag = await client.latest_stable_release(repository_name(repo_url))
    except GitHubAPIError:
        raise fail("Could not check the latest stable GitHub release.", 502) from None
    if not tag:
        raise fail("No stable release is available. Publish a stable release or choose a branch.", 422)
    return tag


def verify_checkout(work: Path, tracking: str, ref: str | None) -> str | None:
    """Git clone --branch prefers a branch over a same-named tag. Fail closed."""
    if tracking == "ref":
        return None
    from git import Repo
    with Repo(work) as repo:
        if tracking == "latest_release":
            if not ref or not repo.head.is_detached or repo.commit("refs/tags/" + ref) != repo.head.commit:
                raise fail("The release tag did not resolve to a unique checkout. Check for a matching branch name.", 409)
        elif repo.head.is_detached or (ref and repo.active_branch.name != ref):
            raise fail("Select an existing branch to track commits.", 422)
        return repo.head.commit.hexsha


async def validate_delivery(db: AsyncSession, source_id: UUID | None, scope: UUID | None, url: str | None,
                            tracking: str, ref: str | None, frequency: str, connected: bool) -> None:
    if tracking == "latest_release" and ref:
        raise fail("Latest Stable Release cannot be combined with a branch or tag.", 422)
    if frequency == "off" and tracking == "ref":
        return
    if not connected or not url:
        raise fail("Connect a GitHub repository before enabling updates.", 422)
    repository_name(url)
    if frequency != "off" and tracking == "ref":
        raise fail("Choose a branch or Latest Stable Release for automatic deployments.", 422)
    if frequency == "webhook":
        if source_id is not None:
            _, payload = await load_source(db, source_id, scope)
            if payload.get("app", {}).get("webhook_secret"):
                return
        raise fail("Immediate deployments require a GitHub App with webhooks enabled.", 422)
