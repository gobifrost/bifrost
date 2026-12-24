"""The cross-scope GitHub connection inventory is reconciled without new grants."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from shared import solution_git_sources as sources
from shared.models import GitAppRepository, SolutionGitSource
from src.routers import github


def _app_connection(*, enabled: bool = True) -> SolutionGitSource:
    return SolutionGitSource(
        id=uuid4(),
        app_name="Solution App",
        app_id=42,
        installation_id=15,
        organization_id=uuid4(),
        enabled=enabled,
        repositories=[GitAppRepository(
            id=7,
            full_name="acme/approved",
            private=True,
            default_branch="main",
        )],
    )


@pytest.mark.asyncio
async def test_cross_scope_inventory_reconciles_only_saved_app_installation_with_live_repositories(monkeypatch):
    connection = _app_connection()
    monkeypatch.setattr(sources, "app_jwt", lambda app: "installation-jwt")
    request = AsyncMock(side_effect=[
        {
            "id": 15,
            "account": {"login": "acme"},
            "repository_selection": "selected",
            "permissions": {"contents": "write"},
            "html_url": "https://github.com/organizations/acme/settings/installations/15",
        },
        {"token": "scoped-installation-token"},
        {"total_count": 1, "repositories": [{"id": 8, "full_name": "acme/new", "private": True, "default_branch": "main"}]},
    ])
    monkeypatch.setattr(sources, "_request", request)

    monkeypatch.setattr(sources, "_inventory_payloads", AsyncMock(return_value={
        connection.id: {"app": {"id": 42}, "enabled": True, "installation_id": 15},
    }))

    access = await sources.reconcile_connection_access(object(), [connection])

    assert access[str(connection.id)].model_dump() == {
        "status": "verified",
        "account": "acme",
        "selection": "selected",
        "contents": "write",
        "settings_url": "https://github.com/organizations/acme/settings/installations/15",
    }
    assert [repo.id for repo in connection.repositories] == [8]
    assert request.await_args_list[0].args == ("GET", "/app/installations/15", "installation-jwt")
    assert request.await_args_list[1].kwargs["data"] == {
        "permissions": {"metadata": "read"},
    }
    assert request.await_args_list[2].args == ("GET", "/installation/repositories", "scoped-installation-token")
    assert request.await_args_list[2].kwargs["params"] == {"page": 1, "per_page": 100}


@pytest.mark.asyncio
async def test_cross_scope_inventory_clears_stale_repositories_on_suspension(monkeypatch):
    connection = _app_connection()
    monkeypatch.setattr(sources, "app_jwt", lambda app: "installation-jwt")
    monkeypatch.setattr(sources, "_request", AsyncMock(return_value={
        "id": 15,
        "account": {"login": "acme"},
        "repository_selection": "all",
        "permissions": {"contents": "read"},
        "suspended_at": "2026-01-01T00:00:00Z",
    }))

    monkeypatch.setattr(sources, "_inventory_payloads", AsyncMock(return_value={
        connection.id: {"app": {"id": 42}, "enabled": True, "installation_id": 15},
    }))

    access = await sources.reconcile_connection_access(object(), [connection])

    assert access[str(connection.id)].model_dump() == {
        "status": "revoked",
        "account": "acme",
        "selection": "all",
        "contents": "read",
        "settings_url": None,
    }
    assert not connection.repositories


@pytest.mark.asyncio
async def test_cross_scope_inventory_marks_failed_live_check_unverified(monkeypatch):
    connection = _app_connection()
    monkeypatch.setattr(sources, "app_jwt", lambda app: "installation-jwt")
    monkeypatch.setattr(sources, "_request", AsyncMock(side_effect=RuntimeError("network unavailable")))
    monkeypatch.setattr(sources, "_inventory_payloads", AsyncMock(return_value={
        connection.id: {"app": {"id": 42}, "enabled": True, "installation_id": 15},
    }))

    access = await sources.reconcile_connection_access(object(), [connection])

    assert access[str(connection.id)].status == "unverified"


@pytest.mark.asyncio
@pytest.mark.parametrize("page", [{}, {"total_count": 1, "repositories": []}])
async def test_cross_scope_inventory_marks_a_malformed_repository_page_unverified(monkeypatch, page):
    connection = _app_connection()
    monkeypatch.setattr(sources, "app_jwt", lambda app: "installation-jwt")
    monkeypatch.setattr(sources, "_inventory_payloads", AsyncMock(return_value={
        connection.id: {"app": {"id": 42}, "enabled": True, "installation_id": 15},
    }))
    monkeypatch.setattr(sources, "_request", AsyncMock(side_effect=[
        {"id": 15, "permissions": {"contents": "read"}},
        {"token": "scoped-installation-token"},
        page,
    ]))

    access = await sources.reconcile_connection_access(object(), [connection])

    assert access[str(connection.id)].status == "unverified"


@pytest.mark.asyncio
async def test_cross_scope_inventory_keeps_an_installation_verified_with_zero_repositories(monkeypatch):
    connection = _app_connection()
    monkeypatch.setattr(sources, "app_jwt", lambda app: "installation-jwt")
    monkeypatch.setattr(sources, "_inventory_payloads", AsyncMock(return_value={
        connection.id: {"app": {"id": 42}, "enabled": True, "installation_id": 15},
    }))
    monkeypatch.setattr(sources, "_request", AsyncMock(side_effect=[
        {"id": 15, "permissions": {"contents": "read"}},
        {"token": "scoped-installation-token"},
        {"total_count": 0, "repositories": []},
    ]))

    access = await sources.reconcile_connection_access(object(), [connection])

    assert access[str(connection.id)].model_dump() == {
        "status": "verified",
        "account": None,
        "selection": None,
        "contents": "read",
        "settings_url": None,
    }


@pytest.mark.asyncio
async def test_all_scopes_endpoint_adds_live_access_to_the_authorized_inventory(monkeypatch):
    connection = _app_connection()
    expected_access = {str(connection.id): {
        "status": "verified",
        "account": "acme",
        "selection": "selected",
        "contents": "read",
        "settings_url": None,
    }}
    monkeypatch.setattr(github, "load_caller", AsyncMock(return_value=SimpleNamespace(is_platform_admin=False)))
    monkeypatch.setattr(github, "permitted_organizations", lambda caller, permission: object())
    monkeypatch.setattr(github, "user_reach", lambda caller: object())
    monkeypatch.setattr(
        sources,
        "list_connections_in_authorized_scopes",
        AsyncMock(return_value=[connection]),
    )
    monkeypatch.setattr(sources, "reconcile_connection_access", AsyncMock(return_value=expected_access))
    db = object()

    result = await github.get_connections(
        user=object(),
        ctx=SimpleNamespace(org_id=uuid4()),
        db=db,
        all_scopes=True,
    )

    assert result.connections == [connection]
    assert {key: value.model_dump() for key, value in result.access.items()} == expected_access
    sources.reconcile_connection_access.assert_awaited_once_with(db, [connection])

@pytest.mark.asyncio
async def test_installation_grant_tracks_github_without_using_stored_repositories(monkeypatch):
    connection = _app_connection()
    payload = {"app": {"id": 42}, "installation_id": 15,
               "repositories": [connection.repositories[0].model_dump()]}
    monkeypatch.setattr(sources, "_inventory_payloads", AsyncMock(return_value={connection.id: payload}))
    monkeypatch.setattr(sources, "app_jwt", lambda app: "jwt")
    install = {"id": 15, "account": {"login": "acme"}, "repository_selection": "all",
               "permissions": {"contents": "read"}}
    repo = {"id": 123, "full_name": "acme/new", "private": True, "default_branch": "main"}
    token = {"token": "metadata"}
    request = AsyncMock(side_effect=[
        install, token, {"total_count": 1, "repositories": [repo]},
        token, {"total_count": 0, "repositories": []},
        install, token, {"total_count": 1, "repositories": []},
        install, token, {"total_count": 0, "repositories": []},
    ])
    monkeypatch.setattr(sources, "_request", request)
    key = str(connection.id)
    result = await sources.reconcile_connection_access(object(), [connection])
    assert result[key].status == "verified"
    assert [r.id for r in connection.repositories] == [123]
    assert request.await_args_list[1].kwargs["data"] == {"permissions": {"metadata": "read"}}
    removed = await sources._repository_for_source(payload, "acme/new")
    assert removed is None
    result = await sources.reconcile_connection_access(object(), [connection])
    assert result[key].status == "unverified" and not connection.repositories
    result = await sources.reconcile_connection_access(object(), [connection])
    assert result[key].status == "verified" and not connection.repositories
    assert payload["repositories"][0]["id"] == 7


@pytest.mark.asyncio
async def test_installation_metadata_paginates_and_rejects_duplicates(monkeypatch):
    monkeypatch.setattr(sources, "app_jwt", lambda app: "jwt")
    monkeypatch.setattr(sources, "REPOSITORY_PAGE_SIZE", 1)
    repo = {"id": 1, "full_name": "acme/first", "private": True, "default_branch": "main"}
    first = {"total_count": 2, "repositories": [repo]}
    last = {"total_count": 2, "repositories": [dict(repo, id=2, full_name="acme/last")]}
    request = AsyncMock(side_effect=[{"token": "t"}, first, last, {"token": "t"}, first, first])
    monkeypatch.setattr(sources, "_request", request)
    payload = {"app": {"id": 42}, "installation_id": 15}
    repositories = await sources._installation_repositories(payload)
    assert [r.id for r in repositories] == [1, 2]
    assert request.await_args_list[2].kwargs["params"] == {"page": 2, "per_page": 1}
    with pytest.raises(HTTPException, match="inconsistent"):
        await sources._installation_repositories(payload)


@pytest.mark.asyncio
async def test_discovery_reports_new_and_lost_accounts_without_granting_access(monkeypatch):
    source = _app_connection()
    lost = source.model_copy(update={"id": uuid4(), "installation_id": 99})
    inventory = [source, lost]
    monkeypatch.setattr(sources, "_inventory_payloads", AsyncMock(return_value={source.id: {"app": {"id": 42}}}))
    monkeypatch.setattr(sources, "app_jwt", lambda app: "jwt")
    pages = AsyncMock(return_value=[{"id": i, "app_id": 42, "account": {"login": f"account-{i}"}} for i in (15, 16, 17)])
    monkeypatch.setattr(sources, "_pages", pages)
    access = {str(source.id): sources.GitHubConnectionAccess(status="verified"),
              str(lost.id): sources.GitHubConnectionAccess(status="unverified")}
    result = await sources.discover_installations(object(), inventory, access)
    pages.assert_awaited_once_with("/app/installations", "jwt", "installations")
    assert [a.id for a in result[str(source.app_id)] or []] == [15, 16, 17]
    assert access[str(lost.id)].status == "revoked"
    assert len(inventory) == 2 and not lost.repositories


@pytest.mark.asyncio
async def test_failed_discovery_does_not_prove_removal(monkeypatch):
    source = _app_connection()
    monkeypatch.setattr(sources, "_inventory_payloads", AsyncMock(return_value={source.id: {"app": {"id": 42}}}))
    monkeypatch.setattr(sources, "app_jwt", lambda app: "jwt")
    monkeypatch.setattr(sources, "_pages", AsyncMock(side_effect=HTTPException(429)))
    access = {str(source.id): sources.GitHubConnectionAccess(status="unverified")}
    result = await sources.discover_installations(object(), [source], access)
    assert result[str(source.app_id)] is None
    assert access[str(source.id)].status == "unverified"
