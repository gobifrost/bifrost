"""Real settings endpoints and storage with the test-stack GitHub provider.

Exactly one workspace.git job proves first-connect dispatch without retaining
the OAuth user token. Other cases own callback and credential-migration contracts.
"""

import copy
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from git import Repo
from sqlalchemy import delete, select

from shared.github_git_app import scrub_expired_setups
from src.models.orm.config import SystemConfig
from src.models.orm.users import User
from src.services.github_config import _get_fernet, get_github_config, save_github_config


@pytest_asyncio.fixture(autouse=True)
async def preserve_git_configuration(db_session, platform_admin):
    user = await db_session.get(User, platform_admin.user_id)
    scope = user.organization_id
    query = select(SystemConfig).where(SystemConfig.category == "github", SystemConfig.key == "integration", SystemConfig.organization_id == scope)
    original = (await db_session.execute(query)).scalar_one_or_none()
    saved = copy.deepcopy(original.value_json) if original else None
    started_at = datetime.now(timezone.utc)
    yield scope
    await db_session.execute(delete(SystemConfig).where(SystemConfig.category == "github_setup", SystemConfig.created_by == str(platform_admin.user_id), SystemConfig.created_at >= started_at))
    if original:
        original.value_json = saved
    else:
        await db_session.execute(delete(SystemConfig).where(SystemConfig.category == "github", SystemConfig.key == "integration", SystemConfig.organization_id == scope))
    await db_session.commit()


@pytest.fixture
def empty_app_remote():
    """Own the bare fixture, whose bind mount survives test-stack teardown."""
    path = Path("/tmp/bifrost/solution-repo-fixtures/thin-github/thin-git-app/workspace.git")
    if path.exists():
        shutil.rmtree(path)
    remote = Repo.init(path, bare=True, initial_branch="main")
    try:
        assert not remote.heads
        yield remote
    finally:
        remote.close()
        shutil.rmtree(path)


def start(client, admin):
    response = client.post("/api/github/app/manifest", headers=admin.headers, json={"owner": "thin-git-app", "name": "Bifrost Fixture App"})
    assert response.status_code == 200, response.text
    result = response.json()
    return result, parse_qs(urlsplit(result["registration_url"]).query)["state"][0]


def register(client, admin):
    result, state = start(client, admin)
    response = client.post("/api/github/app/manifest/complete", headers=admin.headers, json={"code": "fixture-manifest-" + result["setup_id"], "state": state})
    assert response.status_code == 200, response.text
    return response.json(), state


def authorize(client, admin, setup_id):
    response = client.post("/api/github/app/authorize", headers=admin.headers, json={"setup_id": setup_id})
    assert response.status_code == 200, response.text
    state = parse_qs(urlsplit(response.json()["authorization_url"]).query)["state"][0]
    response = client.post("/api/github/app/authorize/complete", headers=admin.headers, json={"code": "fixture-oauth-code", "state": state})
    assert response.status_code == 200, response.text
    return response.json(), state


def create_solution_source(client, admin, *, allow_workspace_write=False):
    response = client.post(
        "/api/github/app/manifest", headers=admin.headers,
        json={"owner": "thin-git-app", "name": "Reusable Fixture App", "purpose": "solution",
              "allow_workspace_write": allow_workspace_write},
    )
    assert response.status_code == 200, response.text
    setup = response.json()
    state = parse_qs(urlsplit(setup["registration_url"]).query)["state"][0]
    response = client.post(
        "/api/github/app/manifest/complete", headers=admin.headers,
        json={"code": "fixture-manifest-" + setup["setup_id"], "state": state},
    )
    assert response.status_code == 200, response.text
    authorized, _ = authorize(client, admin, setup["setup_id"])
    response = client.post(
        "/api/github/app/select", headers=admin.headers,
        json={"setup_id": authorized["setup_id"], "installation_id": 2718, "repository_id": 1618,
              "name": "Reusable private Solutions"},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.asyncio
async def test_manifest_callback_encrypts_credentials_and_replays_without_registration(e2e_client, platform_admin, db_session, preserve_git_configuration):
    started, state = start(e2e_client, platform_admin)
    assert started["manifest"]["request_oauth_on_install"] is True
    assert "setup_url" not in started["manifest"]
    body = {"code": "fixture-manifest-" + started["setup_id"], "state": state}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: e2e_client.post("/api/github/app/manifest/complete", headers=platform_admin.headers, json=body), range(2)))
    assert [response.status_code for response in responses] == [200, 200]
    setup = responses[0].json()
    assert responses[1].json() == setup
    assert setup["stage"] == "authorization"
    row = (await db_session.execute(select(SystemConfig).where(SystemConfig.key == setup["setup_id"], SystemConfig.category == "github_setup"))).scalar_one()
    assert b"PRIVATE KEY" not in row.value_bytes
    assert b"fixture-secret" not in row.value_bytes
    assert "private_key" not in str(row.value_json)
    repeated = e2e_client.post("/api/github/app/manifest/complete", headers=platform_admin.headers, json=body)
    assert repeated.status_code == 200
    assert repeated.json() == setup
    assert "fixture-secret" not in repeated.text
    from fastapi import HTTPException
    from shared.github_git_app import _row
    with pytest.raises(HTTPException) as error:
        await _row(db_session, UUID(setup["setup_id"]), str(uuid4()), preserve_git_configuration)
    assert error.value.status_code == 404


