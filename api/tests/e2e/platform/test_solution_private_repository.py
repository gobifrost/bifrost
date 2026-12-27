"""Scoped private-source setup and a real install -> Git update transition.

Two jobs are intentional: installation consumes staged authorized bytes; the
update resolves credentials again in the isolated runner. All refusal cases
stay at the request/database boundary and enqueue no jobs.
"""
import asyncio
import hashlib
import hmac
import json
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from git import Repo
from sqlalchemy import delete, select

from src.models.orm.config import SystemConfig
from src.models.orm.solutions import Solution
from src.models.orm.platform_jobs import PlatformJob
from src.models.orm.users import User
from src.services.github_config import _get_fernet, get_github_config
from tests.e2e.platform.conftest import wait_for_install
from tests.e2e.platform.thin_live_helpers import wait_for_job

pytestmark = pytest.mark.e2e


def authorize_app(client, admin, scope, purpose="solution"):
    result = client.post('/api/github/app/manifest', headers=admin.headers, json={
        'owner': 'thin-git-app', 'name': 'Solution Fixture App',
        'purpose': purpose, 'organization_id': scope,
    })
    assert result.status_code == 200, result.text
    setup = result.json()
    assert setup['manifest']['default_permissions'] == {'contents': 'write' if purpose == 'workspace' else 'read'}
    state = parse_qs(urlsplit(setup['registration_url']).query)['state'][0]
    response = client.post('/api/github/app/manifest/complete', headers=admin.headers,
        json={'code': 'fixture-manifest-' + setup['setup_id'], 'state': state})
    assert response.status_code == 200, response.text
    if purpose == "workspace":
        installed = client.post("/api/github/app/installations", headers=admin.headers, json={"setup_id": setup["setup_id"]})
        assert installed.json()["stage"] == "authorization"
        assert installed.json()["installations"] == [{"id": 2718, "account": "thin-git-app"}]
        assert installed.json()["repositories"] == []
    response = client.post('/api/github/app/authorize', headers=admin.headers, json={'setup_id': setup['setup_id']})
    state = parse_qs(urlsplit(response.json()['authorization_url']).query)['state'][0]
    response = client.post('/api/github/app/authorize/complete', headers=admin.headers,
        json={'code': 'fixture-oauth-code', 'state': state})
    assert response.status_code == 200, response.text
    return response.json()


def setup_source(client, admin, scope, repository_id=1619):
    setup = authorize_app(client, admin, scope)
    response = client.post('/api/github/app/select', headers=admin.headers,
        json={'setup_id': setup['setup_id'], 'installation_id': 2718, 'repository_id': repository_id})
    assert response.status_code == 200, response.text
    assert response.json()['stage'] == 'connected'
    return response.json()


