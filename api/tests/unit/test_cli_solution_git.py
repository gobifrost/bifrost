"""CLI-only managed Solution Git lifecycle contracts."""

from __future__ import annotations

from unittest import mock

from click.testing import CliRunner

from bifrost.commands.solution import solution_group

SOLUTION_ID = "11111111-1111-1111-1111-111111111111"


class _Response:
    def __init__(self, body: dict, status_code: int = 200):
        self.status_code = status_code
        self.text = str(body)
        self._body = body

    def json(self) -> dict:
        return self._body


def _client(calls: list[tuple[str, str, dict | None]]) -> mock.AsyncMock:
    client = mock.AsyncMock()

    async def get(path: str, **_kwargs):
        calls.append(("get", path, None))
        return _Response({"solutions": [{"id": SOLUTION_ID, "slug": "support"}]})

    async def post(path: str, json: dict | None = None, **_kwargs):
        calls.append(("post", path, json))
        if path == "/api/solutions/install/from-repo":
            return _Response({"deploy_job_id": "deploy-1"}, 202)
        return _Response({"solution_id": SOLUTION_ID, "status": "synced"}, 202)

    async def patch(path: str, json: dict | None = None, **_kwargs):
        calls.append(("patch", path, json))
        return _Response({"id": SOLUTION_ID, **(json or {})})

    client.get = get
    client.post = post
    client.patch = patch
    return client


def _invoke(monkeypatch, args: list[str], calls: list[tuple[str, str, dict | None]]):
    client = _client(calls)
    monkeypatch.setattr(
        "bifrost.client.BifrostClient.get_instance", lambda **_: client
    )
    monkeypatch.setattr(
        "bifrost.commands.solution._poll_deploy_job",
        mock.AsyncMock(return_value=0),
    )
    return CliRunner().invoke(solution_group, args)


def test_install_repo_posts_existing_endpoint(monkeypatch) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    result = _invoke(
        monkeypatch,
        ["install-repo", "https://example.test/repo.git", "--ref", "main"],
        calls,
    )

    assert result.exit_code == 0, result.output
    assert calls == [
        ("post", "/api/solutions/install/from-repo", {
            "repo_url": "https://example.test/repo.git",
            "repo_subpath": None,
            "git_ref": "main",
            "git_tracking": "ref",
            "git_auto_deploy": "off",
        }),
    ]


def test_solution_git_connect_patches_one_writer_fields(monkeypatch) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    result = _invoke(
        monkeypatch,
        ["git", "connect", "support", "https://example.test/repo.git", "--ref", "main"],
        calls,
    )

    assert result.exit_code == 0, result.output
    assert calls[-1] == (
        "patch", f"/api/solutions/{SOLUTION_ID}", {
            "git_connected": True,
            "git_source_id": None,
            "git_repo_url": "https://example.test/repo.git",
            "repo_subpath": None,
            "git_ref": "main",
            "git_tracking": "ref",
            "git_auto_deploy": "off",
        },
    )


def test_solution_sync_calls_update_endpoint_without_fake_poll(monkeypatch) -> None:
    calls: list[tuple[str, str, dict | None]] = []
    result = _invoke(monkeypatch, ["sync", "support"], calls)

    assert result.exit_code == 0, result.output
    assert calls[-1] == ("post", f"/api/solutions/{SOLUTION_ID}/sync", {})


def test_pull_manifests_is_canonical_name_with_compatibility_alias() -> None:
    result = CliRunner().invoke(solution_group, ["--help"])
    assert "pull-manifests" in result.output
    assert "pull" in result.output


def test_private_install_sends_only_source_identity_and_explicit_global_scope(monkeypatch):
    calls = []
    result = _invoke(monkeypatch, ["install-repo", "https://github.com/acme/private", "--git-source-id", "source", "--global"], calls)
    assert result.exit_code == 0, result.output
    assert calls[0][2]["git_source_id"] == "source"
    assert calls[0][2]["organization_id"] is None


def test_private_reconnect_binds_the_selected_source(monkeypatch):
    calls = []
    result = _invoke(monkeypatch, ["git", "connect", "support", "https://github.com/acme/private", "--git-source-id", "source"], calls)
    assert result.exit_code == 0, result.output
    assert calls[-1][2]["git_source_id"] == "source"


def test_private_sources_listing_keeps_global_explicit(monkeypatch):
    client = mock.AsyncMock()
    client.get.return_value = _Response({"sources": []})
    monkeypatch.setattr("bifrost.client.BifrostClient.get_instance", lambda **_: client)
    result = CliRunner().invoke(solution_group, ["git", "sources", "--global"])
    assert result.exit_code == 0, result.output
    client.get.assert_awaited_once_with("/api/solutions/git-sources", params={"organization_id": ""})


def test_private_sources_listing_shows_disconnected_credentials(monkeypatch):
    client = mock.AsyncMock()
    client.get.return_value = _Response({"sources": [{
        "id": SOLUTION_ID,
        "app_name": "Solutions App",
        "enabled": False,
        "repositories": [{"full_name": "acme/private"}],
    }]})
    monkeypatch.setattr("bifrost.client.BifrostClient.get_instance", lambda **_: client)

    result = CliRunner().invoke(solution_group, ["git", "sources"])

    assert result.exit_code == 0, result.output
    assert f"{SOLUTION_ID}  Disconnected  Solutions App" in result.output
    assert "acme/private" in result.output