def test_authorization_callback_is_single_use_and_repository_binding_is_verified(e2e_client, platform_admin):
    setup, _ = register(e2e_client, platform_admin)
    authorized, state = authorize(e2e_client, platform_admin, setup["setup_id"])
    assert authorized["installations"] == [{"id": 2718, "account": "thin-git-app"}]
    repeated = e2e_client.post("/api/github/app/authorize/complete", headers=platform_admin.headers, json={"code": "fixture-oauth-code", "state": state})
    assert repeated.status_code == 409
    for installation_id, repository_id in [(999, 1618), (2718, 999)]:
        response = e2e_client.post("/api/github/app/select", headers=platform_admin.headers, json={"setup_id": setup["setup_id"], "installation_id": installation_id, "repository_id": repository_id})
        assert response.status_code == 403, response.text
    forged = e2e_client.post("/api/github/app/manifest/complete", headers=platform_admin.headers, json={"code": "fixture-manifest-code", "state": "manifest.forged"})
    assert forged.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("resume", [False, True])
async def test_explicit_solution_connection_intent_saves_new_app_installations_after_consent(
    e2e_client, platform_admin, org1, db_session, resume,
):
    """The explicit Add Connection flow creates a repository-free source receipt."""
    source_id = None
    try:
        response = e2e_client.post(
            "/api/github/app/manifest",
            headers=platform_admin.headers,
            json={
                "owner": "thin-git-app",
                "name": "Intent Connection App",
                "purpose": "solution",
                "organization_id": org1["id"],
                "connect_installations": True,
            },
        )
        assert response.status_code == 200, response.text
        setup = response.json()
        registration_state = parse_qs(urlsplit(setup["registration_url"]).query)["state"][0]
        registered = e2e_client.post(
            "/api/github/app/manifest/complete",
            headers=platform_admin.headers,
            json={"code": "fixture-manifest-" + setup["setup_id"], "state": registration_state},
        )
        assert registered.status_code == 200, registered.text
        if resume:
            row = (await db_session.execute(select(SystemConfig).where(
                SystemConfig.category == "github_setup", SystemConfig.key == setup["setup_id"],
            ))).scalar_one()
            draft = json.loads(_get_fernet().decrypt(row.value_bytes))
            draft["expires_at"] = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
            row.value_bytes = _get_fernet().encrypt(json.dumps(draft).encode())
            await db_session.commit()
            await scrub_expired_setups(db_session)
        authorization = e2e_client.post(
            "/api/github/app/authorize",
            headers=platform_admin.headers,
            json={"setup_id": setup["setup_id"]},
        )
        authorization_state = parse_qs(urlsplit(authorization.json()["authorization_url"]).query)["state"][0]
        connected = e2e_client.post(
            "/api/github/app/authorize/complete",
            headers=platform_admin.headers,
            json={"code": "fixture-oauth-code", "state": authorization_state},
        )
        assert connected.status_code == 200, connected.text
        result = connected.json()
        assert result["stage"] == "connected"
        assert result["source_organization_id"] == org1["id"]
        source_id = UUID(result["source_id"])

        source = await db_session.get(SystemConfig, source_id)
        assert source is not None and source.organization_id == UUID(org1["id"])
        payload = json.loads(_get_fernet().decrypt(source.value_bytes))
        assert payload["repositories"] == []
        assert payload["use_installation_access"]
        listed = e2e_client.get("/api/solutions/git-sources", headers=platform_admin.headers,
                                params={"organization_id": org1["id"]})
        assert listed.status_code == 200
        current = next(item for item in listed.json()["sources"] if item["id"] == str(source_id))
        assert {repo["id"] for repo in current["repositories"]} == {1618, 1619}
        assert current["uses_installation_access"]
        assert payload["can_write"] is False
        assert payload["app"].get("webhook_secret")
        path = f"/api/github/connections/{source_id}/installation"
        link = e2e_client.get(path, headers=platform_admin.headers, params={"organization_id": org1["id"]})
        assert link.status_code == 200, link.text
        assert link.json() == {"url": "https://github.com/organizations/thin-git-app/settings/installations/2718"}
        assert e2e_client.get(path, headers=platform_admin.headers, params={"organization_id": "GLOBAL"}).status_code == 404
        assert b"PRIVATE KEY" not in source.value_bytes
    finally:
        if source_id is not None:
            await db_session.execute(delete(SystemConfig).where(SystemConfig.id == source_id))
            await db_session.commit()