@pytest_asyncio.fixture
async def source(e2e_client, platform_admin, org1, db_session):
    setup = setup_source(e2e_client, platform_admin, org1['id'])
    yield setup
    await db_session.execute(delete(Solution).where(Solution.git_source_id == UUID(setup['source_id'])))
    await db_session.execute(delete(SystemConfig).where(SystemConfig.id == UUID(setup['source_id'])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_source_binding_is_encrypted_exact_scope_and_independent_of_workspace(e2e_client, platform_admin, org1, org2, source, db_session):
    row = await db_session.get(SystemConfig, UUID(source['source_id']))
    assert row.value_json is None
    assert b'PRIVATE KEY' not in row.value_bytes and b'fixture-secret' not in row.value_bytes
    actor = await db_session.get(User, platform_admin.user_id)
    before = await get_github_config(db_session, actor.organization_id)
    second = setup_source(e2e_client, platform_admin, org1['id'], 1618)
    assert second['source_id'] == source['source_id']
    listed = e2e_client.get('/api/solutions/git-sources', params={'organization_id': org1['id']}, headers=platform_admin.headers)
    assert listed.status_code == 200, listed.text
    assert {repo['id'] for repo in listed.json()['sources'][0]['repositories']} == {1618, 1619}
    for secret in ['private_key', 'client_secret', 'fixture-secret', 'PRIVATE KEY']:
        assert secret not in listed.text
    after = await get_github_config(db_session, actor.organization_id)
    assert (before.generation if before else None) == (after.generation if after else None)
    for foreign_scope in [None, org2['id']]:
        response = e2e_client.post('/api/solutions/install/preview-repo', headers=platform_admin.headers,
            json={'repo_url': 'https://github.com/thin-git-app/solutions', 'git_source_id': source['source_id'], 'organization_id': foreign_scope})
        assert response.status_code == 404, response.text
    refused = e2e_client.post('/api/solutions/install/preview-repo', headers=platform_admin.headers,
        json={'repo_url': 'https://github.com/thin-git-app/other', 'git_source_id': source['source_id'], 'organization_id': org1['id']})
    assert refused.status_code == 403, refused.text


@pytest.mark.asyncio
async def test_source_management_requires_platform_and_solution_permissions(e2e_client, org1_user, org1, source):
    response = e2e_client.delete(f"/api/github/app/solution-sources/{source['source_id']}",
        params={'organization_id': org1['id']}, headers=org1_user.headers)
    assert response.status_code == 403, response.text
    response = e2e_client.delete(f"/api/github/app/solution-sources/{source['source_id']}/credentials",
        params={'organization_id': org1['id']}, headers=org1_user.headers)
    assert response.status_code == 403, response.text


@pytest.mark.asyncio
async def test_disconnected_source_can_be_removed_with_its_saved_app_credentials(
    e2e_client, platform_admin, org1, source, db_session
):
    source_id = UUID(source['source_id'])
    path = f"/api/github/app/solution-sources/{source_id}/credentials"
    refused = e2e_client.delete(path, headers=platform_admin.headers, params={'organization_id': org1['id']})
    assert refused.status_code == 409, refused.text

    disconnected = e2e_client.delete(f"/api/github/app/solution-sources/{source_id}",
        headers=platform_admin.headers, params={'organization_id': org1['id']})
    assert disconnected.status_code == 204, disconnected.text

    removed = e2e_client.delete(path, headers=platform_admin.headers, params={'organization_id': org1['id']})
    assert removed.status_code == 204, removed.text
    assert await db_session.get(SystemConfig, source_id) is None
    reused = e2e_client.post('/api/github/app/reuse', headers=platform_admin.headers,
        json={'organization_id': org1['id'], 'source_id': source['source_id']})
    assert reused.status_code == 404, reused.text


@pytest.mark.asyncio
async def test_private_solution_install_then_update_uses_fresh_runner_credentials(e2e_client, platform_admin, org1, source, db_session, tmp_path):
    remote_path = Path('/tmp/bifrost/solution-repo-fixtures/thin-github/thin-git-app/solutions.git')
    remote_path.parent.mkdir(parents=True, exist_ok=True)
    assert not remote_path.exists(), 'Fixture must own its remote'
    remote = Repo.init(remote_path, bare=True, initial_branch='main')
    work = Repo.init(tmp_path, initial_branch='main')
    slug = 'private-' + uuid4().hex[:8]
    descriptor = tmp_path / 'bifrost.solution.yaml'

    def publish(version):
        descriptor.write_text(f'slug: {slug}\nname: Private Fixture\nversion: {version}\nscope: org\n')
        work.index.add(['bifrost.solution.yaml'])
        work.index.commit('Fixture version ' + version)
        work.git.push(str(remote_path), 'main')

    try:
        publish('1.0.0')
        work.create_tag('v1.0.0')
        work.git.push(str(remote_path), 'refs/tags/v1.0.0')
        body = {'repo_url': 'https://github.com/thin-git-app/solutions', 'git_source_id': source['source_id'], 'organization_id': org1['id']}
        preview = e2e_client.post('/api/solutions/install/preview-repo', headers=platform_admin.headers, json=body)
        assert preview.status_code == 200, preview.text
        assert preview.json()['version'] == '1.0.0'
        installed = await asyncio.to_thread(wait_for_install, e2e_client,
            e2e_client.post('/api/solutions/install/from-repo', headers=platform_admin.headers, json=body), platform_admin.headers)
        assert installed.status_code == 201, installed.text
        solution = installed.json()
        assert solution['git_source_id'] == source['source_id']
        assert solution['version'] == '1.0.0'
        assert solution['git_tracking'] == 'ref' and solution['git_auto_deploy'] == 'off'
        path = f"/api/solutions/{solution['id']}"
        scheduled = e2e_client.patch(path, headers=platform_admin.headers,
            json={'git_tracking': 'branch', 'git_ref': 'main', 'git_auto_deploy': 'hourly'})
        assert scheduled.status_code == 200, scheduled.text
        assert scheduled.json()['git_auto_deploy'] == 'hourly'
        stopped = e2e_client.patch(path, headers=platform_admin.headers, json={'git_auto_deploy': 'off'})
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()['git_auto_deploy'] == 'off'
        webhook_key = "fixture-signature-for-github-delivery"
        configured = e2e_client.post("/api/github/app/webhook", headers=platform_admin.headers,
            json={"source_id": source["source_id"], "organization_id": org1["id"], "webhook_secret": webhook_key})
        assert configured.status_code == 200, configured.text
        assert webhook_key not in configured.text
        active = e2e_client.patch(path, headers=platform_admin.headers, json={"git_auto_deploy": "webhook"})
        assert active.status_code == 200, active.text
        publish('1.1.0')
        # Preview the published release while the tracked branch has newer code.
        release = e2e_client.post('/api/solutions/install/preview-repo',
            headers=platform_admin.headers, json={**body, 'git_tracking': 'latest_release'})
        assert release.status_code == 200, release.text
        assert release.json()['version'] == '1.0.0'
        # Evict the read token to prove the subprocess mints a fresh scoped token.
        from src.core.cache.redis_client import get_redis
        async with get_redis() as redis:
            async for key in redis.scan_iter('github:git-token:*'):
                await redis.delete(key)
        sha = work.head.commit.hexsha
        delivery = json.dumps({"installation": {"id": 2718}, "repository": {"id": 1619,
            "full_name": "thin-git-app/solutions", "default_branch": "main"}, "ref": "refs/heads/main",
            "after": sha, "deleted": False}).encode()
        headers = {"Content-Type": "application/json", "X-GitHub-Event": "push",
                   "X-GitHub-Hook-Installation-Target-ID": "314159", "X-GitHub-Delivery": str(uuid4())}
        invalid = e2e_client.post("/api/github/webhook", headers=headers, content=delivery)
        assert invalid.status_code == 401
        headers["X-Hub-Signature-256"] = "sha256=" + hmac.new(webhook_key.encode(), delivery, hashlib.sha256).hexdigest()
        for field in ("installation", "repository"):
            unknown = json.loads(delivery)
            unknown[field]["id"] = 999999
            raw = json.dumps(unknown).encode()
            signed = "sha256=" + hmac.new(webhook_key.encode(), raw, hashlib.sha256).hexdigest()
            rejected = e2e_client.post("/api/github/webhook",
                headers={**headers, "X-Hub-Signature-256": signed}, content=raw)
            assert rejected.status_code == (401 if field == "installation" else 403)
        queued = e2e_client.post("/api/github/webhook", headers=headers, content=delivery)
        assert queued.status_code == 202, queued.text
        job_query = select(PlatformJob.id).where(PlatformJob.job_type == "solution.git_sync",
            PlatformJob.resource_id == solution["id"])
        job_id = (await db_session.execute(job_query)).scalar_one()
        job = await asyncio.to_thread(wait_for_job, e2e_client, platform_admin.headers, job_id, 'solution.git_sync')
        assert job['attempt'] == 1
        updated = e2e_client.get(f"/api/solutions/{solution['id']}", headers=platform_admin.headers)
        assert updated.json()['version'] == '1.1.0'
        assert updated.json()['git_deployed_sha'] == sha
        replay = e2e_client.post("/api/github/webhook", headers=headers, content=delivery)
        assert replay.status_code == 202
        assert (await db_session.execute(job_query)).scalar_one() == job_id
        assert 'fixture-git-app-installation' not in str(job)
        disconnected = e2e_client.delete(f"/api/github/app/solution-sources/{source['source_id']}", headers=platform_admin.headers, params={'organization_id': org1['id']})
        assert disconnected.status_code == 204, disconnected.text
        refused = e2e_client.post('/api/solutions/install/preview-repo', headers=platform_admin.headers, json=body)
        assert refused.status_code == 409, refused.text
        saved = await db_session.get(Solution, UUID(solution['id']), populate_existing=True)
        assert str(saved.git_source_id) == source['source_id']
        manual = e2e_client.patch(f"/api/solutions/{solution['id']}", headers=platform_admin.headers, json={"git_connected": False})
        assert manual.status_code == 200, manual.text
    finally:
        work.close()
        remote.close()
        shutil.rmtree(remote_path)


@pytest.mark.asyncio
async def test_named_connection_preserves_grants_and_rejects_other_organizations(
    e2e_client, platform_admin, org1, org2, source,
):
    connection_id = source['source_id']
    path = f"/api/github/connections/{connection_id}"
    params = {'organization_id': org1['id']}
    renamed = e2e_client.patch(path, params=params, headers=platform_admin.headers, json={'name': 'Catalog'})
    assert renamed.status_code == 200, renamed.text
    wrong_scope = e2e_client.patch(path, params={'organization_id': org2['id']},
        headers=platform_admin.headers, json={'name': 'Different organization'})
    assert wrong_scope.status_code == 404, wrong_scope.text
    listed = e2e_client.get('/api/github/connections', params=params, headers=platform_admin.headers)
    assert listed.status_code == 200, listed.text
    saved = next(c for c in listed.json()['connections'] if c['id'] == connection_id)
    assert saved['name'] == 'Catalog'
    assert not saved['can_write']
    assert {r['id'] for r in saved['repositories']} == {1618, 1619}
    refused = e2e_client.get('/api/solutions/git-references', headers=platform_admin.headers,
        params={**params, 'source_id': connection_id, 'repository_url': 'https://github.com/acme/other'})
    assert refused.status_code == 403, refused.text


@pytest.mark.asyncio
async def test_connection_inventory_all_scopes_keeps_named_sources_and_excludes_foreign_workspace_projection(
    e2e_client, platform_admin, org1, org2, source, db_session,
):
    """All-scope inventory is scoped set-wise and never exposes another workspace fallback."""
    secondary = setup_source(e2e_client, platform_admin, org2['id'], 1618)
    foreign_workspace_id = uuid4()
    foreign_workspace = SystemConfig(
        id=foreign_workspace_id,
        category='github',
        key='integration',
        organization_id=UUID(org2['id']),
        value_json={
            'auth_kind': 'app',
            'repo_url': 'https://github.com/thin-git-app/workspace',
            'encrypted_app': _get_fernet().encrypt(json.dumps({
                'installation_id': 2718,
                'repository_id': 1618,
                'name': 'Foreign Workspace App',
            }).encode()).decode(),
        },
    )
    db_session.add(foreign_workspace)
    await db_session.commit()

    try:
        response = e2e_client.get(
            '/api/github/connections',
            params={'all_scopes': 'true'},
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, response.text
        connections = response.json()['connections']
        by_id = {connection['id']: connection for connection in connections}

        assert {source['source_id'], secondary['source_id']} <= by_id.keys()
        assert str(foreign_workspace_id) not in by_id
        assert by_id[source['source_id']]['organization_id'] == org1['id']
        assert by_id[secondary['source_id']]['organization_id'] == org2['id']
    finally:
        await db_session.execute(delete(SystemConfig).where(SystemConfig.id.in_([
            UUID(secondary['source_id']), foreign_workspace_id,
        ])))
        await db_session.commit()


@pytest.mark.asyncio
async def test_solution_pat_is_encrypted_scoped_and_schedule_only(e2e_client, platform_admin, org1, db_session):
    token = "fixture-solution-personal-token"
    saved = e2e_client.post("/api/github/connections/token", headers=platform_admin.headers,
        json={"name": "Catalog", "token": token, "organization_id": org1["id"], "repository": "thin-git-app/solutions"})
    assert saved.status_code == 200, saved.text
    assert token not in saved.text
    source_id = UUID(saved.json()["id"])
    try:
        row = await db_session.get(SystemConfig, source_id)
        assert row.value_json is None and token.encode() not in row.value_bytes
        assert saved.json()["auth_kind"] == "pat" and not saved.json()["webhook_enabled"]
        body = {"git_source_id": str(source_id), "organization_id": org1["id"],
                "repo_url": "https://github.com/thin-git-app/solutions", "git_tracking": "branch", "git_auto_deploy": "webhook"}
        denied = e2e_client.post("/api/solutions/install/preview-repo", headers=platform_admin.headers, json=body)
        assert denied.status_code == 422 and "webhooks" in denied.text
        refs = e2e_client.get("/api/solutions/git-references", headers=platform_admin.headers, params={
            "source_id": str(source_id), "organization_id": org1["id"], "repository_url": body["repo_url"]})
        assert refs.status_code == 200, refs.text
        assert refs.json()["latest_release"] == "v1.0.0"
    finally:
        await db_session.execute(delete(SystemConfig).where(SystemConfig.id == source_id))
        await db_session.commit()


@pytest.mark.asyncio
async def test_pending_workspace_authorization_saves_only_the_selected_installation(
    e2e_client, platform_admin, org1, org2, org1_user, db_session,
):
    headers = platform_admin.headers
    setup = authorize_app(e2e_client, platform_admin, None, "workspace")
    assert setup["stage"] == "repository" and setup["repositories"] == []
    assert not e2e_client.get("/api/github/config", headers=headers).json()["configured"]
    body = {"setup_id": setup["setup_id"], "installation_id": 2718,
            "organization_id": org1["id"], "name": "Northwind"}
    path = "/api/github/connections/app"
    assert e2e_client.post(path, headers=org1_user.headers, json=body).status_code == 403
    assert e2e_client.post(path, headers=headers, json={**body, "installation_id": 9999}).status_code == 403
    assert e2e_client.post(path, headers=headers,
        json={k: v for k, v in body.items() if k != "organization_id"}).status_code == 422
    saved = e2e_client.post(path, headers=headers, json=body)
    assert saved.status_code == 200, saved.text
    connection = saved.json()
    source_id = UUID(connection["id"])
    try:
        assert connection["installation_account"] == "thin-git-app"
        assert connection["repositories"] == [] and not connection["can_write"]
        assert connection["organization_id"] == org1["id"] and not connection["workspace_bound"]
        assert "private_key" not in saved.text and "client_secret" not in saved.text
        row = await db_session.get(SystemConfig, source_id)
        assert row.value_json is None and b"PRIVATE KEY" not in row.value_bytes
        assert not e2e_client.get("/api/github/config", headers=headers).json()["configured"]
        refresh = e2e_client.post("/api/github/app/installations", headers=headers, json={"setup_id": setup["setup_id"]})
        assert refresh.status_code == 409
        repeated = e2e_client.post(path, headers=headers, json=body)
        assert repeated.status_code == 200 and repeated.json()["id"] == str(source_id)
        assert e2e_client.post(path, headers=headers, json={**body, "organization_id": org2["id"]}).status_code == 409
        receipt = (await db_session.execute(select(SystemConfig).where(
            SystemConfig.category == "github_setup", SystemConfig.key == setup["setup_id"]))).scalar_one()
        assert "app" not in json.loads(_get_fernet().decrypt(receipt.value_bytes))
        assert e2e_client.post("/api/github/app/reuse", headers=headers,
            json={"source_id": str(source_id), "organization_id": org2["id"]}).status_code == 404
        listed = e2e_client.get("/api/solutions/git-sources", headers=headers, params={"organization_id": org1["id"]})
        current = next(item for item in listed.json()["sources"] if item["id"] == str(source_id))
        assert {repo["id"] for repo in current["repositories"]} == {1618, 1619}
        reuse = e2e_client.post("/api/github/app/reuse", headers=headers,
            json={"source_id": str(source_id), "organization_id": org1["id"]})
        assert reuse.status_code == 200 and reuse.json()["stage"] == "authorization"
        e2e_client.delete("/api/github/app/setup/" + reuse.json()["setup_id"], headers=headers)
    finally:
        await db_session.execute(delete(SystemConfig).where(SystemConfig.id == source_id))
        await db_session.execute(delete(SystemConfig).where(
            SystemConfig.category == "github_setup", SystemConfig.key == setup["setup_id"],
        ))
        await db_session.commit()


@pytest.mark.asyncio
async def test_existing_connection_uses_live_grant_without_conversion_or_binding(
    e2e_client, platform_admin, org1, source, db_session,
):
    row = await db_session.get(SystemConfig, UUID(source["source_id"]))
    payload = json.loads(_get_fernet().decrypt(row.value_bytes))
    payload["repositories"] = [{"id": 42, "full_name": "thin-git-app/removed", "private": True, "default_branch": "main"}]
    before = _get_fernet().encrypt(json.dumps(payload).encode())
    row.value_bytes = before
    await db_session.commit()
    headers = platform_admin.headers
    response = e2e_client.get("/api/github/connections?all_scopes=true", headers=headers)
    assert response.status_code == 200
    current = next(c for c in response.json()["connections"] if c["id"] == source["source_id"])
    assert str(current["app_id"]) not in response.json()["installations"]
    assert {repo["id"] for repo in current["repositories"]} == {1618, 1619}
    assert current["organization_id"] == org1["id"] and not current["can_write"]
    assert not current["workspace_bound"] and not current["solution_bindings"]
    params = {"organization_id": org1["id"], "source_id": source["source_id"]}
    denied = e2e_client.get("/api/solutions/git-references", headers=headers, params={
        **params, "repository_url": "https://github.com/thin-git-app/removed"})
    assert denied.status_code == 403
    await db_session.refresh(row)
    assert row.value_bytes == before


@pytest.mark.asyncio
async def test_provider_inventory_recovers_live_installation_without_oauth_or_binding(
    e2e_client, platform_admin, org1, db_session,
):
    from src.core.constants import PROVIDER_ORG_ID

    headers = platform_admin.headers
    setup = setup_source(e2e_client, platform_admin, str(PROVIDER_ORG_ID))
    old_id = UUID(setup["source_id"])
    row = await db_session.get(SystemConfig, old_id)
    payload = json.loads(_get_fernet().decrypt(row.value_bytes))
    # Preserve the App registration but simulate an old, now removed installation.
    payload.update(installation_id=2717, installation_account="former", can_write=True)
    row.key = f"{payload['app']['id']}:2717"
    row.value_bytes = _get_fernet().encrypt(json.dumps(payload).encode())
    await db_session.commit()
    try:
        current_id = None
        for _ in range(2):
            response = e2e_client.get("/api/github/connections?all_scopes=true", headers=headers)
            assert response.status_code == 200
            assert "private_key" not in response.text and "client_secret" not in response.text
            result = response.json()
            assert result["access"][str(old_id)]["status"] == "revoked"
            current, = [c for c in result["connections"] if c["installation_id"] == 2718]
            assert result["access"][current["id"]]["status"] == "verified"
            assert current["installation_slug"] == "fixture-git-app"
            assert {repo["id"] for repo in current["repositories"]} == {1618, 1619}
            assert current["organization_id"] == str(PROVIDER_ORG_ID)
            assert not current["workspace_bound"] and not current["solution_bindings"] and not current["can_write"]
            if current_id:
                assert current_id == current["id"]
            current_id = current["id"]
        listed = e2e_client.get("/api/solutions/git-sources", headers=headers,
                                params={"organization_id": str(PROVIDER_ORG_ID)})
        assert current_id in {item["id"] for item in listed.json()["sources"]}
        foreign = e2e_client.get("/api/solutions/git-references", headers=headers, params={
            "organization_id": org1["id"], "source_id": current_id,
            "repository_url": "https://github.com/thin-git-app/solutions"})
        assert foreign.status_code == 404
    finally:
        await db_session.execute(delete(SystemConfig).where(
            SystemConfig.category == "github_setup", SystemConfig.key == setup["setup_id"],
        ))
        await db_session.execute(delete(SystemConfig).where(
            SystemConfig.category == "github_solution_source", SystemConfig.organization_id == PROVIDER_ORG_ID,
            SystemConfig.key.in_(["314159:2717", "314159:2718"]),
        ))
        await db_session.commit()