def test_delete_private_source_removes_saved_credentials_in_scope(monkeypatch):
    client = mock.AsyncMock()
    client.delete.return_value = _Response({}, 204)
    monkeypatch.setattr("bifrost.client.BifrostClient.get_instance", lambda **_: client)

    result = CliRunner().invoke(solution_group, ["git", "delete-source", SOLUTION_ID, "--global"])

    assert result.exit_code == 0, result.output
    client.delete.assert_awaited_once_with(
        f"/api/github/app/solution-sources/{SOLUTION_ID}/credentials",
        params={"organization_id": "GLOBAL"},
    )


def test_delete_private_source_reports_enabled_source_conflict(monkeypatch):
    client = mock.AsyncMock()
    client.delete.return_value = _Response({"detail": "Disconnect the source before removing it."}, 409)
    monkeypatch.setattr("bifrost.client.BifrostClient.get_instance", lambda **_: client)

    result = CliRunner().invoke(solution_group, ["git", "delete-source", SOLUTION_ID])

    assert result.exit_code == 1
    assert "Disconnect the source before removing it." in result.output


def test_install_from_named_connection_and_release_tag(monkeypatch):
    calls = []
    client = _client(calls)
    client.get = mock.AsyncMock(return_value=_Response({"sources": [
        {"id": "catalog-id", "name": "Catalog", "enabled": True},
    ]}))
    monkeypatch.setattr("bifrost.client.BifrostClient.get_instance", lambda **_: client)
    monkeypatch.setattr("bifrost.commands.solution._poll_deploy_job", mock.AsyncMock(return_value=0))
    result = CliRunner().invoke(solution_group, [
        "install-repo", "https://github.com/acme/private", "--global", "--connection", "Catalog", "--ref", "v1.3.0",
    ])
    assert result.exit_code == 0, result.output
    client.get.assert_awaited_once_with("/api/solutions/git-sources", params={"organization_id": ""})
    assert calls[0][2]["git_source_id"] == "catalog-id"
    assert calls[0][2]["git_ref"] == "v1.3.0"


def test_ambiguous_connection_name_never_selects_first_match(monkeypatch):
    calls = []
    client = _client(calls)
    client.get = mock.AsyncMock(return_value=_Response({"sources": [
        {"id": "one", "name": "Catalog", "enabled": True},
        {"id": "two", "name": "CATALOG", "enabled": True},
    ]}))
    monkeypatch.setattr("bifrost.client.BifrostClient.get_instance", lambda **_: client)
    result = CliRunner().invoke(solution_group, [
        "install-repo", "https://github.com/acme/private", "--connection", "catalog",
    ])
    assert result.exit_code == 1
    assert "Specify the connection ID" in result.output
    assert calls == []


def test_refs_prints_release_tag_for_install(monkeypatch):
    client = mock.AsyncMock()
    client.get.return_value = _Response({
        "branches": [], "tags": [],
        "releases": [{"name": "December", "value": "v1.4.0"}],
    })
    monkeypatch.setattr("bifrost.client.BifrostClient.get_instance", lambda **_: client)
    result = CliRunner().invoke(solution_group, ["git", "refs", "https://github.com/acme/public"])
    assert result.exit_code == 0, result.output
    assert "v1.4.0  December" in result.output
    client.get.assert_awaited_once_with(
        "/api/solutions/git-references", params={"repository_url": "https://github.com/acme/public"},
    )


def test_latest_stable_install_and_scheduled_branch_reconnect(monkeypatch):
    calls = []
    url = "https://github.com/example/catalog"
    result = _invoke(monkeypatch, ["install-repo", url, "--latest-release", "--auto-deploy", "hourly"], calls)
    assert result.exit_code == 0, result.output
    assert calls[-1][2] == {"git_ref": None, "git_tracking": "latest_release", "git_auto_deploy": "hourly",
                           "repo_url": url, "repo_subpath": None}
    result = _invoke(monkeypatch, ["git", "connect", "support", url, "--branch", "prod", "--auto-deploy", "webhook"], calls)
    assert result.exit_code == 0, result.output
    assert calls[-1][2]["git_tracking"] == "branch"
    assert calls[-1][2]["git_ref"] == "prod"
    assert calls[-1][2]["git_auto_deploy"] == "webhook"


def test_cannot_auto_deploy_a_pin_or_combine_branch_and_release(monkeypatch):
    calls = []
    for options in (["--ref", "v1", "--auto-deploy", "daily"], ["--latest-release", "--branch", "main"]):
        result = _invoke(monkeypatch, ["install-repo", "https://github.com/example/catalog", *options], calls)
        assert result.exit_code == 2
    assert not calls


def test_repository_install_can_disable_sdk_access(monkeypatch):
    calls = []
    result = _invoke(monkeypatch, ["install-repo", "https://example.test/sdk.git", "--no-allow-sdk-access"], calls)
    assert result.exit_code == 0, result.output
    assert calls[0][2]["allow_sdk_access"] is False
