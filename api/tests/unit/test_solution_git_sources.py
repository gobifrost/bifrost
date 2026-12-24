"""Solution source selection is explicit, scoped, read-only and fail-closed."""
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from shared import solution_git_sources as sources
from src.services.authorization.reach import OrgReach


@pytest.fixture
def connection():
    scope = uuid4()
    row = SimpleNamespace(id=uuid4(), organization_id=scope, category=sources.CATEGORY)
    repository = {"id": 7, "full_name": "acme/private-solution", "default_branch": "main", "private": True}
    payload = {"app": {"id": 42, "name": "Solution App", "private_key": "private-key", "client_secret": "client-secret"},
               "installation_id": 15, "repositories": [repository], "enabled": True, "generation": "generation-1"}
    return row, payload


@pytest.mark.parametrize("url", [
    "https://user:secret@github.com/acme/repo", "http://github.com/acme/repo",
    "https://github.com.evil.test/acme/repo", "https://evil.test/acme/repo",
    "https://github.com/acme/repo?next=evil", "https://github.com/acme/repo#part",
    "https://github.com/acme/../other", "https://github.com/acme/%2e%2e",
    "https://github.com/acme/..", "file:///private/repo", "git@github.com:acme/repo.git",
])
@pytest.mark.asyncio
async def test_invalid_private_source_url_is_rejected_before_credentials(monkeypatch, url):
    load = AsyncMock()
    monkeypatch.setattr(sources, "load_source", load)
    with pytest.raises(HTTPException):
        await sources.resolve_credentials(None, uuid4(), uuid4(), url)
    load.assert_not_awaited()


@pytest.mark.parametrize("url", ["https://github.com/acme/private-solution", "https://github.com/ACME/private-solution.git"])
@pytest.mark.asyncio
async def test_selected_source_uses_exact_allowed_repository_and_read_permission(monkeypatch, connection, url):
    row, payload = connection
    load = AsyncMock(return_value=connection)
    monkeypatch.setattr(sources, "load_source", load)
    current = sources.GitAppRepository.model_validate(payload["repositories"][0])
    payload["repositories"] = []
    monkeypatch.setattr(sources, "_installation_repositories", AsyncMock(return_value=[current]))
    credentials = await sources.resolve_credentials(None, row.id, row.organization_id, url)
    load.assert_awaited_once_with(None, row.id, row.organization_id)
    assert credentials.contents == "read"
    assert credentials.config.app["repository_id"] == 7
    assert credentials.config.app["workflows"] is False
    assert credentials.repo_url == "https://github.com/acme/private-solution"
    assert "private-key" not in repr(credentials.config)


@pytest.mark.asyncio
async def test_removed_repository_cannot_use_a_historical_grant(monkeypatch, connection):
    row, _ = connection
    monkeypatch.setattr(sources, "load_source", AsyncMock(return_value=connection))
    monkeypatch.setattr(sources, "_installation_repositories", AsyncMock(return_value=[]))
    with pytest.raises(HTTPException) as error:
        await sources.resolve_credentials(None, row.id, row.organization_id, "https://github.com/acme/private-solution")
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_changed_connection_fences_existing_credentials(monkeypatch, connection):
    row, payload = connection
    credentials = sources.SolutionGitCredentials(None, row, payload, payload["repositories"][0])
    monkeypatch.setattr(sources, "load_source", AsyncMock(return_value=(row, {**payload, "generation": "generation-2"})))
    with pytest.raises(HTTPException) as error:
        await credentials._current()
    assert error.value.status_code == 409


@pytest.mark.parametrize("state", ["suspended", "permission_removed", "repository_removed", "repository_renamed"])
@pytest.mark.asyncio
async def test_live_installation_and_repository_access_are_verified(monkeypatch, connection, state):
    row, payload = connection
    credentials = sources.SolutionGitCredentials(None, row, payload, payload["repositories"][0])
    credentials.get_token = AsyncMock(return_value="installation-token")
    credentials._current = AsyncMock()
    monkeypatch.setattr(sources, "app_jwt", lambda _: "app-assertion")
    installation = {"permissions": {"contents": "read"}}
    if state == "suspended":
        installation["suspended_at"] = "now"
    if state == "permission_removed":
        installation["permissions"]["contents"] = "none"
    monkeypatch.setattr(sources, "_request", AsyncMock(return_value=installation))
    repos = [] if state == "repository_removed" else [{"id": 7, "full_name": "acme/renamed"}]
    monkeypatch.setattr(sources, "_pages", AsyncMock(return_value=repos))
    with pytest.raises(HTTPException) as error:
        await credentials.verify()
    assert error.value.status_code == 403
    if state in {"suspended", "permission_removed"}:
        credentials.get_token.assert_not_awaited()