def test_explicit_solution_connection_intent_cannot_grant_workspace_write_outside_home_scope(
    e2e_client, platform_admin, org1,
):
    response = e2e_client.post(
        "/api/github/app/manifest",
        headers=platform_admin.headers,
        json={
            "owner": "thin-git-app",
            "name": "Off-home Write App",
            "purpose": "solution",
            "organization_id": org1["id"],
            "connect_installations": True,
            "allow_workspace_write": True,
        },
    )
    assert response.status_code == 403
    assert response.json() == {
        "detail": "Workspace Sync requires a connection in the current organization."
    }


def test_saved_app_connection_can_create_a_generation_fenced_workspace_setup(
    e2e_client, platform_admin, preserve_git_configuration, empty_app_remote, isolated_git_workspace,
):
    source = create_solution_source(e2e_client, platform_admin, allow_workspace_write=True)
    try:
        inventory = e2e_client.get("/api/github/connections?all_scopes=true", headers=platform_admin.headers)
        assert inventory.status_code == 200
        live = inventory.json()["access"][source["source_id"]]
        assert live["status"] == "verified" and live["selection"] == "all"
        assert live["account"] == "thin-git-app" and not live["unavailable_repository_ids"]
        response = e2e_client.post(
            f"/api/github/connections/{source['source_id']}/workspace",
            headers=platform_admin.headers,
            json={"repository": "thin-git-app/workspace"},
        )

        assert response.status_code == 200, response.text
        setup = response.json()
        assert setup["purpose"] == "workspace"
        assert setup["stage"] == "ready"
        preview = e2e_client.post(
            "/api/github/connect/preview", headers=platform_admin.headers,
            json={"repository_url": "thin-git-app/workspace", "branch": "main", "app_setup_id": setup["setup_id"]},
        )
        assert preview.status_code == 200, preview.text

        renamed = e2e_client.patch(
            f"/api/github/connections/{source['source_id']}", headers=platform_admin.headers,
            json={"name": "Connection generation changed"},
        )
        assert renamed.status_code == 200, renamed.text
        rejected = e2e_client.post(
            "/api/github/connect/preview", headers=platform_admin.headers,
            json={"repository_url": "thin-git-app/workspace", "branch": "main", "app_setup_id": setup["setup_id"]},
        )
        assert rejected.status_code == 409, rejected.text
    finally:
        disconnected = e2e_client.delete(
            f"/api/github/app/solution-sources/{source['source_id']}", headers=platform_admin.headers,
        )
        assert disconnected.status_code == 204, disconnected.text
        removed = e2e_client.delete(
            f"/api/github/app/solution-sources/{source['source_id']}/credentials", headers=platform_admin.headers,
        )
        assert removed.status_code == 204, removed.text


