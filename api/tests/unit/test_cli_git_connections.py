"""CLI dispatch and browser handoff for Git connection management."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest

from bifrost import cli
from bifrost.commands import git_connections


SOLUTION_ID = "11111111-1111-1111-1111-111111111111"
SOURCE_ID = "22222222-2222-2222-2222-222222222222"
SETUP_ID = "33333333-3333-3333-3333-333333333333"
REPOSITORY = "https://github.com/acme/workspace"
WORKSPACE = {"configured": False, "repo_url": None, "branch": None}
SOLUTION = {
    "id": SOLUTION_ID,
    "slug": "support",
    "name": "Support",
    "organization_id": None,
    "git_connected": False,
    "git_repo_url": REPOSITORY,
    "git_ref": "main",
    "git_source_id": SOURCE_ID,
}


@pytest.fixture
def client(monkeypatch):
    api = AsyncMock()
    api.api_url = "https://bifrost.example.test"
    monkeypatch.setattr("bifrost.client.BifrostClient.get_instance", lambda **_: api)
    return api


def test_list_both_sources_shows_disconnected_solution(client, capsys):
    client.get.side_effect = [
        httpx.Response(200, json=WORKSPACE),
        httpx.Response(200, json={"solutions": [SOLUTION]}),
    ]

    assert cli.handle_git(["connections", "list"]) == 0

    output = capsys.readouterr().out
    assert "workspace  Disconnected  Workspace Sync" in output
    assert "solution  Disconnected  Support" in output
    assert f"Git Source ID {SOURCE_ID}" in output


@pytest.mark.parametrize("source", ["workspace", "solution"])
def test_delete_routes_to_the_selected_connection(client, source):
    args = ["connections", "delete", "--source", source]
    if source == "solution":
        client.get.return_value = httpx.Response(200, json={"solutions": [SOLUTION]})
        client.patch.return_value = httpx.Response(200, json=SOLUTION)
        args += ["--solution", "support"]
    else:
        client.post.return_value = httpx.Response(200, json={"success": True})

    assert cli.handle_git(args) == 0

    if source == "solution":
        client.patch.assert_awaited_once_with(
            f"/api/solutions/{SOLUTION_ID}", json={"git_connected": False},
        )
        client.post.assert_not_awaited()
    else:
        client.post.assert_awaited_once_with("/api/github/disconnect")
        client.patch.assert_not_awaited()


def test_workspace_setup_opens_settings_then_uses_verified_setup(client, monkeypatch):
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    client.get.side_effect = [
        httpx.Response(200, json=WORKSPACE),
        httpx.Response(200, content=b"null"),
        httpx.Response(200, json={"stage": "ready", "expires_at": expires, "setup_id": SETUP_ID}),
    ]
    browser = Mock()
    monkeypatch.setattr(git_connections.sys.stdin, "isatty", lambda: True)
    monkeypatch.delenv("BIFROST_NONINTERACTIVE", raising=False)
    monkeypatch.setattr(git_connections.webbrowser, "open", browser)
    monkeypatch.setattr(git_connections.click, "prompt", lambda *_args, **_kwargs: "")
    with patch.object(git_connections, "run_git_connect", return_value=2) as connect:
        assert cli.handle_git([
            "connections", "create", REPOSITORY, "--source", "workspace", "--strategy", "publish-local",
        ]) == 2

    browser.assert_called_once_with("https://bifrost.example.test/settings/github?setup=workspace")
    connect.assert_called_once_with(
        client, REPOSITORY, branch="main", strategy="publish-local",
        decisions={}, confirm_destructive=False, app_setup_id=SETUP_ID,
    )


def test_solution_setup_uses_new_source_from_install_scope(client):
    source = {
        "id": SOURCE_ID,
        "enabled": True,
        "repositories": [{"full_name": "acme/workspace"}],
    }
    client.get.side_effect = [
        httpx.Response(200, json={"solutions": [SOLUTION]}),
        httpx.Response(200, json={"sources": []}),
        httpx.Response(200, json={"sources": [source]}),
    ]
    client.patch.return_value = httpx.Response(200, json=SOLUTION)
    with patch.object(git_connections, "_wait_for_browser_setup") as browser:
        assert cli.handle_git([
            "connections", "create", REPOSITORY, "--source", "solution", "--solution", "support",
        ]) == 0

    browser.assert_called_once()
    client.get.assert_awaited_with("/api/solutions/git-sources", params={"organization_id": ""})
    client.patch.assert_awaited_once_with(
        f"/api/solutions/{SOLUTION_ID}",
        json={
            "git_connected": True, "git_source_id": SOURCE_ID, "git_repo_url": REPOSITORY,
            "repo_subpath": None, "git_ref": "main",
        },
    )


def test_workspace_setup_id_binds_preview_and_apply(client):
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    client.get.side_effect = [
        httpx.Response(200, json=WORKSPACE),
        httpx.Response(200, json={"stage": "ready", "expires_at": expires, "setup_id": SETUP_ID}),
        httpx.Response(
            200,
            request=httpx.Request("GET", "https://bifrost.example.test/api/platform-jobs/job"),
            json={"status": "succeeded", "result": {"status": "success"}},
        ),
    ]
    client.post.side_effect = [
        httpx.Response(200, json={"token": "preview-token", "items": []}),
        httpx.Response(202, json={"job_id": "job"}),
    ]

    assert cli.handle_git([
        "connections", "create", REPOSITORY, "--source", "workspace", "--strategy", "publish-local",
    ]) == 0

    preview, apply = client.post.await_args_list
    assert preview.args == ("/api/github/connect/preview",)
    assert preview.kwargs["json"]["app_setup_id"] == SETUP_ID
    assert apply.args == ("/api/github/connect",)
    assert apply.kwargs["json"]["app_setup_id"] == SETUP_ID
    assert apply.kwargs["json"]["preview_token"] == "preview-token"


def test_open_solution_setup_prints_correct_scope_url(client, capsys):
    assert cli.handle_git([
        "connections", "setup", "--source", "solution", "--global", "--no-browser",
    ]) == 0

    assert capsys.readouterr().out.strip() == (
        "https://bifrost.example.test/settings/github?setup=solution&scope=global"
    )


def test_solution_setup_status_identifies_expired_draft(client, capsys):
    expires = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    client.get.return_value = httpx.Response(200, json={
        "stage": "authorization", "expires_at": expires, "setup_id": SETUP_ID,
        "app_name": "Bifrost Git Sync",
    })
    assert cli.handle_git(["connections", "setup-status", "--source", "solution"]) == 0

    client.get.assert_awaited_once_with("/api/github/app/setup", params={"purpose": "solution"})
    assert f"Bifrost Git Sync  Setup Expired  {SETUP_ID}" in capsys.readouterr().out


def test_workspace_connection_uses_saved_token_only_when_requested(client):
    client.get.return_value = httpx.Response(200, json={
        **WORKSPACE, "token_saved": True, "auth_kind": "pat",
    })
    with patch.object(git_connections, "run_git_connect", return_value=0) as connect:
        assert cli.handle_git([
            "connections", "create", REPOSITORY, "--source", "workspace", "--personal-token",
        ]) == 0

    client.get.assert_awaited_once_with("/api/github/config")
    connect.assert_called_once_with(
        client, REPOSITORY, branch="main", strategy=None,
        decisions={}, confirm_destructive=False, app_setup_id=None,
    )


def test_setup_can_reuse_workspace_app_without_copying_credentials(client, capsys):
    client.post.return_value = httpx.Response(200, json={"setup_id": SETUP_ID})
    assert cli.handle_git([
        "connections", "setup", "--source", "solution", "--global",
        "--reuse-workspace-app", "--no-browser",
    ]) == 0

    client.post.assert_awaited_once_with("/api/github/app/reuse", json={"organization_id": None})
    assert capsys.readouterr().out.strip().endswith("/settings/github?setup=solution&scope=global")


def test_named_workspace_connection_prepares_review_with_saved_app(client):
    client.get.side_effect = [
        httpx.Response(200, json=WORKSPACE),
        httpx.Response(200, json={"connections": [
            {"id": SOURCE_ID, "enabled": True, "can_write": True, "name": "Engineering"},
        ]}),
    ]
    client.post.return_value = httpx.Response(200, json={"setup_id": SETUP_ID})
    with patch.object(git_connections, "run_git_connect", return_value=0) as connect:
        assert cli.handle_git([
            "connections", "create", REPOSITORY, "--source", "workspace", "--connection", "engineering",
        ]) == 0
    client.post.assert_awaited_once_with(
        f"/api/github/connections/{SOURCE_ID}/workspace", json={"repository": "acme/workspace"},
    )
    assert connect.call_args.kwargs["app_setup_id"] == SETUP_ID


def test_workspace_rejects_read_only_connection_before_preparing(client):
    client.get.side_effect = [
        httpx.Response(200, json=WORKSPACE),
        httpx.Response(200, json={"connections": [
            {"id": SOURCE_ID, "enabled": True, "can_write": False, "name": "Catalog"},
        ]}),
    ]
    assert cli.handle_git([
        "connections", "create", REPOSITORY, "--source", "workspace", "--connection", "Catalog",
    ]) == 1
    client.post.assert_not_awaited()


def test_saved_lists_workspace_connections_by_name_and_permission(client, capsys):
    client.get.return_value = httpx.Response(200, json={"connections": [
        {"id": SOURCE_ID, "enabled": True, "can_write": True, "name": "Engineering"},
    ]})
    assert cli.handle_git(["connections", "saved"]) == 0
    assert "Engineering  Read and write" in capsys.readouterr().out


def test_open_solution_token_setup_uses_separate_scoped_form(client, capsys):
    assert cli.handle_git(["connections", "setup", "--source", "solution", "--personal-token", "--global", "--no-browser"]) == 0
    assert capsys.readouterr().out.strip().endswith("/settings/github?setup=solution&scope=global&auth=token")


def test_save_pending_installation_has_explicit_scope_and_no_repository_or_browser(client):
    client.post.return_value = httpx.Response(200, json={"id": SOURCE_ID, "name": "Engineering"})
    with patch.object(git_connections, "_open_setup_url") as browser:
        assert cli.handle_git(["connections", "save-app", SETUP_ID, "2718", "--global", "--name", "Engineering"]) == 0
    browser.assert_not_called()
    client.post.assert_awaited_once_with("/api/github/connections/app", json={
        "setup_id": SETUP_ID, "installation_id": 2718, "name": "Engineering",
        "organization_id": None, "allow_workspace_write": False,
    })


def test_save_pending_installation_never_guesses_scope(client):
    assert cli.handle_git(["connections", "save-app", SETUP_ID, "2718"]) != 0
    client.post.assert_not_awaited()


def test_setup_status_distinguishes_saved_registration_from_expired_session(client, capsys):
    client.get.return_value = httpx.Response(200, json={
        "stage": "authorization", "expires_at": "2020-01-01T00:00:00+00:00", "setup_id": SETUP_ID,
        "app_name": "Bifrost Git Sync", "registration_saved": True, "recovery": "reauthorize",
    })
    assert cli.handle_git(["connections", "setup-status", "--source", "solution"]) == 0
    assert "Bifrost Git Sync  Authorization Required" in capsys.readouterr().out


@pytest.mark.parametrize("status,label", [("unverified", "Access unverified"), ("revoked", "Access revoked"),
                                         ("verified", "Solutions only")])
def test_saved_connections_show_reconciled_status_and_account(client, capsys, status, label):
    client.get.return_value = httpx.Response(200, json={
        "connections": [{"id": SOURCE_ID, "enabled": True, "can_write": False, "name": "Engineering",
                         "installation_id": 7, "installation_account": "old"}],
        "access": {SOURCE_ID: {"status": status, "account": "current", "contents": "write"}},
    })
    result = cli.handle_git(["connections", "saved"])
    assert result == 0
    text = capsys.readouterr().out
    assert f"Engineering  {label}" in text and "Installation 7  current" in text
    client.get.assert_awaited_once_with("/api/github/connections", params={"all_scopes": "true"})
    client.post.assert_not_awaited()