@pytest.fixture
def private_transport(monkeypatch):
    credentials = SimpleNamespace(repo_url="https://github.com/acme/private-solution",
        verify=AsyncMock(return_value="secret-installation-token"), _current=AsyncMock())
    monkeypatch.setattr(sources, "resolve_credentials", AsyncMock(return_value=credentials))
    clone = Mock(return_value=SimpleNamespace(close=Mock()))
    monkeypatch.setattr("git.Repo.clone_from", clone)
    return credentials, clone


@pytest.mark.asyncio
async def test_private_clone_keeps_credentials_out_of_urls_and_disables_redirects(private_transport, tmp_path):
    credentials, clone = private_transport
    await sources.clone_authenticated(None, uuid4(), uuid4(), credentials.repo_url, tmp_path, "v1.0.0")
    args, options = clone.call_args
    assert args == (credentials.repo_url, str(tmp_path))
    assert options["branch"] == "v1.0.0"
    env = options["env"]
    encoded = base64.b64encode(b"x-access-token:secret-installation-token").decode()
    assert env["GIT_CONFIG_VALUE_0"] == "Authorization: Basic " + encoded
    assert env["GIT_CONFIG_KEY_2"] == "http.followRedirects"
    assert env["GIT_CONFIG_VALUE_2"] == "false"
    credentials._current.assert_awaited_once()


@pytest.mark.asyncio
async def test_git_failure_does_not_echo_transport_secrets(private_transport, tmp_path):
    credentials, clone = private_transport
    clone.side_effect = RuntimeError("secret-installation-token plus private transport details")
    with pytest.raises(HTTPException) as error:
        await sources.clone_authenticated(None, uuid4(), uuid4(), credentials.repo_url, tmp_path, None)
    assert "secret-installation-token" not in error.value.detail
    assert "private transport details" not in error.value.detail
    assert error.value.__suppress_context__


@pytest.mark.asyncio
async def test_disabled_source_never_starts_a_clone(private_transport, tmp_path):
    credentials, clone = private_transport
    credentials.verify.side_effect = HTTPException(409, "disconnected")
    with pytest.raises(HTTPException):
        await sources.clone_authenticated(None, uuid4(), uuid4(), credentials.repo_url, tmp_path, None)
    clone.assert_not_called()


@pytest.mark.asyncio
async def test_connection_change_during_fetch_is_rejected(private_transport, tmp_path):
    credentials, _ = private_transport
    credentials._current.side_effect = HTTPException(409, "source changed")
    with pytest.raises(HTTPException) as error:
        await sources.clone_authenticated(None, uuid4(), uuid4(), credentials.repo_url, tmp_path, None)
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_public_selection_uses_the_existing_clone_path(monkeypatch, tmp_path):
    public = AsyncMock()
    private = AsyncMock()
    monkeypatch.setattr("src.services.solutions.git_sync.clone_repo_to_dir", public)
    monkeypatch.setattr(sources, "clone_authenticated", private)
    await sources.clone_solution_repository(None, None, None, "https://github.com/acme/public", tmp_path, None)
    public.assert_awaited_once_with("https://github.com/acme/public", tmp_path, ref=None)
    private.assert_not_awaited()


@pytest.mark.asyncio
async def test_selected_private_source_never_falls_back_to_public(monkeypatch, tmp_path):
    public = AsyncMock()
    monkeypatch.setattr("src.services.solutions.git_sync.clone_repo_to_dir", public)
    monkeypatch.setattr(sources, "clone_authenticated", AsyncMock(side_effect=HTTPException(403, "denied")))
    with pytest.raises(HTTPException):
        await sources.clone_solution_repository(AsyncMock(), uuid4(), uuid4(), "https://github.com/acme/private", tmp_path, None)
    public.assert_not_awaited()