@pytest.mark.parametrize(("code", "expected_status", "detail"), [
    ("fixture-incomplete-installation", 502, "GitHub returned incomplete installation details. Refresh installations to resume."),
    ("fixture-missing-access-token", 403, "GitHub authorization was denied. Authorize again to resume."),
], ids=["installation", "access-token"])
def test_authorization_callback_rejects_incomplete_response(e2e_client, platform_admin, code, expected_status, detail):
    setup, _ = register(e2e_client, platform_admin)
    response = e2e_client.post(
        "/api/github/app/authorize", headers=platform_admin.headers, json={"setup_id": setup["setup_id"]}
    )
    assert response.status_code == 200, response.text
    state = parse_qs(urlsplit(response.json()["authorization_url"]).query)["state"][0]
    response = e2e_client.post(
        "/api/github/app/authorize/complete", headers=platform_admin.headers,
        json={"code": code, "state": state},
    )
    assert response.status_code == expected_status, response.text
    assert response.json() == {"detail": detail}


@pytest.mark.asyncio
async def test_verified_pending_connection_no_longer_needs_the_oauth_user_token(e2e_client, platform_admin, db_session, preserve_git_configuration, empty_app_remote, isolated_git_workspace):
    import asyncio
    from src.core.cache.redis_client import get_shared_redis
    from tests.e2e.platform.thin_live_helpers import wait_for_job
    setup, _ = register(e2e_client, platform_admin)
    authorize(e2e_client, platform_admin, setup["setup_id"])
    selected = e2e_client.post("/api/github/app/select", headers=platform_admin.headers, json={"setup_id": setup["setup_id"], "installation_id": 2718, "repository_id": 1618})
    assert selected.status_code == 200, selected.text
    assert selected.json()["stage"] == "ready"
    redis = await get_shared_redis()
    await redis.delete(f"github:setup-user-token:{setup['setup_id']}")
    preview = e2e_client.post("/api/github/connect/preview", headers=platform_admin.headers, json={"repository_url": "https://github.com/thin-git-app/workspace", "branch": "main", "app_setup_id": setup["setup_id"]})
    assert preview.status_code == 200, preview.text
    queued = e2e_client.post("/api/github/connect", headers=platform_admin.headers, json={"preview_token": preview.json()["token"], "strategy": "publish_local", "app_setup_id": setup["setup_id"]})
    assert queued.status_code == 202, queued.text
    try:
        job = await asyncio.to_thread(wait_for_job, e2e_client, platform_admin.headers, queued.json()["job_id"], "workspace.git")
        assert job["attempt"] == 1
        config = await get_github_config(db_session, preserve_git_configuration)
        assert config.auth_kind == "app" and config.token is None
        assert config.app["repository_id"] == 1618
        exported = b"\n".join(item.data_stream.read() for item in empty_app_remote.heads.main.commit.tree.traverse() if item.type == "blob")
        for secret in [b"PRIVATE KEY", b"fixture-secret", b"fixture-git-app-installation"]:
            assert secret not in exported
            assert secret.decode() not in str(job)
    finally:
        disconnected = e2e_client.post("/api/github/disconnect", headers=platform_admin.headers)
        assert disconnected.status_code == 200, disconnected.text


@pytest.mark.parametrize(("code", "expected_status", "detail"), [
    ("unconfirmed-code", 409, "Registration could not be confirmed. Review the App in GitHub before continuing."),
    ("incomplete-fixture-manifest", 502, "Registration may have completed. Review the App in GitHub; do not create another App."),
], ids=["provider-rejection", "incomplete-manifest"])
def test_uncertain_registration_does_not_repeat_conversion(e2e_client, platform_admin, code, expected_status, detail):
    _, state = start(e2e_client, platform_admin)
    response = e2e_client.post("/api/github/app/manifest/complete", headers=platform_admin.headers, json={"code": code, "state": state})
    assert response.status_code == expected_status, response.text
    assert response.json() == {"detail": detail}
    response = e2e_client.post("/api/github/app/manifest/complete", headers=platform_admin.headers, json={"code": "fixture-manifest-code", "state": state})
    assert response.status_code == 409
    latest = e2e_client.get("/api/github/app/setup", headers=platform_admin.headers)
    assert latest.json()["stage"] == "registration_needs_review"