@pytest.mark.asyncio
async def test_reference_listing_uses_only_the_selected_connection_and_returns_checkout_values(monkeypatch, connection):
    row, payload = connection
    credentials = SimpleNamespace(verify=AsyncMock(return_value="installation-token"))
    monkeypatch.setattr(sources, "resolve_credentials", AsyncMock(return_value=credentials))

    class GitHubClient:
        def __init__(self, token=None):
            assert token == "installation-token"
        async def list_branches(self, repository):
            assert repository == "acme/private-solution"
            return [{"name": "main", "protected": True, "commit_sha": "a" * 40}]
        async def list_tags(self, repository):
            return [{"name": "v1.2.3"}]
        async def latest_stable_release(self, repository):
            return "v1.2.3"
        async def list_releases(self, repository):
            return [{"name": "Release 1.2.3", "tag_name": "v1.2.3", "prerelease": False, "draft": False}]

    monkeypatch.setattr("src.services.github_api.GitHubAPIClient", GitHubClient)

    result = await sources.list_repository_references(
        object(), row.id, row.organization_id, "https://github.com/acme/private-solution"
    )

    credentials.verify.assert_awaited_once()
    assert result.model_dump() == {
        "repository": "acme/private-solution", "latest_release": "v1.2.3",
        "branches": [{"name": "main", "value": "main", "protected": True, "tag_name": None, "prerelease": None, "draft": None}],
        "tags": [{"name": "v1.2.3", "value": "v1.2.3", "protected": None, "tag_name": None, "prerelease": None, "draft": None}],
        "releases": [{"name": "Release 1.2.3", "value": "v1.2.3", "protected": None, "tag_name": "v1.2.3", "prerelease": False, "draft": False}],
    }


def test_encrypted_source_payload_is_not_an_api_shape(connection):
    row, payload = connection
    result = sources._public(row, payload).model_dump_json()
    assert "private-key" not in result and "client-secret" not in result
    assert "private_key" not in result and "client_secret" not in result


def test_source_public_shape_has_a_safe_name_and_never_implies_workspace_write(connection):
    """Older encrypted rows remain readable after connections become named."""
    row, payload = connection

    result = sources._public(row, payload)

    assert result.name == "Solution App"
    assert result.can_write is False


def test_source_public_shape_exposes_the_github_app_id_only_for_app_sources(connection):
    row, payload = connection

    app_source = sources._public(row, payload)
    pat_source = sources._public(row, {
        "auth_kind": "pat",
        "installation_id": 0,
        "repositories": payload["repositories"],
        "enabled": True,
    })

    assert app_source.app_id == 42
    assert pat_source.app_id is None


@pytest.mark.asyncio
async def test_active_workspace_connection_is_listed_once_and_cannot_be_disabled(monkeypatch, connection):
    row, payload = connection
    scope = row.organization_id
    app = {"connection_source_id": str(row.id)}
    db = AsyncMock()
    result = Mock()
    result.scalars.return_value.all.return_value = [
        row,
        SimpleNamespace(category="github", organization_id=scope),
    ]
    db.execute.side_effect = [result, []]
    monkeypatch.setattr(sources, "_payload", lambda _: payload)
    monkeypatch.setattr(sources, "_workspace_payload", lambda _: {"app": app})
    monkeypatch.setattr(sources, "reconcile_connection_access", AsyncMock())
    inventory = await sources.list_connections(db, scope)
    assert [(item.id, item.workspace_bound) for item in inventory] == [(row.id, True)]

    monkeypatch.setattr(sources, "load_source", AsyncMock(return_value=connection))
    monkeypatch.setattr(sources, "lock_github_config", AsyncMock())
    monkeypatch.setattr(sources, "get_github_config", AsyncMock(return_value=SimpleNamespace(scope=scope, app=app)))
    with pytest.raises(HTTPException, match="Disconnect Workspace Sync") as error:
        await sources.disable_source(db, row.id, scope, "admin")
    assert error.value.status_code == 409
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_all_scope_inventory_intersects_reaches_in_one_query_and_limits_workspace_to_home_scope(
    connection,
):
    row, _ = connection
    restricted_scope = uuid4()
    other_scope = uuid4()
    db = AsyncMock()
    result = Mock()
    result.scalars.return_value.all.return_value = []
    db.execute.return_value = result

    inventory = await sources.list_connections_in_authorized_scopes(
        db,
        OrgReach(organization_ids=frozenset({row.organization_id})),
        OrgReach(organization_ids=frozenset({restricted_scope})),
        other_scope,
    )

    assert inventory == []
    db.execute.assert_awaited_once()
    parameters = [
        item
        for value in db.execute.await_args.args[0].compile().params.values()
        for item in (value if isinstance(value, list) else [value])
    ]
    assert row.organization_id in parameters
    assert restricted_scope in parameters
    assert other_scope in parameters