@pytest.mark.asyncio
async def test_verified_pat_migration_replaces_secret_and_keeps_repository(e2e_client, platform_admin, db_session, preserve_git_configuration):
    scope = preserve_git_configuration
    await save_github_config(db_session, scope, "old-fixture-pat", "https://github.com/thin-git-app/workspace", "main", platform_admin.email)
    setup, _ = register(e2e_client, platform_admin)
    before = await get_github_config(db_session, scope)
    assert before.token == "old-fixture-pat"
    await db_session.commit()
    authorize(e2e_client, platform_admin, setup["setup_id"])
    selected = e2e_client.post("/api/github/app/select", headers=platform_admin.headers, json={"setup_id": setup["setup_id"], "installation_id": 2718, "repository_id": 1618})
    assert selected.status_code == 200, selected.text
    assert selected.json()["stage"] == "connected"
    config = await get_github_config(db_session, scope)
    assert config.auth_kind == "app" and config.token is None
    assert config.repo_url == "https://github.com/thin-git-app/workspace"
    assert config.branch == "main"
    response = e2e_client.get("/api/github/config", headers=platform_admin.headers)
    assert response.json()["auth_kind"] == "app"
    assert "fixture-git-app-installation" not in response.text
    assert "PRIVATE KEY" not in response.text