@pytest.mark.asyncio
async def test_latest_tracking_has_no_branch_fallback(monkeypatch):
    client = Mock(latest_stable_release=AsyncMock(return_value=None))
    monkeypatch.setattr(sources, "github_client_for_repository", AsyncMock(return_value=client))
    with pytest.raises(HTTPException, match="No stable release"):
        await sources.resolve_tracking_ref(AsyncMock(), None, None, "https://github.com/acme/repo", "latest_release", None)
    client.latest_stable_release.return_value = "v1.2"
    assert await sources.resolve_tracking_ref(AsyncMock(), None, None, "https://github.com/acme/repo", "latest_release", None) == "v1.2"


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "ref", "frequency"), [
    ("ref", "v1.0", "hourly"), ("latest_release", "main", "off"), ("branch", "main", "webhook"),
])
async def test_invalid_auto_deploy_choices_are_refused(mode, ref, frequency):
    with pytest.raises(HTTPException) as err:
        await sources.validate_delivery(AsyncMock(), None, None, "https://github.com/acme/repo", mode, ref, frequency, True)
    assert err.value.status_code == 422


@pytest.mark.asyncio
async def test_separate_solution_token_cannot_be_reused_for_other_repositories_or_immediate_updates(monkeypatch, connection):
    row, payload = connection
    payload.update(auth_kind="pat", token="synthetic-fixture", installation_id=0)
    del payload["app"]
    monkeypatch.setattr(sources, "load_source", AsyncMock(return_value=connection))
    repo = payload["repositories"][0]
    verify = AsyncMock(return_value=repo)
    monkeypatch.setattr(sources, "_token_repository", verify)
    args = (AsyncMock(), row.id, row.organization_id)
    url = "https://github.com/acme/private-solution"
    creds = await sources.resolve_credentials(*args, url)
    assert await creds.verify() == "synthetic-fixture"
    assert "synthetic-fixture" not in sources._public(row, payload).model_dump_json()
    await sources.validate_delivery(*args, url, "branch", "main", "daily", True)
    with pytest.raises(HTTPException, match="webhooks"):
        await sources.validate_delivery(*args, url, "branch", "main", "webhook", True)
    with pytest.raises(HTTPException, match="not authorized"):
        await sources.resolve_credentials(*args, "https://github.com/acme/other")
    verify.return_value = {**repo, "id": 99}
    with pytest.raises(HTTPException, match="replaced"):
        await creds.verify()


@pytest.mark.asyncio
async def test_connection_bindings_are_distinct_from_approved_repositories(connection):
    row, payload = connection
    source = sources._public(row, payload)
    binding = dict(id=uuid4(), name="Service Catalog", git_source_id=row.id,
                   git_repo_url="https://github.com/acme/private-solution")
    db = AsyncMock()
    db.execute.return_value = [
        SimpleNamespace(**binding, organization_id=row.organization_id),
        SimpleNamespace(**binding, organization_id=uuid4()),
    ]
    await sources._with_bindings(db, [source])
    assert [(b.id, b.name, b.repository) for b in source.solution_bindings] == [
        (binding["id"], "Service Catalog", "acme/private-solution")
    ]
    assert not source.workspace_bound


@pytest.mark.asyncio
@pytest.mark.parametrize("url,valid", [
    ("https://github.com/settings/installations/15", True),
    ("https://github.com/organizations/acme/settings/installations/15", True),
    ("https://github.com/settings/installations/16", False),
    ("https://other.example/settings/installations/15", False),
    (None, False),
])
async def test_installation_settings_use_the_stored_installation(monkeypatch, connection, url, valid):
    row, payload = connection
    db = AsyncMock()
    db.execute.return_value = Mock()
    db.execute.return_value.scalar_one_or_none.return_value = row
    monkeypatch.setattr(sources, "_payload", lambda _: payload)
    monkeypatch.setattr(sources, "app_jwt", lambda _: "fixture")
    request = AsyncMock(return_value={"id": 15, "html_url": url})
    monkeypatch.setattr(sources, "_request", request)
    lookup = sources.installation_settings_url(db, row.id, row.organization_id, None)
    if valid:
        assert await lookup == url
    else:
        with pytest.raises(HTTPException) as error:
            await lookup
        assert error.value.status_code == 502
    request.assert_awaited_once_with("GET", "/app/installations/15", "fixture")