@pytest.mark.asyncio
async def test_rejected_repository_selection_cannot_be_previewed(e2e_client, platform_admin, db_session, preserve_git_configuration):
    scope = preserve_git_configuration
    await save_github_config(db_session, scope, "old-fixture-pat", "https://github.com/thin-git-app/connected", "main", platform_admin.email)
    before = await get_github_config(db_session, scope)
    setup, _ = register(e2e_client, platform_admin)
    authorize(e2e_client, platform_admin, setup["setup_id"])

    selected = e2e_client.post("/api/github/app/select", headers=platform_admin.headers, json={"setup_id": setup["setup_id"], "installation_id": 2718, "repository_id": 1618})
    assert selected.status_code == 409, selected.text
    row = (await db_session.execute(select(SystemConfig).where(SystemConfig.key == setup["setup_id"], SystemConfig.category == "github_setup"))).scalar_one()
    assert json.loads(_get_fernet().decrypt(row.value_bytes))["stage"] == "repository"

    preview = e2e_client.post("/api/github/connect/preview", headers=platform_admin.headers, json={"repository_url": "https://github.com/thin-git-app/workspace", "branch": "main", "app_setup_id": setup["setup_id"]})
    assert preview.status_code == 409, preview.text
    current = await get_github_config(db_session, scope)
    assert current.repo_url == before.repo_url
    assert current.generation == before.generation
    assert current.token == "old-fixture-pat"


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["/api/github/connect/preview", "/api/github/connect"])
async def test_expired_setup_cannot_admit_new_connections(e2e_client, platform_admin, db_session, endpoint):
    setup, _ = register(e2e_client, platform_admin)
    authorize(e2e_client, platform_admin, setup["setup_id"])
    selected = e2e_client.post("/api/github/app/select", headers=platform_admin.headers, json={"setup_id": setup["setup_id"], "installation_id": 2718, "repository_id": 1618})
    assert selected.status_code == 200, selected.text
    row = (await db_session.execute(select(SystemConfig).where(SystemConfig.key == setup["setup_id"], SystemConfig.category == "github_setup"))).scalar_one()
    payload = json.loads(_get_fernet().decrypt(row.value_bytes))
    payload["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    await db_session.commit()

    body = ({"repository_url": "https://github.com/thin-git-app/workspace", "branch": "main"}
            if endpoint.endswith("preview") else {"preview_token": "valid-preview", "strategy": "publish_local"})
    response = e2e_client.post(endpoint, headers=platform_admin.headers, json={**body, "app_setup_id": setup["setup_id"]})
    assert response.status_code == 410, response.text


@pytest.mark.asyncio
async def test_removing_an_unfinished_setup_deletes_its_row_and_user_token(
    e2e_client, platform_admin, db_session, preserve_git_configuration
):
    from src.core.cache.redis_client import get_shared_redis

    setup, _ = register(e2e_client, platform_admin)
    redis = await get_shared_redis()
    token_key = f"github:setup-user-token:{setup['setup_id']}"
    await redis.setex(token_key, 60, "cached-token")
    response = e2e_client.delete(f"/api/github/app/setup/{setup['setup_id']}", headers=platform_admin.headers)
    assert response.status_code == 204, response.text
    row = (await db_session.execute(select(SystemConfig).where(
        SystemConfig.category == "github_setup", SystemConfig.key == setup["setup_id"],
    ))).scalar_one_or_none()
    assert row is None
    assert await redis.get(token_key) is None
    assert e2e_client.get("/api/github/app/setup", headers=platform_admin.headers).json() is None
    repeated = e2e_client.delete(f"/api/github/app/setup/{setup['setup_id']}", headers=platform_admin.headers)
    assert repeated.status_code == 404


@pytest.mark.asyncio
async def test_connected_setup_cannot_be_removed_as_an_unfinished_setup(
    e2e_client, platform_admin, db_session, preserve_git_configuration
):
    setup_id = uuid4()
    row = SystemConfig(
        category="github_setup", key=str(setup_id), organization_id=preserve_git_configuration,
        created_by=str(platform_admin.user_id),
    )
    row.value_bytes = _get_fernet().encrypt(json.dumps({
        "stage": "connected",
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        "app": {"id": 1, "name": "App", "private_key": "key", "client_secret": "secret"},
    }).encode())
    db_session.add(row)
    await db_session.commit()
    response = e2e_client.delete(f"/api/github/app/setup/{setup_id}", headers=platform_admin.headers)
    assert response.status_code == 409, response.text


@pytest.mark.asyncio
async def test_opening_an_expired_legacy_setup_erases_its_secrets(
    e2e_client, platform_admin, db_session, preserve_git_configuration
):
    setup, _ = register(e2e_client, platform_admin)
    row = (await db_session.execute(select(SystemConfig).where(
        SystemConfig.category == "github_setup", SystemConfig.key == setup["setup_id"],
    ))).scalar_one()
    payload = json.loads(_get_fernet().decrypt(row.value_bytes))
    payload.pop("registered_here")
    payload["expires_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    await db_session.commit()

    latest = e2e_client.get("/api/github/app/setup", headers=platform_admin.headers)
    assert latest.status_code == 200, latest.text
    assert latest.json()["stage"] == "authorization"
    await db_session.refresh(row)
    stored = json.loads(_get_fernet().decrypt(row.value_bytes))
    assert "private_key" not in stored["app"]
    assert "client_secret" not in stored["app"]
    assert "name" in stored["app"]


@pytest.mark.asyncio
async def test_expired_legacy_setup_cannot_be_authorized_again(e2e_client, platform_admin, db_session, preserve_git_configuration):
    setup, _ = register(e2e_client, platform_admin)
    row = (await db_session.execute(select(SystemConfig).where(
        SystemConfig.category == "github_setup", SystemConfig.key == setup["setup_id"],
    ))).scalar_one()
    payload = json.loads(_get_fernet().decrypt(row.value_bytes))
    payload.pop("registered_here")
    payload["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    await db_session.commit()
    response = e2e_client.post("/api/github/app/authorize", headers=platform_admin.headers, json={"setup_id": setup["setup_id"]})
    assert response.status_code == 410, response.text


@pytest.mark.asyncio
async def test_setup_cleanup_scrubs_expired_secrets_and_deletes_old_rows(
    db_session, platform_admin, preserve_git_configuration
):
    now = datetime.now(timezone.utc)

    def setup_row(stage: str, expired_for: timedelta) -> SystemConfig:
        row = SystemConfig(
            category="github_setup", key=str(uuid4()), organization_id=preserve_git_configuration,
            created_by=str(platform_admin.user_id),
        )
        row.value_bytes = _get_fernet().encrypt(json.dumps({
            "stage": stage,
            "expires_at": (now - expired_for).isoformat(),
            "app": {"id": 1, "name": "App", "private_key": "key", "client_secret": "secret"},
        }).encode())
        db_session.add(row)
        return row

    scrubbed = setup_row("authorization", timedelta(hours=1))
    deleted = setup_row("authorization", timedelta(days=8))
    ready_pending = setup_row("ready", timedelta(hours=1))
    ready_old = setup_row("ready", timedelta(days=2))
    await db_session.commit()

    result = await scrub_expired_setups(db_session)
    assert result == {"scrubbed": 2, "deleted": 1}

    await db_session.refresh(scrubbed)
    scrubbed_payload = json.loads(_get_fernet().decrypt(scrubbed.value_bytes))
    assert "private_key" not in scrubbed_payload["app"]
    assert "client_secret" not in scrubbed_payload["app"]

    assert await db_session.get(SystemConfig, deleted.id) is None

    await db_session.refresh(ready_pending)
    pending_payload = json.loads(_get_fernet().decrypt(ready_pending.value_bytes))
    assert pending_payload["app"]["private_key"] == "key"

    await db_session.refresh(ready_old)
    old_payload = json.loads(_get_fernet().decrypt(ready_old.value_bytes))
    assert "private_key" not in old_payload["app"]


@pytest.mark.asyncio
async def test_personal_token_setup_preserves_existing_workspace_connection(
    e2e_client, platform_admin, db_session, preserve_git_configuration,
):
    repo_url = "https://github.com/thin-git-app/workspace"
    await save_github_config(
        db_session, preserve_git_configuration, "current-fixture-pat", repo_url,
        "existing-branch", platform_admin.email,
    )

    response = e2e_client.post(
        "/api/github/validate", headers=platform_admin.headers,
        json={"token": "replacement-fixture-pat"},
    )

    assert response.status_code == 409, response.text
    config = await get_github_config(db_session, preserve_git_configuration)
    assert config is not None
    assert (config.repo_url, config.branch, config.token) == (repo_url, "existing-branch", "current-fixture-pat")


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [False, True])
async def test_legacy_registration_recovers_by_setup_without_entering_ids(e2e_client, platform_admin, db_session, managed):
    first, _ = register(e2e_client, platform_admin)
    row = (await db_session.execute(select(SystemConfig).where(
        SystemConfig.category == "github_setup", SystemConfig.key == first["setup_id"],
    ))).scalar_one()
    payload = json.loads(_get_fernet().decrypt(row.value_bytes))
    home = str(row.organization_id) if row.organization_id else None
    before = e2e_client.get("/api/github/config", headers=platform_admin.headers).json()
    replacement = {key: payload["app"].pop(key) for key in ("private_key", "client_secret")}
    payload["app"].pop("webhook_secret", None)
    payload.pop("registered_here", None)
    payload.pop("registration_owner", None)
    payload.update(stage="repository", installations=[{"id": 99, "account": "old"}],
                   expires_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    await db_session.commit()
    second, _ = register(e2e_client, platform_admin)
    history = e2e_client.get("/api/github/app/setup", headers=platform_admin.headers).json()
    assert history["setup_id"] == second["setup_id"]
    attempt = next(item for item in history["other_setups"] if item["setup_id"] == first["setup_id"])
    assert attempt["recovery"] == "replace_credentials" and not attempt["installations"]
    assert "private_key" not in json.dumps(history) and "client_secret" not in json.dumps(history)
    response = e2e_client.post("/api/github/app/authorize", headers=platform_admin.headers,
                               json={"setup_id": first["setup_id"], "replacement": replacement, "use_installation_access": managed})
    assert response.status_code == 200, response.text
    state = parse_qs(urlsplit(response.json()["authorization_url"]).query)["state"][0]
    result = e2e_client.post("/api/github/app/authorize/complete", headers=platform_admin.headers,
                             json={"code": "fixture-oauth-code", "state": state})
    assert result.status_code == 200, result.text
    assert result.json()["purpose"] == "solution"
    assert result.json()["source_organization_id"] == home
    assert result.json()["allow_workspace_write"] is False
    if managed:
        assert result.json()["stage"] == "connected"
        source_id = UUID(result.json()["source_id"])
        try:
            inventory = e2e_client.get("/api/github/connections?all_scopes=true", headers=platform_admin.headers).json()
            recovered_source = next(item for item in inventory["connections"] if item["id"] == str(source_id))
            assert recovered_source["uses_installation_access"]
            assert not recovered_source["workspace_bound"] and not recovered_source["can_write"]
            assert {repo["id"] for repo in recovered_source["repositories"]} == {1618, 1619}
            current = e2e_client.get("/api/github/config", headers=platform_admin.headers).json()
            assert before == current
        finally:
            await db_session.execute(delete(SystemConfig).where(SystemConfig.id == source_id))
            await db_session.commit()
        return
    assert not result.json()["source_id"]
    recovered = e2e_client.get("/api/github/app/setup?purpose=solution", headers=platform_admin.headers).json()
    assert recovered["setup_id"] == first["setup_id"]
    after = e2e_client.get("/api/github/config", headers=platform_admin.headers).json()
    assert before == after
    assert result.json()["registration_saved"]
    assert result.json()["setup_id"] == first["setup_id"]
    assert result.json()["installations"] == [{"id": 2718, "account": "thin-git-app"}]


@pytest.mark.asyncio
async def test_scoped_registration_survives_expired_consent_for_reconnect(e2e_client, platform_admin, db_session):
    headers = platform_admin.headers
    setup = e2e_client.post("/api/github/app/manifest", headers=headers, json={
        "owner": "thin-git-app", "name": "Recoverable", "purpose": "solution",
        "organization_id": None, "connect_installations": True,
    }).json()
    state = parse_qs(urlsplit(setup["registration_url"]).query)["state"][0]
    result = e2e_client.post("/api/github/app/manifest/complete", headers=headers,
                             json={"code": "fixture-manifest-" + setup["setup_id"], "state": state})
    assert result.status_code == 200
    row = (await db_session.execute(select(SystemConfig).where(
        SystemConfig.category == "github_setup", SystemConfig.key == setup["setup_id"],
    ))).scalar_one()
    payload = json.loads(_get_fernet().decrypt(row.value_bytes))
    assert result.json()["registration_saved"]
    original_app = payload["app"]
    payload.update(stage="repository", installation_id=99, installations=[{"id": 99, "account": "old"}],
                   repositories=[{"id": 44}], expires_at=(datetime.now(timezone.utc) - timedelta(days=365)).isoformat())
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    await db_session.commit()
    await scrub_expired_setups(db_session)
    await scrub_expired_setups(db_session, now=datetime.now(timezone.utc) + timedelta(days=365))
    await db_session.refresh(row)
    retained = json.loads(_get_fernet().decrypt(row.value_bytes))
    assert retained["app"] == original_app
    assert not {"installation_id", "installations", "repositories"} & retained.keys()
    current = e2e_client.get("/api/github/app/setup?purpose=solution", headers=headers).json()
    assert current["registration_saved"] and not current["installations"] and not current["repositories"]
    assert current["recovery"] == "reauthorize"
    assert current["app_settings_url"] == "https://github.com/organizations/thin-git-app/settings/apps/fixture-git-app"
    body = {"setup_id": setup["setup_id"]}
    expired = e2e_client.post("/api/github/app/installations", headers=headers, json=body)
    assert expired.status_code == 410
    response = e2e_client.post("/api/github/app/authorize", headers=headers, json=body)
    assert response.status_code == 200, response.text
    assert "authorization_url" in response.json()

    await db_session.refresh(row)
    assert not row.value_json.get("awaiting_authorization")
    removed = e2e_client.delete(f"/api/github/app/setup/{setup['setup_id']}", headers=headers)
    assert removed.status_code == 204
    after_removal = e2e_client.post("/api/github/app/authorize", headers=headers, json=body)
    assert after_removal.status_code == 404


@pytest.mark.asyncio
async def test_installation_continuation_requires_matching_one_use_state(e2e_client, platform_admin, preserve_git_configuration):
    headers = platform_admin.headers
    setup, _ = register(e2e_client, platform_admin)
    other, _ = register(e2e_client, platform_admin)
    path = "/api/github/app/authorize"
    start_response = e2e_client.post(path, headers=headers, json={"setup_id": setup["setup_id"]})
    state = parse_qs(urlsplit(start_response.json()["authorization_url"]).query)["state"][0]
    body = {"setup_id": setup["setup_id"], "installation_state": state}
    for invalid in ({"setup_id": other["setup_id"]}, {"installation_state": "oauth.invalid"}):
        rejected = e2e_client.post(path, headers=headers, json={**body, **invalid})
        assert rejected.status_code == 403
    continued = e2e_client.post(path, headers=headers, json=body)
    assert continued.status_code == 200
    fresh = parse_qs(urlsplit(continued.json()["authorization_url"]).query)["state"][0]
    assert fresh != state
    replay = e2e_client.post(path, headers=headers, json=body)
    assert replay.status_code == 409
    complete = e2e_client.post(path + "/complete", headers=headers, json={"state": fresh, "code": "fixture-oauth-code"})
    assert complete.status_code == 200
    assert complete.json()["setup_id"] == setup["setup_id"]
