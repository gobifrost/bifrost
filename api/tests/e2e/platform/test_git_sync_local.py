"""
Git Sync Tests — desktop-style git operations (commit, sync, fetch, etc.).

Uses local bare git repos (no GitHub needed). Tests validate the desktop-style
interface on GitHubSyncService: desktop_commit, desktop_sync, desktop_fetch,
desktop_status, desktop_diff, desktop_resolve, desktop_discard,
desktop_abort_merge, and preflight.

For "push from platform" tests, entity files are written to the persistent
dir (simulating what RepoSyncWriter does in production via dual-write to S3).

Fixtures:
- bare_repo: local bare git repo (tmp_path)
- working_clone: a working clone for committing test data
- sync_service: GitHubSyncService configured against local bare repo
"""

from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
import yaml
from git import Repo
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.orm.file_index import FileIndex
from src.models.orm.forms import Form
from src.models.orm.workflows import Workflow
from bifrost.manifest import read_manifest_from_dir


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_private_key_jwt_manifest_import_round_trip(db_session: AsyncSession):
    """The real manifest resolver restores public auth settings and retains a local key.

    No sync/build/worker jobs are needed: this proves the resolver-to-Postgres
    contract directly, with transaction rollback supplied by db_session.
    """
    from bifrost.manifest import ManifestIntegration, ManifestOAuthProvider
    from src.models.orm.oauth import OAuthProvider
    from src.services.manifest_import import ManifestResolver

    integration_id = uuid4()
    manifest = ManifestIntegration(
        id=str(integration_id),
        name=f"jwt-manifest-{integration_id}",
        oauth_provider=ManifestOAuthProvider(
            provider_name=f"jwt-provider-{integration_id}",
            oauth_flow_type="client_credentials",
            client_id="service-client",
            token_endpoint_auth_method="private_key_jwt",
            signing_algorithm="PS256",
            key_id="original-key",
            assertion_audience="https://issuer.example/",
            token_url="https://issuer.example/token",
        ),
    )
    resolver = ManifestResolver(db_session)
    await resolver._resolve_integration(manifest.name, manifest)
    provider = (await db_session.execute(select(OAuthProvider).where(
        OAuthProvider.integration_id == integration_id
    ))).scalar_one()
    assert provider.token_endpoint_auth_method == "private_key_jwt"
    assert provider.signing_algorithm == "PS256"
    assert provider.assertion_audience == "https://issuer.example/"
    assert provider.encrypted_private_key is None

    retained_key = b"opaque-encrypted-key-fixture"
    provider.encrypted_private_key = retained_key
    provider.certificate = "paired with local private key"
    await db_session.flush()
    assert manifest.oauth_provider is not None
    manifest.oauth_provider.key_id = "replacement-key-id"
    await resolver._resolve_integration(manifest.name, manifest)
    await db_session.refresh(provider)
    assert provider.key_id == "replacement-key-id"
    assert provider.encrypted_private_key == retained_key
    assert provider.certificate == "paired with local private key"
    provider.certificate_rotation = {
        "object_id": str(uuid4()), "pending": {"encrypted": "opaque-candidate"},
    }
    await db_session.flush()
    manifest.oauth_provider.client_id = "stale-registration"
    manifest.oauth_provider.token_url = "https://other.example/token"
    manifest.oauth_provider.signing_algorithm = "RS256"
    manifest.oauth_provider.certificate = "previous public certificate"
    await resolver._resolve_integration(manifest.name, manifest)
    await db_session.refresh(provider)
    assert provider.client_id == "service-client"
    assert provider.token_url == "https://issuer.example/token"
    assert provider.signing_algorithm == "PS256"
    assert provider.certificate == "paired with local private key"
    assert provider.certificate_rotation["pending"]["encrypted"] == "opaque-candidate"
    serialized = ManifestOAuthProvider.from_row(provider).model_dump_json()
    assert "certificate_rotation" not in serialized and "opaque-candidate" not in serialized
    assert "encrypted_private_key" not in serialized
    assert retained_key.decode() not in serialized

    # A pre-certificate manifest has no auth method and defaults to client_secret_post.
    manifest.oauth_provider = ManifestOAuthProvider(
        provider_name=provider.provider_name, oauth_flow_type="client_credentials",
        client_id="legacy-client", token_url="https://legacy.example/token",
    )
    await resolver._resolve_integration(manifest.name, manifest)
    await db_session.refresh(provider)
    assert provider.token_endpoint_auth_method == "private_key_jwt"
    assert provider.client_id == "service-client"
    assert provider.encrypted_private_key == retained_key
    assert provider.certificate_rotation["pending"]["encrypted"] == "opaque-candidate"


# =============================================================================
# Sample Content
# =============================================================================

SAMPLE_WORKFLOW_PY = """\
from bifrost import workflow

@workflow(name="Git Sync Test Workflow")
def git_sync_test_wf(message: str):
    \"\"\"A workflow for git sync testing.\"\"\"
    return {"result": message}
"""

SAMPLE_WORKFLOW_UPDATED = """\
from bifrost import workflow

@workflow(name="Git Sync Test Workflow Updated")
def git_sync_test_wf(message: str, count: int = 5):
    \"\"\"Updated workflow.\"\"\"
    return {"result": message, "count": count}
"""

SAMPLE_FORM_YAML = """\
name: Onboarding Form
description: New hire onboarding
workflow: {workflow_id}
fields:
  - name: employee_name
    type: text
    label: Employee Name
    required: true
  - name: start_date
    type: date
    label: Start Date
"""

SAMPLE_WORKFLOW_SYNTAX_ERROR = """\
from bifrost import workflow

@workflow(name="Bad Workflow")
def bad_workflow(
    # Missing closing paren and colon
    return {"oops"}
"""

SAMPLE_WORKFLOW_RUFF_ISSUES = """\
from bifrost import workflow
import os
import sys

@workflow(name="Lint Issues Workflow")
def lint_issues_wf(x):
    y = 1
    return {"result": x}
"""

SAMPLE_WORKFLOW_CLEAN = """\
from bifrost import workflow


@workflow(name="Clean Workflow")
def clean_wf(message: str) -> dict:
    \"\"\"A clean workflow.\"\"\"
    return {"result": message}
"""


def _make_manifest(
    workflows: dict | None = None,
    forms: dict | None = None,
) -> str:
    """Build a simple .bifrost/metadata.yaml string."""
    data: dict = {
        "organizations": [],
        "roles": [],
        "workflows": workflows or {},
        "forms": forms or {},
        "agents": {},
        "apps": {},
    }
    return yaml.dump(data, default_flow_style=False, sort_keys=False)


def write_entity_to_repo(persistent_dir: Path, rel_path: str, content: str) -> None:
    """Write a file to the persistent repo dir, simulating RepoSyncWriter dual-write."""
    target = persistent_dir / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


def remove_entity_from_repo(persistent_dir: Path, rel_path: str) -> None:
    """Remove a file from the persistent repo dir, simulating RepoSyncWriter deletion."""
    target = persistent_dir / rel_path
    if target.exists():
        target.unlink()


async def write_manifest_to_repo(db_session: AsyncSession, persistent_dir: Path) -> None:
    """Generate manifest from DB and write to persistent dir, simulating RepoSyncWriter.regenerate_manifest()."""
    from src.services.manifest_generator import generate_manifest
    from bifrost.manifest import write_manifest_to_dir
    manifest = await generate_manifest(db_session)
    # Filter out entities whose files don't exist in the persistent dir
    # (the test DB may contain entities from other fixtures).
    # Forms/agents carry inline content under their UUID — no companion file
    # is required, so they are NOT filtered by file existence.
    manifest.workflows = {
        k: v for k, v in manifest.workflows.items()
        if (persistent_dir / v.path).exists()
    }
    # This fixture exports a partial workspace. Keep its subscriptions within
    # that same workflow subset, rather than referencing another fixture's files.
    for source in manifest.events.values():
        source.subscriptions = [
            sub for sub in source.subscriptions
            if sub.workflow_id is None or sub.workflow_id in manifest.workflows
        ]
    manifest.apps = {
        k: v for k, v in manifest.apps.items()
        if (persistent_dir / v.path).exists()
    }
    integration_ids = {item.id for item in manifest.integrations.values()}
    manifest.configs = {
        key: item for key, item in manifest.configs.items()
        if item.integration_id is None or item.integration_id in integration_ids
    }
    # Non-file entities (integrations, configs, etc.) are included as-is from DB
    write_manifest_to_dir(manifest, persistent_dir / ".bifrost")


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def bare_repo(tmp_path):
    """Local bare git repo with 'main' as default branch."""
    repo_path = tmp_path / "test-repo.git"
    Repo.init(str(repo_path), bare=True)
    # Set HEAD to point to main instead of master
    (repo_path / "HEAD").write_text("ref: refs/heads/main\n")
    return repo_path


@pytest.fixture
def working_clone(tmp_path, bare_repo):
    """Working clone for committing test data on 'main' branch."""
    work_path = tmp_path / "work"
    # Init a fresh repo and add origin
    repo = Repo.init(str(work_path))
    repo.create_remote("origin", str(bare_repo))
    # Create initial commit
    (work_path / ".gitkeep").touch()
    repo.index.add([".gitkeep"])
    repo.index.commit("initial")
    # Rename default branch to main and push
    repo.heads[0].rename("main")
    repo.remotes.origin.push(refspec="main:main")
    # Set upstream tracking
    repo.heads.main.set_tracking_branch(repo.remotes.origin.refs.main)
    return repo


@pytest_asyncio.fixture
async def sync_service(db_session: AsyncSession, bare_repo, tmp_path, monkeypatch):
    """
    GitHubSyncService configured against the local bare repo.

    Uses file:// protocol to talk to the bare repo on disk.
    Replaces GitRepoManager methods with local-only versions.
    """
    import shutil
    from contextlib import asynccontextmanager
    from src.services.github_sync import GitHubSyncService

    service = GitHubSyncService(
        db=db_session,
        repo_url=f"file://{bare_repo}",
        branch="main",
    )

    # Persistent dir simulates the S3-backed persistent working tree
    persistent_dir = tmp_path / "persistent_repo"
    persistent_dir.mkdir()

    @asynccontextmanager
    async def local_checkout(*, reset_local_state=False, isolated=False):
        """Simulate published checkout; this fixture always uses a temp copy."""
        import tempfile
        work_dir = Path(tempfile.mkdtemp(prefix="bifrost-test-repo-"))
        try:
            # Sync down: copy persistent state to work dir
            if any(persistent_dir.iterdir()):
                shutil.copytree(persistent_dir, work_dir, dirs_exist_ok=True)
            yield work_dir
            # Sync up: copy work dir back to persistent state
            shutil.rmtree(persistent_dir)
            shutil.copytree(work_dir, persistent_dir)
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    @asynccontextmanager
    async def local_checkout_readonly():
        """Simulates sync down without publishing preview reads back to storage."""
        import tempfile
        work_dir = Path(tempfile.mkdtemp(prefix="bifrost-test-repo-readonly-"))
        try:
            if any(persistent_dir.iterdir()):
                shutil.copytree(persistent_dir, work_dir, dirs_exist_ok=True)
            yield work_dir
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    @asynccontextmanager
    async def local_lock(*, readonly=False):
        """Simulates Redis lock -- just yields the persistent dir directly."""
        yield persistent_dir

    @asynccontextmanager
    async def local_connection_checkout():
        async with local_checkout() as work_dir:
            yield work_dir, "local-test-baseline"

    sync_up_calls: list[Path] = []

    # Also make sync_up a no-op for lock()-based operations that call sync_up explicitly
    async def noop_sync_up(source, *, publication_id=None):
        sync_up_calls.append(source)

    checkpoints_dir = tmp_path / "workspace_checkpoints"

    async def checkpoint_workspace(source):
        checkpoint_id = str(uuid4())
        checkpoint = checkpoints_dir / checkpoint_id
        checkpoint.parent.mkdir(exist_ok=True)
        shutil.copytree(source, checkpoint)
        return checkpoint_id

    async def restore_workspace_checkpoint(checkpoint_id, target):
        shutil.rmtree(target)
        shutil.copytree(checkpoints_dir / checkpoint_id, target)

    async def delete_workspace_checkpoint(checkpoint_id):
        shutil.rmtree(checkpoints_dir / checkpoint_id)

    service.repo_manager.checkout = local_checkout  # type: ignore[assignment]
    service.repo_manager.checkout_readonly = local_checkout_readonly  # type: ignore[assignment]
    service.repo_manager.connection_checkout = local_connection_checkout  # type: ignore[assignment]
    service.repo_manager.lock = local_lock  # type: ignore[assignment]
    # These tests simulate storage locally; durable cross-executor publication
    # is covered against real S3 by test_git_workspace_handoff.py.
    service.repo_manager.workspace = local_lock  # type: ignore[assignment]
    service.repo_manager.sync_up = noop_sync_up  # type: ignore[assignment]
    service.repo_manager.checkpoint_workspace = checkpoint_workspace  # type: ignore[assignment]
    service.repo_manager.restore_workspace_checkpoint = restore_workspace_checkpoint  # type: ignore[assignment]
    service.repo_manager.delete_workspace_checkpoint = delete_workspace_checkpoint  # type: ignore[assignment]
    service.repo_manager.delete_publication = delete_workspace_checkpoint  # type: ignore[assignment]
    service.repo_manager.verify_publication = AsyncMock()  # type: ignore[assignment]
    # The simulated storage is the persistent dir itself, so it is never stale.
    service.repo_manager.ensure_storage_unchanged = AsyncMock()  # type: ignore[assignment]
    # Commits regenerate metadata too: use the same partial-workspace boundary
    # as the fixture's initial manifest instead of reintroducing unrelated refs.
    service._regenerate_manifest_to_dir = write_manifest_to_repo  # type: ignore[method-assign]
    service._sync_up_calls = sync_up_calls  # type: ignore[attr-defined]
    # Patch the module-level PERSISTENT_WORK_DIR so is_initialized checks the test dir
    import src.services.git_repo_manager as grm_mod
    monkeypatch.setattr(grm_mod, "PERSISTENT_WORK_DIR", persistent_dir)
    service._persistent_dir = persistent_dir  # type: ignore[attr-defined]

    return service


@pytest_asyncio.fixture(autouse=True)
async def cleanup_test_data(db_session: AsyncSession):
    """Clean up test data between tests."""
    # Reset Redis singletons so they reconnect on the current event loop.
    # Without this, connections created on a previous test's (now-closed) loop
    # cause "Event loop is closed" errors.
    import src.core.redis_client as redis_module

    redis_module._redis_client = None

    import src.core.cache.redis_client as cache_redis_module

    cache_redis_module._shared_client = None

    yield

    await db_session.execute(
        delete(Workflow).where(Workflow.path.like("workflows/git_sync_test%"))
    )
    await db_session.execute(
        delete(Workflow).where(Workflow.path.like("test_git_%"))
    )
    await db_session.execute(
        delete(FileIndex).where(FileIndex.path.like("workflows/git_sync_test%"))
    )
    await db_session.execute(
        delete(FileIndex).where(FileIndex.path.like("test_git_%"))
    )
    await db_session.execute(
        delete(FileIndex).where(FileIndex.path.like(".bifrost/%"))
    )
    await db_session.execute(
        delete(FileIndex).where(FileIndex.path.like("forms/%"))
    )
    await db_session.execute(
        delete(FileIndex).where(FileIndex.path.like("agents/%"))
    )

    # Clean up junction tables first (before parent entities)
    from src.models.orm.workflow_roles import WorkflowRole
    from src.models.orm.forms import FormRole
    from src.models.orm.agents import AgentRole
    from src.models.orm.app_roles import AppRole

    await db_session.execute(delete(WorkflowRole).where(WorkflowRole.assigned_by.in_(["git-sync", "test"])))
    await db_session.execute(delete(FormRole).where(FormRole.assigned_by == "git-sync"))
    await db_session.execute(delete(AgentRole).where(AgentRole.assigned_by == "git-sync"))
    await db_session.execute(delete(AppRole).where(AppRole.assigned_by == "git-sync"))

    # Clean up child records before parents (foreign key dependencies)
    from src.models.orm.agents import Agent, AgentTool
    await db_session.execute(
        delete(AgentTool).where(
            AgentTool.agent_id.in_(
                select(Agent.id).where(Agent.created_by.in_(["file_sync", "git-sync"]))
            )
        )
    )
    from src.models.orm.forms import FormField
    await db_session.execute(
        delete(FormField).where(
            FormField.form_id.in_(
                select(Form.id).where(Form.created_by.in_(["test", "git-sync"]))
            )
        )
    )

    await db_session.execute(
        delete(Form).where(Form.created_by.in_(["test", "git-sync"]))
    )
    await db_session.execute(
        delete(Agent).where(Agent.created_by.in_(["file_sync", "git-sync"]))
    )

    # Clean up new entity types created by git-sync tests
    from src.models.orm.events import EventSubscription, EventSource, ScheduleSource, WebhookSource
    from src.models.orm.config import Config
    from src.models.orm.integrations import Integration, IntegrationConfigSchema, IntegrationMapping
    from src.models.orm.tables import Table

    await db_session.execute(
        delete(EventSubscription).where(EventSubscription.created_by == "git-sync")
    )
    await db_session.execute(
        delete(ScheduleSource).where(
            ScheduleSource.event_source_id.in_(
                select(EventSource.id).where(EventSource.created_by == "git-sync")
            )
        )
    )
    await db_session.execute(
        delete(WebhookSource).where(
            WebhookSource.event_source_id.in_(
                select(EventSource.id).where(EventSource.created_by == "git-sync")
            )
        )
    )
    await db_session.execute(
        delete(EventSource).where(EventSource.created_by == "git-sync")
    )
    await db_session.execute(
        delete(Config).where(Config.updated_by.in_(["git-sync", "test"]))
    )
    await db_session.execute(
        delete(IntegrationConfigSchema).where(
            IntegrationConfigSchema.integration_id.in_(
                select(Integration.id).where(Integration.name.like("Test%"))
            )
        )
    )
    await db_session.execute(
        delete(IntegrationConfigSchema).where(
            IntegrationConfigSchema.integration_id.in_(
                select(Integration.id).where(Integration.name.like("Idempotent%"))
            )
        )
    )
    await db_session.execute(
        delete(IntegrationConfigSchema).where(
            IntegrationConfigSchema.integration_id.in_(
                select(Integration.id).where(Integration.name.like("%TestInteg"))
            )
        )
    )
    await db_session.execute(
        delete(IntegrationMapping).where(
            IntegrationMapping.integration_id.in_(
                select(Integration.id).where(Integration.name.like("Test%"))
            )
        )
    )
    await db_session.execute(
        delete(IntegrationMapping).where(
            IntegrationMapping.integration_id.in_(
                select(Integration.id).where(Integration.name.like("%TestInteg"))
            )
        )
    )
    await db_session.execute(
        delete(Integration).where(Integration.name.like("Test%"))
    )
    await db_session.execute(
        delete(Integration).where(Integration.name.like("Idempotent%"))
    )
    await db_session.execute(
        delete(Integration).where(Integration.name.like("%TestInteg"))
    )
    await db_session.execute(
        delete(Table).where(Table.created_by == "git-sync")
    )
    # Policy rules imported by TestPolicyRuleRoundTrip. A leftover rule is a
    # workspace entity, so a later first Git connection would refuse to sync.
    from src.models.orm.policy_rule import PolicyRule

    await db_session.execute(
        delete(PolicyRule).where(PolicyRule.name.in_(["ops_read_only", "ops_access"]))
    )

    # Clean up orgs and roles last (entities FK into these)
    from src.models.orm.executions import Execution
    from src.models.orm.organizations import Organization
    from src.models.orm.users import Role, User

    # Executions FK into organizations (RESTRICT): other suites legitimately
    # create executions inside their created_by="test" orgs (e.g. the form
    # anchor tests stamp the execution with the FORM's org), and a single
    # surviving row makes this org sweep raise ForeignKeyViolationError —
    # which cascades as a teardown error into EVERY later test in this file.
    cohort_orgs = select(Organization.id).where(
        Organization.created_by.in_(["git-sync", "test"])
    )
    await db_session.execute(
        delete(Execution).where(Execution.organization_id.in_(cohort_orgs))
    )
    # Each organization's default identity is a user in it.
    await db_session.execute(
        delete(User).where(User.organization_id.in_(cohort_orgs), User.identity_kind.is_not(None))
    )
    await db_session.execute(delete(Organization).where(Organization.created_by.in_(["git-sync", "test"])))
    await db_session.execute(delete(Role).where(Role.created_by == "git-sync"))
    await db_session.commit()


# =============================================================================
# First connection reconciliation
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestFirstGitConnection:
    async def test_connect_preview_classifies_detached_local_and_remote_files(
        self, sync_service, bare_repo, working_clone,
    ) -> None:
        """A detached workspace compares local-only, remote-only, same, and conflict paths."""
        write_entity_to_repo(sync_service._persistent_dir, "modules/local.py", "local")
        write_entity_to_repo(sync_service._persistent_dir, "modules/same.py", "same")
        write_entity_to_repo(sync_service._persistent_dir, "modules/shared.py", "ours")
        work_path = Path(working_clone.working_tree_dir)
        write_entity_to_repo(work_path, "modules/remote.py", "remote")
        write_entity_to_repo(work_path, "modules/same.py", "same")
        write_entity_to_repo(work_path, "modules/shared.py", "theirs")
        working_clone.git.add(A=True)
        working_clone.index.commit("remote workspace")
        working_clone.remotes.origin.push(refspec="main:main")

        preview = await sync_service.preview_connect(
            str(bare_repo),
            "main",
            requested_by_user_id="connect-preview-user",
            organization_id=None,
        )

        classifications = {item.path: item.classification for item in preview.items}
        assert preview.state == "requires_reconciliation"
        assert classifications["modules/local.py"] == "local_only"
        assert classifications["modules/remote.py"] == "remote_only"
        assert classifications["modules/same.py"] == "identical"
        assert classifications["modules/shared.py"] == "conflict"

    async def test_connect_reconcile_refuses_workspace_changed_after_preview(
        self, sync_service, bare_repo, working_clone,
    ) -> None:
        """The preview hash prevents a reviewed decision from applying to changed local bytes."""
        write_entity_to_repo(sync_service._persistent_dir, "modules/shared.py", "ours")
        write_entity_to_repo(Path(working_clone.working_tree_dir), "modules/shared.py", "theirs")
        working_clone.git.add(A=True)
        working_clone.index.commit("remote conflict")
        working_clone.remotes.origin.push(refspec="main:main")
        preview = await sync_service.preview_connect(
            str(bare_repo), "main", requested_by_user_id="connect-stale-user", organization_id=None,
        )
        write_entity_to_repo(sync_service._persistent_dir, "modules/after-preview.py", "changed")

        from src.models.contracts.github import GitConnectRequest
        from src.services.github_sync import GitConnectPreviewStale

        with pytest.raises(GitConnectPreviewStale, match="workspace changed"):
            await sync_service.desktop_connect(
                GitConnectRequest(
                    preview_token=preview.token,
                    strategy="reconcile",
                    decisions={"modules/shared.py": "local"},
                ),
                requested_by_user_id="connect-stale-user",
                organization_id=None,
            )

    async def test_connect_preview_refuses_file_directory_shape_conflicts(
        self, sync_service, bare_repo, working_clone,
    ) -> None:
        """A review cannot offer a reconciliation that cannot be materialized."""
        write_entity_to_repo(sync_service._persistent_dir, "modules/shared", "local")
        write_entity_to_repo(
            Path(working_clone.working_tree_dir), "modules/shared/task.py", "remote"
        )
        repo = working_clone
        repo.git.add(A=True)
        repo.index.commit("remote directory conflicts with local file")
        repo.remotes.origin.push(refspec="main:main")

        from src.services.github_sync import GitConnectPreviewError

        with pytest.raises(GitConnectPreviewError, match="file/directory shape conflict.*modules/shared"):
            await sync_service.preview_connect(
                str(bare_repo),
                "main",
                requested_by_user_id="connect-shape-user",
                organization_id=None,
            )


# =============================================================================
# Platform → Empty Repo (Initial Export)
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestPushToEmptyRepo:
    """Push platform state to an empty repo (initial git connect)."""

    async def test_partial_repo_omits_subscriptions_to_workflows_outside_it(
        self, db_session: AsyncSession, sync_service,
    ):
        """The local-repo fixture must not retain references it excluded."""
        from src.models.orm.events import EventSource, EventSubscription

        included_id, outside_id, source_id, subscription_id = [uuid4() for _ in range(4)]
        db_session.add_all([
            Workflow(
                id=included_id, name="Git Sync Test Workflow",
                function_name="git_sync_test_wf", path="workflows/git_sync_test_wf.py",
                is_active=True,
            ),
            Workflow(
                id=outside_id, name="Other fixture workflow",
                function_name="other_fixture", path="workflows/git_sync_test_outside.py",
                is_active=True,
            ),
            EventSource(
                id=source_id, name="Other fixture event", source_type="topic",
                event_type="workflow.completed", created_by="git-sync",
            ),
        ])
        await db_session.flush()
        db_session.add(EventSubscription(
            id=subscription_id, event_source_id=source_id, workflow_id=outside_id,
            created_by="git-sync",
        ))
        await db_session.commit()
        write_entity_to_repo(
            sync_service._persistent_dir, "workflows/git_sync_test_wf.py", SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        result = await sync_service.desktop_commit("partial fixture workspace")

        assert result.success, result.preflight
        # Scoping this fixture's manifest must not delete another fixture's data.
        assert await db_session.get(EventSubscription, subscription_id) is not None

    async def test_partial_repo_omits_configs_for_deleted_integrations(
        self, db_session: AsyncSession, sync_service,
    ):
        from src.models.orm.config import Config
        from src.models.orm.integrations import Integration

        integration = Integration(name="Test excluded integration", is_deleted=True)
        db_session.add(integration)
        await db_session.flush()
        config = Config(
            key="excluded_fixture_value", value={"value": "fixture"},
            integration_id=integration.id, updated_by="test",
        )
        db_session.add(config)
        await db_session.commit()
        write_entity_to_repo(sync_service._persistent_dir, "modules/fixture.py", "VALUE = 1\n")

        result = await sync_service.desktop_commit("exclude deleted integration config")

        assert result.success, result.preflight
        assert await db_session.get(Config, config.id) is not None

    async def test_push_to_empty_repo(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        tmp_path,
    ):
        """
        Create entities in DB, write file to repo dir, commit + push →
        clone and verify workflow .py files, manifest.
        """
        # Create a workflow in DB
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Git Sync Test Workflow",
            function_name="git_sync_test_wf",
            path="workflows/git_sync_test_wf.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write workflow file to persistent dir (simulates RepoSyncWriter)
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_wf.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        # Commit + push
        commit_result = await sync_service.desktop_commit("initial commit")
        assert commit_result.success is True
        assert commit_result.files_committed > 0

        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success is True
        assert sync_result.pushed_commits > 0

        # Verify by cloning the repo and checking files
        verify_path = tmp_path / "verify"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")

        # Workflow .py file should exist
        wf_file = verify_path / "workflows" / "git_sync_test_wf.py"
        assert wf_file.exists(), "Workflow .py file should exist in repo"

        # Split manifest files should exist (not legacy metadata.yaml)
        bifrost_dir = verify_path / ".bifrost"
        assert bifrost_dir.exists(), "Manifest directory should exist in repo"
        assert (bifrost_dir / "workflows.yaml").exists(), "Split workflows.yaml should exist"
        assert not (bifrost_dir / "metadata.yaml").exists(), "Legacy metadata.yaml should not exist"

    async def test_push_generates_manifest(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        tmp_path,
    ):
        """Commit + push → .bifrost/ split files exist with correct entries."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Manifest Test Workflow",
            function_name="manifest_test_wf",
            path="workflows/git_sync_test_manifest.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write workflow file to persistent dir (simulates RepoSyncWriter)
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_manifest.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        # Commit + push
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Clone and verify manifest
        verify_path = tmp_path / "verify"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")

        manifest = read_manifest_from_dir(verify_path / ".bifrost")

        # Workflow should be in manifest
        assert len(manifest.workflows) >= 1
        found = False
        for name, mwf in manifest.workflows.items():
            if mwf.id == str(wf_id):
                found = True
                assert mwf.path == "workflows/git_sync_test_manifest.py"
                assert mwf.function_name == "manifest_test_wf"
                break
        assert found, f"Workflow {wf_id} should be in manifest"


# =============================================================================
# Platform → Existing Repo (Incremental Push)
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestIncrementalPush:
    """Push changes to a repo that already has content."""

    async def test_push_updates_modified_files(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        tmp_path,
    ):
        """Commit+push, modify workflow file, commit+push again → repo has updated content."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Git Sync Test Workflow",
            function_name="git_sync_test_wf",
            path="workflows/git_sync_test_incremental.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write workflow file and first commit+push
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_incremental.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        result1 = await sync_service.desktop_commit("initial commit")
        assert result1.success is True
        await sync_service.desktop_sync(confirm_deletes=True)

        # Modify the workflow name in DB and update file in persistent dir
        wf.name = "Git Sync Test Workflow Updated"
        wf.description = "Updated description"
        await db_session.commit()
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_incremental.py",
            SAMPLE_WORKFLOW_UPDATED,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        # Second commit+push
        result2 = await sync_service.desktop_commit("update workflow")
        assert result2.success is True
        await sync_service.desktop_sync(confirm_deletes=True)

        # Verify updated content
        verify_path = tmp_path / "verify"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")
        manifest = read_manifest_from_dir(verify_path / ".bifrost")
        # Manifest should reflect the update
        found = False
        for name, mwf in manifest.workflows.items():
            if mwf.id == str(wf_id):
                found = True
                break
        assert found

    async def test_push_deletes_removed_files(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        tmp_path,
    ):
        """Commit+push, delete workflow file, commit+push again → file gone from repo."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Git Sync Delete Test",
            function_name="git_sync_delete_wf",
            path="workflows/git_sync_test_delete.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write file and first commit+push
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_delete.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Deactivate the workflow and remove file from persistent dir
        wf.is_active = False
        await db_session.commit()
        remove_entity_from_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_delete.py",
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        # Second commit+push
        await sync_service.desktop_commit("delete workflow")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Verify file is gone
        verify_path = tmp_path / "verify"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")
        wf_file = verify_path / "workflows" / "git_sync_test_delete.py"
        assert not wf_file.exists(), "Deleted workflow file should be gone from repo"


# =============================================================================
# Repo → Platform (Sync / Pull)
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestPull:
    """Sync (pull) changes from repo into platform."""

    async def test_pull_new_workflow(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Commit .py with @workflow to repo, desktop_sync → workflows table + file_index populated."""
        work_dir = Path(working_clone.working_dir)

        # Create workflow file in the repo
        wf_dir = work_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        wf_file = wf_dir / "git_sync_test_pulled.py"
        wf_file.write_text(SAMPLE_WORKFLOW_PY)

        # Create a manifest pointing to this file
        wf_id = str(uuid4())
        manifest_content = _make_manifest(
            workflows={
                "Git Sync Test Workflow": {
                    "id": wf_id,
                    "path": "workflows/git_sync_test_pulled.py",
                    "function_name": "git_sync_test_wf",
                    "type": "workflow",
                }
            }
        )
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "metadata.yaml").write_text(manifest_content)

        # Commit and push
        working_clone.index.add([
            "workflows/git_sync_test_pulled.py",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("add test workflow")
        working_clone.remotes.origin.push()

        # Pull into platform
        result = await sync_service.desktop_sync(confirm_deletes=True)

        assert result.success is True
        assert result.entities_imported > 0

        # Verify workflow in DB
        wf_result = await db_session.execute(
            select(Workflow).where(Workflow.id == wf_id)
        )
        wf = wf_result.scalar_one_or_none()
        assert wf is not None
        assert wf.name == "Git Sync Test Workflow"
        assert wf.function_name == "git_sync_test_wf"

        # Verify parameters_schema enriched by WorkflowIndexer
        assert len(wf.parameters_schema) == 1
        assert wf.parameters_schema[0]["name"] == "message"
        assert wf.parameters_schema[0]["required"] is True

        # Verify file_index populated
        fi_result = await db_session.execute(
            select(FileIndex).where(
                FileIndex.path == "workflows/git_sync_test_pulled.py"
            )
        )
        fi = fi_result.scalar_one_or_none()
        assert fi is not None
        assert "@workflow" in fi.content

    async def test_pull_new_form(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Inline form content in manifest → desktop_sync → forms table populated."""
        work_dir = Path(working_clone.working_dir)

        form_id = str(uuid4())
        wf_id = str(uuid4())

        # Create manifest with inline form content (no separate .form.yaml file)
        manifest_content = _make_manifest(
            forms={
                "Onboarding Form": {
                    "id": form_id,
                    "name": "Onboarding Form",
                    "workflow_id": wf_id,
                }
            }
        )
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "metadata.yaml").write_text(manifest_content)

        working_clone.index.add([
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("add test form")
        working_clone.remotes.origin.push()

        # Pull
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify form in DB
        form_result = await db_session.execute(
            select(Form).where(Form.id == form_id)
        )
        form = form_result.scalar_one_or_none()
        assert form is not None
        assert form.name == "Onboarding Form"

    async def test_pull_new_form_with_fields(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Form pulled from repo with inline content should have field definitions."""
        from src.models.orm.forms import Form, FormField
        from src.models.orm.workflows import Workflow

        work_dir = Path(working_clone.working_dir)

        # Create a workflow to be referenced
        wf_id = uuid4()
        db_session.add(Workflow(
            id=wf_id,
            name="form_test_workflow",
            path="workflows/form_test.py",
            function_name="form_test_workflow",
            is_active=True,
        ))
        await db_session.flush()

        form_id = uuid4()

        manifest_dir = work_dir / ".bifrost"
        manifest_dir.mkdir(exist_ok=True)
        (manifest_dir / "metadata.yaml").write_text(f"""forms:
  Test Form With Fields:
    id: "{form_id}"
    name: Test Form With Fields
    workflow_id: "{wf_id}"
    description: Form with field definitions
    organization_id: null
    roles: []
    form_schema:
      fields:
      - name: email
        type: text
        label: Email Address
        required: true
      - name: count
        type: number
        label: Count
        required: false
        default_value: 5
workflows: {{}}
agents: {{}}
apps: {{}}
organizations: []
roles: []
""")

        working_clone.index.add([".bifrost/"])
        working_clone.index.commit("Add form with fields")
        working_clone.remotes.origin.push()

        # Pull into platform
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify form was created
        form = await db_session.get(Form, form_id)
        assert form is not None
        assert form.name == "Test Form With Fields"
        assert str(form.workflow_id) == str(wf_id)

        # Verify fields were imported
        from sqlalchemy import select
        fields = (await db_session.execute(
            select(FormField).where(FormField.form_id == form_id).order_by(FormField.position)
        )).scalars().all()
        assert len(fields) == 2
        assert fields[0].name == "email"
        assert fields[0].type == "text"
        assert fields[0].required is True
        assert fields[1].name == "count"
        assert fields[1].default_value == 5

    async def test_pull_new_agent_with_tools(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Agent pulled from repo should have tool associations."""
        from src.models.orm.agents import Agent
        from src.models.orm.workflows import Workflow

        work_dir = Path(working_clone.working_dir)

        # Create a workflow to be referenced as a tool
        wf_id = uuid4()
        db_session.add(Workflow(
            id=wf_id,
            name="agent_tool_workflow",
            path="workflows/agent_tool.py",
            function_name="agent_tool_workflow",
            is_active=True,
        ))
        await db_session.flush()

        agent_id = uuid4()

        # Write workflow file + manifest with inline agent content
        wf_dir = work_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        (wf_dir / "agent_tool.py").write_text(SAMPLE_WORKFLOW_PY)

        manifest_dir = work_dir / ".bifrost"
        manifest_dir.mkdir(exist_ok=True)
        (manifest_dir / "metadata.yaml").write_text(f"""agents:
  Test Agent With Tools:
    id: "{agent_id}"
    name: Test Agent With Tools
    description: Agent with tool associations
    system_prompt: You are a test agent.
    channels:
    - chat
    tool_ids:
    - "{wf_id}"
    organization_id: null
    roles: []
workflows:
  agent_tool_workflow:
    id: "{wf_id}"
    path: workflows/agent_tool.py
    function_name: agent_tool_workflow
forms: {{}}
apps: {{}}
organizations: []
roles: []
""")

        # Commit to repo
        working_clone.index.add(["workflows/", ".bifrost/"])
        working_clone.index.commit("Add agent with tools")
        working_clone.remotes.origin.push()

        # Pull into platform
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify agent was created with tool association
        agent = await db_session.get(Agent, agent_id)
        assert agent is not None
        assert agent.name == "Test Agent With Tools"
        assert agent.channels == ["chat"]

        # Verify tool association
        from sqlalchemy import select
        from src.models.orm.agents import AgentTool
        tools = (await db_session.execute(
            select(AgentTool).where(AgentTool.agent_id == agent_id)
        )).scalars().all()
        assert len(tools) == 1
        assert tools[0].workflow_id == wf_id

    async def test_pull_modified_workflow(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
        bare_repo,
        tmp_path,
    ):
        """Commit+push, modify in repo, desktop_sync → file_index updated."""
        # Create workflow in platform
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Git Sync Test Workflow",
            function_name="git_sync_test_wf",
            path="workflows/git_sync_test_modified.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write file to persistent dir and commit+push
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_modified.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Modify in repo via working clone
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        wf_file = work_dir / "workflows" / "git_sync_test_modified.py"
        wf_file.write_text(SAMPLE_WORKFLOW_UPDATED)
        working_clone.index.add(["workflows/git_sync_test_modified.py"])
        working_clone.index.commit("update workflow")
        working_clone.remotes.origin.push()

        # Pull into platform
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify file_index has updated content
        fi_result = await db_session.execute(
            select(FileIndex).where(
                FileIndex.path == "workflows/git_sync_test_modified.py"
            )
        )
        fi = fi_result.scalar_one_or_none()
        assert fi is not None
        assert "Updated" in fi.content

    async def test_pull_deleted_file(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Commit+push, delete in repo, desktop_sync → entity deactivated, file_index cleaned."""
        # Create workflow in platform
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Git Sync Delete Pull Test",
            function_name="git_sync_delete_pull_wf",
            path="workflows/git_sync_test_del_pull.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write file and commit+push
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_del_pull.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Delete in repo via working clone
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        wf_file = work_dir / "workflows" / "git_sync_test_del_pull.py"
        if wf_file.exists():
            wf_file.unlink()
        working_clone.index.remove(["workflows/git_sync_test_del_pull.py"])
        working_clone.index.commit("delete workflow")
        working_clone.remotes.origin.push()

        # Pull
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Workflow should be hard-deleted (git history is the undo mechanism)
        wf_result = await db_session.execute(
            select(Workflow).where(Workflow.id == wf_id)
        )
        assert wf_result.scalar_one_or_none() is None

        # file_index entry should be removed
        fi_result = await db_session.execute(
            select(FileIndex).where(
                FileIndex.path == "workflows/git_sync_test_del_pull.py"
            )
        )
        assert fi_result.scalar_one_or_none() is None


# =============================================================================
# Renames
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestRenames:
    """Renames are detected correctly during sync."""

    async def test_rename_in_repo_detected_on_pull(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Commit+push, rename file in repo, desktop_sync → platform path updated."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Rename Test Workflow",
            function_name="rename_test_wf",
            path="workflows/git_sync_test_rename_old.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write file and commit+push
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_rename_old.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Rename in repo via working clone
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        old_file = work_dir / "workflows" / "git_sync_test_rename_old.py"
        new_file = work_dir / "workflows" / "git_sync_test_rename_new.py"
        if old_file.exists():
            new_file.write_text(old_file.read_text())
            old_file.unlink()

        # Update manifest with new path (split format: workflows.yaml)
        wf_manifest = work_dir / ".bifrost" / "workflows.yaml"
        if wf_manifest.exists():
            wf_data_yaml = yaml.safe_load(wf_manifest.read_text())
            for name, wf_data in wf_data_yaml.get("workflows", {}).items():
                if wf_data.get("id") == str(wf_id):
                    wf_data["path"] = "workflows/git_sync_test_rename_new.py"
            wf_manifest.write_text(
                yaml.dump(wf_data_yaml, default_flow_style=False, sort_keys=False)
            )

        working_clone.index.add([
            "workflows/git_sync_test_rename_new.py",
            ".bifrost/workflows.yaml",
        ])
        working_clone.index.remove(["workflows/git_sync_test_rename_old.py"])
        working_clone.index.commit("rename workflow")
        working_clone.remotes.origin.push()

        # Pull
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Workflow path should be updated
        await db_session.refresh(wf)
        assert wf.path == "workflows/git_sync_test_rename_new.py"

    async def test_rename_in_platform_pushed(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
        bare_repo,
        tmp_path,
    ):
        """Commit+push, rename in platform, commit+push → repo has new path."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Platform Rename Test",
            function_name="platform_rename_wf",
            path="workflows/git_sync_test_plat_old.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write file and commit+push
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_plat_old.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Rename in platform: remove old file, write new file, update DB path
        remove_entity_from_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_plat_old.py",
        )
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_plat_new.py",
            SAMPLE_WORKFLOW_PY,
        )
        wf.path = "workflows/git_sync_test_plat_new.py"
        await db_session.commit()
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        # Commit+push again
        await sync_service.desktop_commit("rename workflow")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Verify new path in repo
        verify_path = tmp_path / "verify"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")
        old_file = verify_path / "workflows" / "git_sync_test_plat_old.py"
        new_file = verify_path / "workflows" / "git_sync_test_plat_new.py"
        assert not old_file.exists(), "Old path should be gone"
        assert new_file.exists(), "New path should exist"


# =============================================================================
# Conflicts
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestConflicts:
    """Conflict detection when both sides modify."""

    async def test_both_modified_is_conflict(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Commit+push, modify both sides, desktop_sync → conflict detected."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Conflict Test Workflow",
            function_name="conflict_test_wf",
            path="workflows/git_sync_test_conflict.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write file and commit+push
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_conflict.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Modify in repo via working clone
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        wf_file = work_dir / "workflows" / "git_sync_test_conflict.py"
        wf_file.write_text(SAMPLE_WORKFLOW_UPDATED)
        working_clone.index.add(["workflows/git_sync_test_conflict.py"])
        working_clone.index.commit("modify workflow in repo")
        working_clone.remotes.origin.push()

        # Modify in platform (different change) — write different content to persistent dir
        wf.name = "Conflict Test Workflow Platform Modified"
        await db_session.commit()
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_conflict.py",
            SAMPLE_WORKFLOW_CLEAN,  # Different content from repo change
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        # Commit locally (creates divergent history)
        await sync_service.desktop_commit("modify workflow in platform")

        # Pull should detect conflict since both sides diverged
        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success is False
        assert len(sync_result.conflicts) > 0

        conflict_paths = [c.path for c in sync_result.conflicts]
        # The conflict could be on the workflow file or any manifest split file
        assert any(
            "git_sync_test_conflict" in p or ".bifrost/" in p
            for p in conflict_paths
        ), f"Expected conflict on test file, got: {conflict_paths}"

    async def test_platform_modified_repo_deleted_is_conflict(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Commit+push, modify platform + delete in repo → conflict on pull."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Delete Conflict Test",
            function_name="delete_conflict_wf",
            path="workflows/git_sync_test_del_conflict.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write file and commit+push
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_del_conflict.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Delete in repo via working clone
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        wf_file = work_dir / "workflows" / "git_sync_test_del_conflict.py"
        if wf_file.exists():
            wf_file.unlink()
        working_clone.index.remove(["workflows/git_sync_test_del_conflict.py"])
        working_clone.index.commit("delete workflow in repo")
        working_clone.remotes.origin.push()

        # Modify in platform (creates divergent local commit)
        wf.name = "Delete Conflict Test Modified"
        wf.description = "Modified after repo deletion"
        await db_session.commit()
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_del_conflict.py",
            SAMPLE_WORKFLOW_UPDATED,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("modify workflow in platform")

        # Pull should detect conflict (delete vs modify)
        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        # Either an explicit conflict or a failed merge
        has_conflict = len(sync_result.conflicts) > 0
        has_error = sync_result.success is False
        assert has_conflict or has_error, (
            f"Expected conflict or error. conflicts={sync_result.conflicts}, "
            f"success={sync_result.success}, error={sync_result.error}"
        )


# =============================================================================
# Round-Trip
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestRoundTrip:
    """Entity identity preserved through push/pull cycles."""

    async def test_workflow_survives_round_trip(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Create → commit+push → modify in repo → desktop_sync → ID preserved, content matches."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Round Trip Test",
            function_name="round_trip_wf",
            path="workflows/git_sync_test_roundtrip.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write file and commit+push
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_roundtrip.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Modify in repo via working clone
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        wf_file = work_dir / "workflows" / "git_sync_test_roundtrip.py"
        wf_file.write_text(SAMPLE_WORKFLOW_UPDATED)
        working_clone.index.add(["workflows/git_sync_test_roundtrip.py"])
        working_clone.index.commit("update workflow content")
        working_clone.remotes.origin.push()

        # Pull
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # ID should be preserved
        await db_session.refresh(wf)
        assert wf.id == wf_id
        assert wf.is_active is True

        # file_index should have updated content
        fi_result = await db_session.execute(
            select(FileIndex).where(
                FileIndex.path == "workflows/git_sync_test_roundtrip.py"
            )
        )
        fi = fi_result.scalar_one_or_none()
        assert fi is not None
        assert "Updated" in fi.content

    async def test_form_uuid_refs_round_trip(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
        bare_repo,
        tmp_path,
    ):
        """Create workflow + form → commit+push → verify form yaml has UUID ref → pull → UUID preserved."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Form Ref Workflow",
            function_name="form_ref_wf",
            path="workflows/git_sync_test_formref.py",
            is_active=True,
        )
        db_session.add(wf)

        form_id = uuid4()
        form = Form(
            id=form_id,
            name="Form Ref Test",
            show_execution_after_signed_embed=True,
            workflow_id=str(wf_id),
            is_active=True,
            created_by="test",
        )
        db_session.add(form)
        await db_session.commit()

        # Write workflow file + manifest (form content is inline in the manifest)
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_formref.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        # Commit + push
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Verify the inline manifest entry contains the workflow UUID reference
        verify_path = tmp_path / "verify"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")

        forms_manifest = verify_path / ".bifrost" / "forms.yaml"
        assert forms_manifest.exists(), "forms.yaml should be in repo"
        manifest_text = forms_manifest.read_text()
        assert str(form_id) in manifest_text, "Manifest should contain form UUID"
        assert str(wf_id) in manifest_text, "Manifest should contain workflow UUID reference"

        assert "show_execution_after_signed_embed: true" in manifest_text

        # Pull back
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # UUID should be preserved
        await db_session.refresh(form)
        assert str(form.workflow_id) == str(wf_id)
        assert form.show_execution_after_signed_embed is True

    async def test_agent_with_tools_survives_round_trip(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
        bare_repo,
        tmp_path,
    ):
        """Create agent with tools -> commit+push -> pull back -> tools preserved."""
        from src.models.orm.agents import Agent, AgentTool
        from src.models.orm.workflows import Workflow as WfModel

        # Create workflow (tool) and agent in DB
        wf_id = uuid4()
        db_session.add(WfModel(
            id=wf_id,
            name="RT Agent Tool WF",
            path="workflows/git_sync_test_rt_agent_tool.py",
            function_name="rt_agent_tool_wf",
            is_active=True,
        ))

        agent_id = uuid4()
        agent = Agent(
            id=agent_id,
            name="Round Trip Agent",
            system_prompt="Test agent for round trip",
            channels=["chat"],
            is_active=True,
            created_by="file_sync",
        )
        db_session.add(agent)
        await db_session.flush()

        # Add tool association
        db_session.add(AgentTool(agent_id=agent_id, workflow_id=wf_id))
        await db_session.commit()

        # Write workflow file + manifest (agent content is inline in the manifest)
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_rt_agent_tool.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        # Commit + push
        commit_result = await sync_service.desktop_commit("initial commit with agent")
        assert commit_result.success is True
        await sync_service.desktop_sync(confirm_deletes=True)

        # Verify the inline manifest entry contains the agent and its tool UUID
        verify_path = tmp_path / "verify"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")
        agents_manifest = verify_path / ".bifrost" / "agents.yaml"
        assert agents_manifest.exists(), "agents.yaml should be in repo"
        manifest_text = agents_manifest.read_text()
        assert str(agent_id) in manifest_text, "Manifest should contain agent UUID"
        assert str(wf_id) in manifest_text, "Manifest should contain tool UUID"

        # Pull back
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify agent still exists with tools
        await db_session.refresh(agent)
        assert agent.name == "Round Trip Agent"
        assert agent.channels == ["chat"]

        tools = (await db_session.execute(
            select(AgentTool).where(AgentTool.agent_id == agent_id)
        )).scalars().all()
        assert len(tools) >= 1, f"Agent should still have tool associations, got {len(tools)}"
        assert any(t.workflow_id == wf_id for t in tools)

    async def test_form_with_fields_survives_round_trip(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
        bare_repo,
        tmp_path,
    ):
        """Create form with fields -> commit+push -> pull back -> fields preserved."""
        from src.models.orm.forms import FormField
        from src.models.orm.workflows import Workflow as WfModel

        # Create workflow and form in DB
        wf_id = uuid4()
        db_session.add(WfModel(
            id=wf_id,
            name="RT Form WF",
            path="workflows/git_sync_test_rt_form.py",
            function_name="rt_form_wf",
            is_active=True,
        ))

        form_id = uuid4()
        form = Form(
            id=form_id,
            name="Round Trip Form",
            description="Test form for round trip",
            workflow_id=str(wf_id),
            is_active=True,
            created_by="test",
        )
        db_session.add(form)
        await db_session.flush()

        # Add form fields
        db_session.add(FormField(
            form_id=form_id,
            name="email",
            type="text",
            label="Email Address",
            required=True,
            position=0,
        ))
        db_session.add(FormField(
            form_id=form_id,
            name="count",
            type="number",
            label="Count",
            required=False,
            default_value=5,
            position=1,
        ))
        await db_session.commit()

        # Write workflow file + manifest (form content is inline in the manifest)
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_rt_form.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        # Commit + push
        commit_result = await sync_service.desktop_commit("initial commit with form")
        assert commit_result.success is True
        await sync_service.desktop_sync(confirm_deletes=True)

        # Verify the inline form manifest entry round-trips
        verify_path = tmp_path / "verify"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")
        forms_manifest = verify_path / ".bifrost" / "forms.yaml"
        assert forms_manifest.exists(), "forms.yaml should be in repo"
        manifest_text = forms_manifest.read_text()
        assert str(form_id) in manifest_text
        assert "email" in manifest_text and "count" in manifest_text

        # Pull back
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify form still exists with fields
        await db_session.refresh(form)
        assert form.name == "Round Trip Form"
        assert str(form.workflow_id) == str(wf_id)

        fields = (await db_session.execute(
            select(FormField).where(FormField.form_id == form_id).order_by(FormField.position)
        )).scalars().all()
        assert len(fields) == 2, f"Form should have 2 fields, got {len(fields)}"
        assert fields[0].name == "email"
        assert fields[0].required is True
        assert fields[1].name == "count"
        assert fields[1].default_value == 5


# =============================================================================
# Orphan Detection
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestOrphanDetection:
    """Orphan warnings when referenced workflows are deleted."""

    async def test_orphan_warning_on_workflow_delete(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Commit+push workflow + form, delete workflow in repo, pull → preflight warns about orphan on next commit attempt."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Orphan Source Workflow",
            function_name="orphan_source_wf",
            path="workflows/git_sync_test_orphan.py",
            is_active=True,
        )
        db_session.add(wf)

        form_id = uuid4()
        form = Form(
            id=form_id,
            name="Orphan Form Test",
            workflow_id=str(wf_id),
            is_active=True,
            created_by="test",
        )
        db_session.add(form)
        await db_session.commit()

        # Write workflow file + manifest (form content is inline)
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_orphan.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Delete workflow from repo via working clone (keep form)
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        wf_file = work_dir / "workflows" / "git_sync_test_orphan.py"
        if wf_file.exists():
            wf_file.unlink()
        # Update manifest to remove the workflow entry (split format)
        wf_manifest = work_dir / ".bifrost" / "workflows.yaml"
        if wf_manifest.exists():
            wf_manifest.unlink()
        working_clone.git.add(A=True)
        working_clone.index.commit("delete workflow, leave form")
        working_clone.remotes.origin.push()

        # Pull the changes from repo
        await sync_service.desktop_sync(confirm_deletes=True)

        # Now run preflight — orphan detection happens here
        # The form still references a workflow UUID that is no longer in the manifest
        preflight = await sync_service.preflight()

        # Check preflight for orphan warnings
        has_orphan_warning = any(
            i.category == "orphan" for i in preflight.issues
        )

        assert has_orphan_warning, (
            f"Preflight should warn about orphaned form referencing deleted workflow. "
            f"Issues: {preflight.issues}"
        )


# =============================================================================
# Preflight Validation
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestPreflightValidation:
    """Preflight checks validate repo health before sync."""

    async def test_preflight_catches_syntax_error(
        self,
        sync_service,
        working_clone,
    ):
        """Commit .py with syntax error → preflight returns error."""
        work_dir = Path(working_clone.working_dir)

        wf_dir = work_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        (wf_dir / "test_git_bad_syntax.py").write_text(SAMPLE_WORKFLOW_SYNTAX_ERROR)

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "metadata.yaml").write_text(_make_manifest(
            workflows={
                "Bad Workflow": {
                    "id": str(uuid4()),
                    "path": "workflows/test_git_bad_syntax.py",
                    "function_name": "bad_workflow",
                    "type": "workflow",
                }
            }
        ))

        working_clone.index.add([
            "workflows/test_git_bad_syntax.py",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("add bad workflow")
        working_clone.remotes.origin.push()

        preflight = await sync_service.preflight()

        assert preflight.valid is False
        syntax_issues = [i for i in preflight.issues if i.category == "syntax"]
        assert len(syntax_issues) > 0, "Should have syntax error issues"

    async def test_preflight_catches_unresolved_ref(
        self,
        sync_service,
        working_clone,
    ):
        """Commit form manifest entry referencing nonexistent UUID → preflight returns error."""
        work_dir = Path(working_clone.working_dir)

        fake_wf_id = str(uuid4())
        form_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "metadata.yaml").write_text(_make_manifest(
            forms={
                "Onboarding Form": {
                    "id": form_id,
                    "name": "Onboarding Form",
                    "workflow_id": fake_wf_id,
                }
            }
            # No workflow in manifest — ref is unresolved
        ))

        working_clone.index.add([
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("add form with bad ref")
        working_clone.remotes.origin.push()

        preflight = await sync_service.preflight()

        assert preflight.valid is False
        ref_issues = [i for i in preflight.issues if i.category == "ref"]
        assert len(ref_issues) > 0, "Should have unresolved ref issues"

    async def test_preflight_catches_ruff_violations(
        self,
        sync_service,
        working_clone,
    ):
        """Commit .py with linting issues → preflight returns warnings."""
        work_dir = Path(working_clone.working_dir)

        wf_dir = work_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        (wf_dir / "test_git_lint.py").write_text(SAMPLE_WORKFLOW_RUFF_ISSUES)

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "metadata.yaml").write_text(_make_manifest(
            workflows={
                "Lint Issues Workflow": {
                    "id": str(uuid4()),
                    "path": "workflows/test_git_lint.py",
                    "function_name": "lint_issues_wf",
                    "type": "workflow",
                }
            }
        ))

        working_clone.index.add([
            "workflows/test_git_lint.py",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("add lint-issues workflow")
        working_clone.remotes.origin.push()

        preflight = await sync_service.preflight()

        lint_issues = [i for i in preflight.issues if i.category == "lint"]
        assert len(lint_issues) > 0, "Should have lint warning issues"
        # Lint issues should be warnings, not errors
        assert all(i.severity == "warning" for i in lint_issues)

    async def test_preflight_passes_clean_repo(
        self,
        sync_service,
        working_clone,
    ):
        """Valid repo → preflight returns clean."""
        work_dir = Path(working_clone.working_dir)

        wf_dir = work_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        (wf_dir / "test_git_clean.py").write_text(SAMPLE_WORKFLOW_CLEAN)

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "metadata.yaml").write_text(_make_manifest(
            workflows={
                "Clean Workflow": {
                    "id": str(uuid4()),
                    "path": "workflows/test_git_clean.py",
                    "function_name": "clean_wf",
                    "type": "workflow",
                }
            }
        ))

        working_clone.index.add([
            "workflows/test_git_clean.py",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("add clean workflow")
        working_clone.remotes.origin.push()

        preflight = await sync_service.preflight()

        assert preflight.valid is True
        errors = [i for i in preflight.issues if i.severity == "error"]
        assert len(errors) == 0, f"Should have no errors, got: {errors}"


# =============================================================================
# Split Manifest Format
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestSplitManifestFormat:
    """Verify split manifest files work through commit/pull cycle."""

    async def test_push_creates_split_files(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        tmp_path,
    ):
        """Commit+push → .bifrost/ contains per-entity-type YAML files, not metadata.yaml."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Split Manifest Test WF",
            function_name="split_manifest_wf",
            path="workflows/git_sync_test_split.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_split.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)

        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Clone and verify split files
        verify_path = tmp_path / "verify"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")

        bifrost_dir = verify_path / ".bifrost"
        assert (bifrost_dir / "workflows.yaml").exists(), "workflows.yaml should exist"
        assert not (bifrost_dir / "metadata.yaml").exists(), "legacy metadata.yaml should not exist"

        # Verify content
        wf_data = yaml.safe_load((bifrost_dir / "workflows.yaml").read_text())
        assert "workflows" in wf_data
        found = any(
            wf_entry.get("id") == str(wf_id)
            for wf_entry in wf_data["workflows"].values()
        )
        assert found, f"Workflow {wf_id} should be in workflows.yaml"

    async def test_pull_integration_from_manifest(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pull manifest with integration → creates Integration, config_schema, mappings in DB."""
        from src.models.orm.integrations import Integration, IntegrationConfigSchema

        work_dir = Path(working_clone.working_dir)
        integ_id = str(uuid4())

        # Write split manifest with integration
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "TestInteg": {
                    "id": integ_id,
                    "entity_id": "tenant_id",
                    "entity_id_name": "Tenant",
                    "config_schema": [
                        {"key": "api_url", "type": "string", "required": True, "position": 0, "options": ["eu"], "option_labels": {"eu": "Europe"}},
                        {"key": "api_key", "type": "secret", "required": True, "position": 1},
                    ],
                    "mappings": [],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/integrations.yaml"])
        working_clone.index.commit("add integration")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify integration in DB
        from uuid import UUID as UUIDType
        integ = await db_session.get(Integration, UUIDType(integ_id))
        assert integ is not None
        assert integ.name == "TestInteg"
        assert integ.entity_id == "tenant_id"

        # Verify config schema
        cs_result = await db_session.execute(
            select(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == UUIDType(integ_id)
            ).order_by(IntegrationConfigSchema.position)
        )
        schemas = cs_result.scalars().all()
        assert len(schemas) == 2
        assert schemas[0].key == "api_url"
        assert schemas[0].type == "string"
        assert schemas[0].options == ["eu"]
        assert schemas[0].option_labels == {"eu": "Europe"}
        assert schemas[1].key == "api_key"
        assert schemas[1].type == "secret"

    async def test_pull_config_from_manifest(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pull manifest with configs → creates Config entries in DB."""
        from src.models.orm.config import Config

        work_dir = Path(working_clone.working_dir)
        config_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "configs.yaml").write_text(yaml.dump({
            "configs": {
                "app/api_url": {
                    "id": config_id,
                    "key": "app/api_url",
                    "config_type": "string",
                    "description": "API Base URL",
                    "required": True,
                    "position": 7,
                    "value": "https://api.example.com",
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/configs.yaml"])
        working_clone.index.commit("add config")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify config in DB
        from uuid import UUID as UUIDType
        cfg = await db_session.get(Config, UUIDType(config_id))
        assert cfg is not None
        assert cfg.key == "app/api_url"
        assert cfg.config_type == "string"
        assert cfg.value == "https://api.example.com"
        assert cfg.required is True
        assert cfg.position == 7

    @pytest.mark.parametrize(
        ("import_path", "source", "target"),
        [
            ("git-sync", None, None),
            ("workspace-reimport", None, None),
            ("workspace-reimport", None, "org1"),
            ("workspace-reimport", "org1", "org2"),
        ],
        ids=["git-sync", "workspace-reimport", "global-to-org", "org-to-org"],
    )
    async def test_config_manifest_import_refreshes_workflow_read(
        self, db_session: AsyncSession, sync_service, working_clone, org1, org2,
        import_path, source, target,
    ):
        from src.core.cache import invalidate_all_config, upsert_config
        from src.models.contracts.config import SetConfigRequest
        from src.models.enums import ConfigType
        from src.models.orm.config import Config
        from src.repositories.config import ConfigRepository

        orgs = {None: None, "org1": UUID(org1["id"]), "org2": UUID(org2["id"])}
        source_org, target_org = orgs[source], orgs[target]
        key = f"git_sync_test_config_{uuid4().hex}"
        source_repo = ConfigRepository(db_session, org_id=source_org)
        target_repo = ConfigRepository(db_session, org_id=target_org)
        written = await source_repo.set_config(
            SetConfigRequest(key=key, value="before", type=ConfigType.STRING),
            updated_by="git-sync-test",
        )
        config_id = written.response.id
        assert config_id is not None
        await db_session.commit()
        source_scope = str(source_org) if source_org is not None else None
        await upsert_config(source_scope, key, written.stored_value, "string")
        try:
            # Warm both scopes so a stale entry would survive a missed invalidation.
            assert await source_repo.get_for_sdk(key) == {"value": "before", "type": "string"}
            expected_target_before = (
                None if source_org is not None and target_org != source_org
                else {"value": "before", "type": "string"}
            )
            assert await target_repo.get_for_sdk(key) == expected_target_before
            content = yaml.safe_dump({"configs": {key: {
                "id": str(config_id), "key": key, "config_type": "string", "value": "after",
                "organization_id": str(target_org) if target_org is not None else None,
            }}})
            path = ".bifrost/configs.yaml"
            if import_path == "workspace-reimport":
                write_entity_to_repo(sync_service._persistent_dir, "README.md", "Workspace fixture")
                write_entity_to_repo(sync_service._persistent_dir, path, content)
                await sync_service.reimport_from_repo()
            else:
                write_entity_to_repo(Path(working_clone.working_dir), path, content)
                working_clone.index.add([path])
                working_clone.index.commit("Update config value")
                working_clone.remotes.origin.push()
                result = await sync_service.desktop_sync(confirm_deletes=True)
                assert result.success, result.error

            db_session.expire_all()
            committed = await db_session.get(Config, config_id)
            assert committed is not None
            assert committed.value == "after"
            assert committed.organization_id == target_org
            assert await target_repo.get_for_sdk(key) == {"value": "after", "type": "string"}
            if target_org != source_org:
                assert await source_repo.get_for_sdk(key) is None
        finally:
            await db_session.execute(delete(Config).where(Config.id == config_id))
            await db_session.commit()
            for scope in {source_org, target_org}:
                await invalidate_all_config(str(scope) if scope is not None else None)

    async def test_pull_removes_stale_subscription_before_its_workflow(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Deletion preview and apply agree when a stale workflow owns a subscription."""
        from src.models.orm.events import EventSource, EventSubscription

        workflow_id = uuid4()
        event_id = uuid4()
        subscription_id = uuid4()
        db_session.add(Workflow(
            id=workflow_id,
            name="Stale subscription workflow",
            function_name="stale_subscription_workflow",
            path="workflows/stale_subscription.py",
            is_active=True,
        ))
        db_session.add(EventSource(
            id=event_id,
            name="Stale subscription source",
            source_type="schedule",
            is_active=True,
            created_by="git-sync",
        ))
        db_session.add(EventSubscription(
            id=subscription_id,
            event_source_id=event_id,
            workflow_id=workflow_id,
            is_active=True,
            created_by="git-sync",
        ))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "configs.yaml").write_text(yaml.dump({
            "configs": {
                "stale/subscription/sync_marker": {
                    "id": str(uuid4()),
                    "key": "stale/subscription/sync_marker",
                    "config_type": "string",
                    "value": "present",
                },
            },
        }))
        working_clone.index.add([".bifrost/configs.yaml"])
        working_clone.index.commit("remove stale subscription and workflow")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True
        assert await db_session.get(EventSubscription, subscription_id) is None
        assert await db_session.get(Workflow, workflow_id) is None

    async def test_pull_instance_config_links_root_config_schema_id(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Instance configs must link to their root definition's shared schema
        and retain that linkage after export and import.
        """
        from uuid import UUID as UUIDType

        from src.models.orm.config import Config
        from src.models.orm.integrations import Integration, IntegrationConfigSchema

        work_dir = Path(working_clone.working_dir)
        definition_id = str(uuid4())
        instance_id = str(uuid4())
        config_id = str(uuid4())
        notes = "## Setup\n\n[Runbook](https://example.com/runbook)\n"

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "TestIntegConfigSchemaLink": {
                    "id": definition_id,
                    "notes": notes,
                    "config_schema": [
                        {
                            "key": "EXAMPLE_TOKEN",
                            "type": "secret",
                            "required": True,
                            "position": 0,
                        },
                    ],
                },
                "TestIntegConfigSchemaLink Europe": {
                    "id": instance_id,
                    "parent_integration_id": definition_id,
                    "instance_key": "eu",
                    "instance_name": "Europe",
                    "authentication_method": "config",
                },
            },
        }, default_flow_style=False))
        (bifrost_dir / "configs.yaml").write_text(yaml.dump({
            "configs": {
                "EXAMPLE_TOKEN": {
                    "id": config_id,
                    "integration_id": instance_id,
                    "key": "EXAMPLE_TOKEN",
                    "config_type": "secret",
                    "value": {"value": ""},
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([
            ".bifrost/integrations.yaml",
            ".bifrost/configs.yaml",
        ])
        working_clone.index.commit("add integration config with schema")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        schema = (
            await db_session.execute(
                select(IntegrationConfigSchema).where(
                    IntegrationConfigSchema.integration_id == UUIDType(definition_id),
                    IntegrationConfigSchema.key == "EXAMPLE_TOKEN",
                )
            )
        ).scalar_one()
        cfg = await db_session.get(Config, UUIDType(config_id))

        assert cfg is not None
        assert cfg.config_schema_id == schema.id

        # Existing secret configs keep their value during import, but sync
        # must still repair a missing schema link.
        cfg.config_schema_id = None
        await db_session.commit()
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True
        await db_session.refresh(cfg)
        assert cfg.value == {"value": ""}
        assert cfg.config_schema_id == schema.id

        # Export keeps schema only on the root and references the child UUID
        # from the instance-owned config value.
        commit_result = await sync_service.desktop_commit("round trip integration config")
        assert commit_result.success is True
        exported = read_manifest_from_dir(sync_service._persistent_dir / ".bifrost")
        exported_definition = exported.integrations[definition_id]
        exported_instance = exported.integrations[instance_id]
        assert exported_definition.notes == notes
        assert [cs.key for cs in exported_definition.config_schema] == ["EXAMPLE_TOKEN"]
        assert exported_instance.parent_integration_id == definition_id
        assert exported_instance.config_schema == []
        exported_cfg = exported.configs[config_id]
        assert exported_cfg.integration_id == instance_id
        assert exported_cfg.key == "EXAMPLE_TOKEN"

        # Re-import the exported manifest into an empty DB state; the schema
        # linkage must be restored from integration_id + key.
        await db_session.execute(delete(Config).where(Config.id == UUIDType(config_id)))
        await db_session.execute(
            delete(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == UUIDType(definition_id)
            )
        )
        await db_session.execute(
            delete(Integration).where(Integration.id == UUIDType(definition_id))
        )
        await db_session.commit()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        roundtrip_schema = (
            await db_session.execute(
                select(IntegrationConfigSchema).where(
                    IntegrationConfigSchema.integration_id == UUIDType(definition_id),
                    IntegrationConfigSchema.key == "EXAMPLE_TOKEN",
                )
            )
        ).scalar_one()
        roundtrip_cfg = await db_session.get(Config, UUIDType(config_id))
        assert roundtrip_cfg is not None
        assert roundtrip_cfg.config_schema_id == roundtrip_schema.id
        roundtrip_definition = await db_session.get(Integration, UUIDType(definition_id))
        roundtrip_instance = await db_session.get(Integration, UUIDType(instance_id))
        assert roundtrip_definition is not None
        assert roundtrip_definition.notes == notes
        assert roundtrip_instance is not None
        assert roundtrip_instance.parent_integration_id == UUIDType(definition_id)

    async def test_pull_table_from_manifest(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pull manifest with table → creates Table in DB with schema."""
        from src.models.orm.tables import Table

        work_dir = Path(working_clone.working_dir)
        table_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "tables.yaml").write_text(yaml.dump({
            "tables": {
                "ticket_cache": {
                    "id": table_id,
                    "description": "Cached tickets",
                    "schema": {
                        "columns": [
                            {"name": "ticket_id", "type": "string"},
                            {"name": "subject", "type": "string"},
                        ]
                    },
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/tables.yaml"])
        working_clone.index.commit("add table")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify table in DB
        from uuid import UUID as UUIDType
        table = await db_session.get(Table, UUIDType(table_id))
        assert table is not None
        assert table.name == "ticket_cache"
        assert table.description == "Cached tickets"
        assert table.schema is not None
        assert len(table.schema["columns"]) == 2

    @pytest.mark.parametrize("global_scope", [False, True])
    async def test_pull_custom_claim_from_manifest(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
        global_scope,
    ):
        """Pull manifest with custom claim → creates CustomClaim in DB."""
        from uuid import UUID as UUIDType

        from src.models.orm.custom_claims import CustomClaim

        work_dir = Path(working_clone.working_dir)
        org_id = str(uuid4())
        claim_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": org_id, "name": "ClaimsImportOrg"}],
        }, default_flow_style=False))
        (bifrost_dir / "claims.yaml").write_text(yaml.dump({
            "claims": {
                claim_id: {
                    "id": claim_id,
                    "name": "allowed_campus_ids",
                    "description": "Campuses this user can read",
                    "organization_id": None if global_scope else org_id,
                    "type": "list",
                    "query": {
                        "table": "user_campus_access",
                        "where": {"eq": [{"row": "user_id"}, {"user": "user_id"}]},
                        "select": "campus_id",
                    },
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/organizations.yaml", ".bifrost/claims.yaml"])
        working_clone.index.commit("add custom claim")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        claim = await db_session.get(CustomClaim, UUIDType(claim_id))
        assert claim is not None
        assert claim.name == "allowed_campus_ids"
        assert claim.organization_id == (None if global_scope else UUIDType(org_id))
        assert claim.query["select"] == "campus_id"

    async def test_pull_table_with_policies_round_trip(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pull a table with non-trivial policies → DB row has policies in `access`,
        and the AST round-trips back to the YAML manifest unchanged.

        Covers Task F: prove that table policies survive a full manifest cycle
        (manifest → DB → manifest), including a role-gated policy authored
        with the canonical ``{"call": "has_role", "args": [...]}`` form. The
        manifest import path validates the AST through ``TablePolicies``
        before persisting, so non-canonical shorthand (e.g. ``{"has_role":
        "support"}``) is rejected — see the parallel
        ``test_pull_table_with_invalid_policy_when_clause_is_rejected``.
        """
        from uuid import UUID as UUIDType

        from src.models.orm.tables import Table

        work_dir = Path(working_clone.working_dir)
        table_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "tables.yaml").write_text(yaml.dump({
            "tables": {
                "with_policies": {
                    "id": table_id,
                    "description": "Table with non-trivial policies",
                    "policies": [
                        {
                            "name": "admin_bypass",
                            "actions": ["read", "create", "update", "delete"],
                            "when": {"user": "is_platform_admin"},
                        },
                        {
                            "name": "own_row",
                            "actions": ["read", "update", "delete"],
                            "when": {"eq": [{"row": "created_by"}, {"user": "user_id"}]},
                        },
                        {
                            "name": "support_read",
                            "actions": ["read"],
                            "when": {"call": "has_role", "args": ["support"]},
                        },
                    ],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/tables.yaml"])
        working_clone.index.commit("table with policies")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # 1) DB row carries the policies in `access` JSONB
        table = await db_session.get(Table, UUIDType(table_id))
        assert table is not None
        assert table.access is not None
        policy_names = [p["name"] for p in table.access["policies"]]
        assert "admin_bypass" in policy_names
        assert "own_row" in policy_names
        assert "support_read" in policy_names

        # AST is preserved verbatim — the row-vs-user equality check
        own = next(p for p in table.access["policies"] if p["name"] == "own_row")
        assert own["when"] == {"eq": [{"row": "created_by"}, {"user": "user_id"}]}
        assert sorted(own["actions"]) == ["delete", "read", "update"]

        # The has_role call form is what the evaluator/compiler accepts;
        # the function registry matches the literal arg against role_names
        # OR role_ids at evaluation time.
        support = next(p for p in table.access["policies"] if p["name"] == "support_read")
        assert support["when"] == {"call": "has_role", "args": ["support"]}
        assert support["actions"] == ["read"]

        # 2) Round-trip back to manifest: serialize the DB row and verify the
        # policies block survives unchanged.
        from src.services.manifest_generator import serialize_table

        round_tripped = serialize_table(table)
        assert round_tripped.policies is not None
        rt_dump = [p.model_dump(mode="json") for p in round_tripped.policies]
        rt_names = [p["name"] for p in rt_dump]
        assert rt_names == ["admin_bypass", "own_row", "support_read"]

        rt_own = next(p for p in rt_dump if p["name"] == "own_row")
        assert rt_own["when"] == {"eq": [{"row": "created_by"}, {"user": "user_id"}]}
        assert sorted(rt_own["actions"]) == ["delete", "read", "update"]

        rt_support = next(p for p in rt_dump if p["name"] == "support_read")
        assert rt_support["when"] == {"call": "has_role", "args": ["support"]}

    async def test_pull_table_with_invalid_policy_when_clause_is_rejected(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Manifest carrying an unparseable policy AST is rejected at import.

        Security boundary: ``ManifestPolicy.when`` is ``dict | None`` — the
        manifest model does NOT validate the AST. Without revalidation at the
        DB-write boundary, a malformed ``tables.yaml`` would land an
        unparseable policy in ``Table.access`` (later crashing the evaluator
        or — worse — being silently treated as deny-all). The import path
        revalidates through ``TablePolicies`` so this fails loudly with
        ``success=False``, and the table is NOT created.
        """
        from uuid import UUID as UUIDType

        from src.models.orm.tables import Table

        work_dir = Path(working_clone.working_dir)
        table_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "tables.yaml").write_text(yaml.dump({
            "tables": {
                "bad_policy": {
                    "id": table_id,
                    "description": "Has an unparseable when AST",
                    "policies": [
                        {
                            "name": "broken",
                            "actions": ["read"],
                            # INVALID_OP is not a known operator — the
                            # AST validator must reject this.
                            "when": {"INVALID_OP": []},
                        },
                    ],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/tables.yaml"])
        working_clone.index.commit("table with bad policy")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)

        # Sync as a whole must fail — no silent success that landed bad data.
        assert result.success is False, (
            f"Malformed policy must be rejected; got success result: {result}"
        )
        # Error string mentions either the unknown operator or validation.
        err = (result.error or "").lower()
        assert (
            "invalid_op" in err
            or "unknown operator" in err
            or "validation error" in err
        ), f"Error should identify the AST problem; got: {result.error!r}"

        # Side-effect check: the table was NOT created in the DB. Sync uses a
        # nested transaction around _import_all_entities (see desktop_sync
        # step 4); the ValidationError raised inside that block aborts the
        # whole import — so the bad row never lands.
        await db_session.rollback()
        table = await db_session.get(Table, UUIDType(table_id))
        assert table is None, (
            f"Bad policy must not produce a Table row; found {table!r}"
        )

    async def test_pull_event_source_from_manifest(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pull manifest with schedule event source → creates EventSource + ScheduleSource + Subscription."""
        from src.models.orm.events import EventSource, EventSubscription, ScheduleSource

        work_dir = Path(working_clone.working_dir)
        es_id = str(uuid4())
        sub_id = str(uuid4())
        wf_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        # Need a workflow for the subscription to reference
        wf_dir = work_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        (wf_dir / "sync_job.py").write_text(SAMPLE_WORKFLOW_CLEAN)

        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "sync_job": {
                    "id": wf_id,
                    "path": "workflows/sync_job.py",
                    "function_name": "clean_wf",
                },
            },
        }, default_flow_style=False))

        (bifrost_dir / "events.yaml").write_text(yaml.dump({
            "events": {
                "Daily Sync": {
                    "id": es_id,
                    "source_type": "schedule",
                    "cron_expression": "0 6 * * *",
                    "timezone": "America/New_York",
                    "schedule_enabled": True,
                    "subscriptions": [
                        {
                            "id": sub_id,
                            "workflow_id": wf_id,
                            "event_type": "scheduled",
                        },
                    ],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add(["workflows/sync_job.py", ".bifrost/workflows.yaml", ".bifrost/events.yaml"])
        working_clone.index.commit("add event source")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify event source in DB
        from uuid import UUID as UUIDType
        es = await db_session.get(EventSource, UUIDType(es_id))
        assert es is not None
        # source_type may be an enum or string depending on how it was inserted
        source_type = es.source_type.value if hasattr(es.source_type, "value") else es.source_type
        assert source_type == "schedule"

        # Verify schedule source
        sched_result = await db_session.execute(
            select(ScheduleSource).where(ScheduleSource.event_source_id == UUIDType(es_id))
        )
        sched = sched_result.scalar_one_or_none()
        assert sched is not None
        assert sched.cron_expression == "0 6 * * *"
        assert sched.timezone == "America/New_York"

        # Verify subscription
        sub_result = await db_session.execute(
            select(EventSubscription).where(EventSubscription.event_source_id == UUIDType(es_id))
        )
        sub = sub_result.scalar_one_or_none()
        assert sub is not None
        assert str(sub.workflow_id) == wf_id
        assert sub.event_type == "scheduled"

    async def test_pull_topic_event_source_round_trips_event_type(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pull manifest with a topic event source → the source's event_type (its
        topic routing key) survives import so get_by_topic() can find it.

        Regression for B1: ManifestEventSource carried no parent event_type, so
        topic sources imported with event_type=NULL and their triggers never fired.
        """
        from src.models.orm.events import EventSource
        from src.repositories.events import EventSourceRepository

        work_dir = Path(working_clone.working_dir)
        es_id = str(uuid4())
        sub_id = str(uuid4())
        wf_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        wf_dir = work_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        (wf_dir / "on_ticket.py").write_text(SAMPLE_WORKFLOW_CLEAN)

        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "on_ticket": {
                    "id": wf_id,
                    "path": "workflows/on_ticket.py",
                    "function_name": "clean_wf",
                },
            },
        }, default_flow_style=False))

        (bifrost_dir / "events.yaml").write_text(yaml.dump({
            "events": {
                "Ticket Created": {
                    "id": es_id,
                    "source_type": "topic",
                    "event_type": "ticket.created",
                    "subscriptions": [
                        {
                            "id": sub_id,
                            "workflow_id": wf_id,
                            "event_type": "ticket.created",
                        },
                    ],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add(["workflows/on_ticket.py", ".bifrost/workflows.yaml", ".bifrost/events.yaml"])
        working_clone.index.commit("add topic event source")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        from uuid import UUID as UUIDType
        es = await db_session.get(EventSource, UUIDType(es_id))
        assert es is not None
        # The parent event_type (topic routing key) must round-trip.
        assert es.event_type == "ticket.created"

        # The repository lookup the dispatcher uses must now resolve the source.
        found = await EventSourceRepository(db_session).get_by_topic("ticket.created")
        assert found is not None
        assert str(found.id) == es_id

    async def test_pull_event_source_updates_organization_id(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pull event source without org, then update manifest to add org → verify org_id set."""
        from src.models.orm.events import EventSource
        from src.models.orm.organizations import Organization

        work_dir = Path(working_clone.working_dir)
        es_id = str(uuid4())
        org_id = str(uuid4())

        # Create org in DB (needed for FK)
        from uuid import UUID as UUIDType
        org = Organization(id=UUIDType(org_id), name="EventSourceOrgTest", created_by="test")
        db_session.add(org)
        await db_session.commit()

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        # First pull: event source without organization_id
        (bifrost_dir / "events.yaml").write_text(yaml.dump({
            "events": {
                "Global Source": {
                    "id": es_id,
                    "source_type": "webhook",
                    "adapter_name": "generic",
                    "subscriptions": [],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/events.yaml"])
        working_clone.index.commit("add global event source")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Verify no org_id
        es = await db_session.get(EventSource, UUIDType(es_id))
        assert es is not None
        assert es.organization_id is None

        # Second pull: add organization_id to the event source
        (bifrost_dir / "events.yaml").write_text(yaml.dump({
            "events": {
                "Global Source": {
                    "id": es_id,
                    "source_type": "webhook",
                    "adapter_name": "generic",
                    "organization_id": org_id,
                    "subscriptions": [],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/events.yaml"])
        working_clone.index.commit("assign org to event source")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Refresh and verify org_id is set
        await db_session.refresh(es)
        assert str(es.organization_id) == org_id

    async def test_pull_idempotent(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pulling the same manifest twice doesn't create duplicates."""
        from src.models.orm.integrations import Integration

        work_dir = Path(working_clone.working_dir)
        integ_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "IdempotentInteg": {
                    "id": integ_id,
                    "entity_id": "tenant_id",
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/integrations.yaml"])
        working_clone.index.commit("add integration")
        working_clone.remotes.origin.push()

        # Pull twice
        result1 = await sync_service.desktop_sync(confirm_deletes=True)
        assert result1.success is True
        result2 = await sync_service.desktop_sync(confirm_deletes=True)
        assert result2.success is True

        # Should still be exactly one integration with that ID
        from uuid import UUID as UUIDType
        integ_result = await db_session.execute(
            select(Integration).where(Integration.id == UUIDType(integ_id))
        )
        integs = integ_result.scalars().all()
        assert len(integs) == 1

    async def test_pull_reads_legacy_format(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pull from repo with legacy metadata.yaml still works."""
        work_dir = Path(working_clone.working_dir)

        wf_id = str(uuid4())
        wf_dir = work_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        (wf_dir / "git_sync_test_legacy.py").write_text(SAMPLE_WORKFLOW_PY)

        # Write legacy single-file manifest
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "metadata.yaml").write_text(_make_manifest(
            workflows={
                "Legacy Test Workflow": {
                    "id": wf_id,
                    "path": "workflows/git_sync_test_legacy.py",
                    "function_name": "git_sync_test_wf",
                    "type": "workflow",
                }
            }
        ))

        working_clone.index.add([
            "workflows/git_sync_test_legacy.py",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("add legacy format workflow")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True
        assert result.entities_imported > 0

        # Verify workflow imported
        wf_result = await db_session.execute(
            select(Workflow).where(Workflow.id == wf_id)
        )
        wf = wf_result.scalar_one_or_none()
        assert wf is not None
        # Name comes from manifest (source of truth); indexer only sets name
        # on initial registration (when DB field is NULL), not on re-index.
        assert wf.name == "Legacy Test Workflow"

    async def test_pull_integration_preserves_config_values(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pulling integration manifest preserves existing Config values
        that reference IntegrationConfigSchema rows."""
        from uuid import UUID as UUIDType

        from src.models.orm.config import Config
        from src.models.orm.integrations import IntegrationConfigSchema

        work_dir = Path(working_clone.working_dir)
        integ_id = str(uuid4())

        # First pull: create integration with config schema
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "ConfigTestInteg": {
                    "id": integ_id,
                    "config_schema": [
                        {"key": "api_url", "type": "string", "required": True, "position": 0},
                        {"key": "api_key", "type": "secret", "required": True, "position": 1},
                    ],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/integrations.yaml"])
        working_clone.index.commit("add integration")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Manually create Config values (simulating user setting values in UI)
        cs_result = await db_session.execute(
            select(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == UUIDType(integ_id)
            )
        )
        schemas = {cs.key: cs for cs in cs_result.scalars().all()}

        config_api_url = Config(
            integration_id=UUIDType(integ_id),
            organization_id=None,
            key="api_url",
            value={"value": "https://my-instance.example.com"},
            config_type="string",
            config_schema_id=schemas["api_url"].id,
            updated_by="test",
        )
        config_api_key = Config(
            integration_id=UUIDType(integ_id),
            organization_id=None,
            key="api_key",
            value={"value": "super-secret-key-encrypted"},
            config_type="secret",
            config_schema_id=schemas["api_key"].id,
            updated_by="test",
        )
        db_session.add_all([config_api_url, config_api_key])
        await db_session.commit()

        # Second pull: same manifest — config values must survive
        (work_dir / ".bifrost" / "trigger.txt").write_text("trigger re-sync")
        working_clone.index.add([".bifrost/trigger.txt"])
        working_clone.index.commit("trigger re-sync")
        working_clone.remotes.origin.push()

        result2 = await sync_service.desktop_sync(confirm_deletes=True)
        assert result2.success is True

        # Verify Config values still exist
        db_session.expire_all()
        cfg_result = await db_session.execute(
            select(Config).where(Config.integration_id == UUIDType(integ_id))
        )
        configs = {c.key: c for c in cfg_result.scalars().all()}
        assert "api_url" in configs, "api_url Config was destroyed by sync"
        assert configs["api_url"].value == {"value": "https://my-instance.example.com"}
        assert "api_key" in configs, "api_key Config was destroyed by sync"
        assert configs["api_key"].value == {"value": "super-secret-key-encrypted"}

    async def test_pull_integration_preserves_mapping_identity(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pulling integration manifest preserves existing mapping rows (upsert, not recreate)."""
        from uuid import UUID as UUIDType

        from src.models.orm.integrations import IntegrationMapping
        from src.models.orm.organizations import Organization

        work_dir = Path(working_clone.working_dir)
        integ_id = str(uuid4())
        org_id = str(uuid4())

        # Create org in DB (needed for FK)
        org = Organization(id=UUIDType(org_id), name="MappingTestOrg", created_by="test")
        db_session.add(org)
        await db_session.commit()

        # First pull: create integration with mapping
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "MappingTestInteg": {
                    "id": integ_id,
                    "connection_fields": [{"key": "tenant", "label": "Tenant", "managed": True}],
                    "mappings": [
                        {"organization_id": org_id, "entity_id": "tenant-1",
                         "connection_field_overrides": {"tenant": "value-1"}},
                    ],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/integrations.yaml"])
        working_clone.index.commit("add integration")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Get original mapping row ID
        mapping_result = await db_session.execute(
            select(IntegrationMapping).where(
                IntegrationMapping.integration_id == UUIDType(integ_id)
            )
        )
        mapping = mapping_result.scalar_one()
        original_mapping_id = mapping.id

        assert mapping.connection_field_overrides == {"tenant": "value-1"}

        # Update the local override while preserving the existing mapping.
        manifest_path = bifrost_dir / "integrations.yaml"
        manifest_path.write_text(manifest_path.read_text().replace("value-1", "value-2"))
        working_clone.index.add([".bifrost/integrations.yaml"])
        working_clone.index.commit("trigger re-sync")
        working_clone.remotes.origin.push()

        result2 = await sync_service.desktop_sync(confirm_deletes=True)
        assert result2.success is True

        # Verify mapping was preserved (not deleted + re-created)
        db_session.expire_all()
        mapping_result2 = await db_session.execute(
            select(IntegrationMapping).where(
                IntegrationMapping.integration_id == UUIDType(integ_id)
            )
        )
        mapping2 = mapping_result2.scalar_one()
        assert mapping2.connection_field_overrides == {"tenant": "value-2"}
        assert mapping2.entity_id == "tenant-1"
        assert mapping2.id == original_mapping_id, "Mapping was recreated instead of upserted"

    async def test_pull_integration_schema_key_add_remove(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Adding/removing config schema keys via manifest works correctly."""
        from uuid import UUID as UUIDType

        from src.models.orm.config import Config
        from src.models.orm.integrations import IntegrationConfigSchema

        work_dir = Path(working_clone.working_dir)
        integ_id = str(uuid4())
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        # Pull 1: Two keys
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "SchemaTestInteg": {
                    "id": integ_id,
                    "config_schema": [
                        {"key": "keep_me", "type": "string", "required": True, "position": 0},
                        {"key": "remove_me", "type": "string", "required": False, "position": 1},
                    ],
                },
            },
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/integrations.yaml"])
        working_clone.index.commit("initial schema")
        working_clone.remotes.origin.push()
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True

        # Add a Config value for "keep_me"
        cs_result = await db_session.execute(
            select(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == UUIDType(integ_id),
                IntegrationConfigSchema.key == "keep_me",
            )
        )
        keep_schema = cs_result.scalar_one()
        config_val = Config(
            integration_id=UUIDType(integ_id),
            organization_id=None,
            key="keep_me",
            value={"value": "preserved"},
            config_type="string",
            config_schema_id=keep_schema.id,
            updated_by="test",
        )
        db_session.add(config_val)
        await db_session.commit()

        # Pull 2: Remove "remove_me", add "new_key"
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "SchemaTestInteg": {
                    "id": integ_id,
                    "config_schema": [
                        {"key": "keep_me", "type": "string", "required": True, "position": 0},
                        {"key": "new_key", "type": "int", "required": False, "position": 1},
                    ],
                },
            },
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/integrations.yaml"])
        working_clone.index.commit("update schema")
        working_clone.remotes.origin.push()
        result2 = await sync_service.desktop_sync(confirm_deletes=True)
        assert result2.success is True

        # Verify: keep_me config value survived, remove_me schema gone, new_key added
        cs_result2 = await db_session.execute(
            select(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == UUIDType(integ_id)
            ).order_by(IntegrationConfigSchema.position)
        )
        schemas = cs_result2.scalars().all()
        schema_keys = [s.key for s in schemas]
        assert "keep_me" in schema_keys
        assert "new_key" in schema_keys
        assert "remove_me" not in schema_keys

        cfg_result = await db_session.execute(
            select(Config).where(
                Config.integration_id == UUIDType(integ_id),
                Config.key == "keep_me",
            )
        )
        cfg = cfg_result.scalar_one_or_none()
        assert cfg is not None, "keep_me Config value was destroyed"
        assert cfg.value == {"value": "preserved"}


# =============================================================================
# Cross-Instance Manifest Reconciliation
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestCrossInstanceManifestReconciliation:
    """Test that manifest regeneration + commit + pull correctly reconciles
    cross-instance changes to .bifrost/*.yaml files."""

    async def test_config_add_and_delete_requires_explicit_resolution(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
        tmp_path,
    ):
        """Concurrent config changes conflict until one reviewed side is selected."""
        from src.models.orm.config import Config
        from src.models.orm.integrations import Integration

        integration_id = uuid4()
        keep_id = uuid4()
        delete_id = uuid4()
        db_session.add(Integration(
            id=integration_id,
            name="Explicit config resolution",
            is_deleted=False,
        ))
        await db_session.flush()
        db_session.add_all([
            Config(
                id=keep_id,
                key="keep_this",
                value="yes",
                integration_id=integration_id,
                updated_by="git-sync",
            ),
            Config(
                id=delete_id,
                key="delete_this",
                value="remove_me",
                integration_id=integration_id,
                updated_by="git-sync",
            ),
        ])
        workflow = Workflow(
            id=uuid4(),
            name="Explicit config resolution workflow",
            function_name="explicit_config_resolution_wf",
            path="workflows/explicit_config_resolution.py",
            is_active=True,
        )
        db_session.add(workflow)
        await db_session.commit()

        write_entity_to_repo(sync_service._persistent_dir, workflow.path, SAMPLE_WORKFLOW_PY)
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        assert (await sync_service.desktop_commit("initial configs")).success
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success

        working_clone.remotes.origin.pull("main")
        configs_path = Path(working_clone.working_dir) / ".bifrost" / "configs.yaml"
        configs = yaml.safe_load(configs_path.read_text())
        remote_delete_target = next(
            config for config in configs["configs"].values()
            if config["key"] == "delete_this"
        )
        remote_delete_target["value"] = "changed_remotely"
        configs["configs"]["new_from_remote"] = {
            "id": str(uuid4()),
            "key": "new_from_remote",
            "value": "remote",
            "integration_id": str(integration_id),
        }
        configs_path.write_text(yaml.dump(configs, default_flow_style=False, sort_keys=False))
        working_clone.index.add([".bifrost/configs.yaml"])
        working_clone.index.commit("remote config addition")
        working_clone.remotes.origin.push("main")

        await db_session.execute(delete(Config).where(Config.id == delete_id))
        await db_session.commit()
        assert (await sync_service.desktop_commit("local config deletion")).success

        conflict = await sync_service.desktop_sync(confirm_deletes=True)

        assert conflict.success is False
        assert conflict.pull_success is False
        assert [item.path for item in conflict.conflicts] == [".bifrost/configs.yaml"]

        resolved = await sync_service.desktop_resolve({".bifrost/configs.yaml": "ours"})
        assert resolved.success is True
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success

        manifest = read_manifest_from_dir(sync_service._persistent_dir / ".bifrost")
        keys = {config.key for config in manifest.configs.values()}
        assert keys == {"keep_this"}

    async def test_empty_repo_pull_imports_remote_state(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
        tmp_path,
    ):
        """
        Instance A pushes configs/integrations to remote.
        Instance B has empty _repo (post-upgrade), pulls.
        All remote entities should be imported, not deleted.
        """
        from src.models.orm.config import Config
        from src.models.orm.integrations import Integration

        # --- Instance A: Push state with integration + config ---
        clone_dir = Path(working_clone.working_dir)
        (clone_dir / ".bifrost").mkdir(exist_ok=True)

        integ_id = str(uuid4())
        config_id = str(uuid4())

        (clone_dir / ".bifrost" / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "TestRemoteInteg": {
                    "id": integ_id,
                    "entity_id": "tenant_id",
                }
            }
        }, default_flow_style=False))

        (clone_dir / ".bifrost" / "configs.yaml").write_text(yaml.dump({
            "configs": {
                "remote_config": {
                    "id": config_id,
                    "key": "remote_config",
                    "value": "from_remote",
                    "integration_id": integ_id,
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/integrations.yaml", ".bifrost/configs.yaml"])
        working_clone.index.commit("Remote: add integration and config")
        working_clone.remotes.origin.push("main")

        # --- Instance B: Pull from empty _repo ---
        # The sync_service starts with an empty persistent dir (no .bifrost/ files).
        # desktop_sync should regenerate (producing empty manifest), then merge remote.
        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        # Verify the remote entities were imported into DB
        integ_result = await db_session.execute(
            select(Integration).where(Integration.name == "TestRemoteInteg")
        )
        imported_integ = integ_result.scalar_one_or_none()
        assert imported_integ is not None, "Integration should be imported from remote"

        config_result = await db_session.execute(
            select(Config).where(Config.key == "remote_config")
        )
        imported_config = config_result.scalar_one_or_none()
        assert imported_config is not None, "Config should be imported from remote"


# =============================================================================
# Pull Upsert Natural Key Tests
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestPullUpsertNaturalKeys:
    """Test that _import_* methods handle ID mismatches by matching on natural keys."""

    async def test_workflow_import_with_different_id(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """When a workflow exists with (path, function_name) but a different ID,
        the import should update the existing row's ID to match the manifest."""
        # Create a workflow in the DB with ID_A
        id_a = uuid4()
        wf = Workflow(
            id=id_a,
            name="Original",
            function_name="natural_key_test_wf",
            path="workflows/natural_key_test.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write the workflow file to the persistent dir
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/natural_key_test.py",
            SAMPLE_WORKFLOW_PY,
        )

        # Push from "another instance" (working_clone) with same (path, function_name) but ID_B
        id_b = uuid4()
        clone_dir = Path(working_clone.working_dir)

        # Write workflow file
        wf_dir = clone_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        (wf_dir / "natural_key_test.py").write_text(SAMPLE_WORKFLOW_PY)

        # Write manifest with ID_B for the same path+function_name
        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        manifest_content = yaml.dump({
            "workflows": {
                "natural_key_test_wf": {
                    "id": str(id_b),
                    "path": "workflows/natural_key_test.py",
                    "function_name": "natural_key_test_wf",
                    "type": "workflow",
                }
            }
        }, default_flow_style=False, sort_keys=False)
        (bifrost_dir / "metadata.yaml").write_text(manifest_content)

        working_clone.index.add([
            "workflows/natural_key_test.py",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("Add workflow with different ID")
        working_clone.remotes.origin.push("main")

        # Pull — this should NOT raise IntegrityError
        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        # Verify: only one workflow row exists with the manifest's ID (id_b)
        result = await db_session.execute(
            select(Workflow).where(
                Workflow.path == "workflows/natural_key_test.py",
                Workflow.function_name == "natural_key_test_wf",
            )
        )
        rows = result.scalars().all()
        assert len(rows) == 1, f"Expected 1 workflow row, got {len(rows)}"
        assert rows[0].id == id_b, f"Expected manifest ID {id_b}, got {rows[0].id}"

    async def test_workflow_import_keeps_its_identity_suited_to_its_organization(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """A pull that keeps a workflow's organization keeps the identity it runs
        unattended as; a pull that moves it to an organization that identity
        can't serve is refused and changes nothing."""
        from shared.identities import ensure_default_identity
        from src.core.constants import PROVIDER_ORG_ID
        from src.models.orm.organizations import Organization
        from src.models.orm.users import User

        path = "workflows/identity_import_test.py"
        provider_identity = (
            await db_session.execute(
                select(User.id).where(
                    User.organization_id == PROVIDER_ORG_ID, User.identity_kind == "org_default"
                )
            )
        ).scalar_one()
        organization = Organization(id=uuid4(), name="Identity Import Org", is_active=True, created_by="git-sync")
        db_session.add(organization)
        await db_session.flush()
        await ensure_default_identity(db_session, organization)
        wf_id = uuid4()
        db_session.add(Workflow(
            id=wf_id, name="identity_import_wf", function_name="git_sync_test_wf", path=path,
            is_active=True, organization_id=None, run_identity_id=provider_identity,
        ))
        await db_session.commit()
        organization_id = organization.id

        def push(org_id, message: str) -> None:
            clone_dir = Path(working_clone.working_dir)
            (clone_dir / "workflows").mkdir(exist_ok=True)
            (clone_dir / path).write_text(SAMPLE_WORKFLOW_PY)
            (clone_dir / ".bifrost").mkdir(exist_ok=True)
            entry = {"id": str(wf_id), "path": path, "function_name": "git_sync_test_wf", "type": "workflow"}
            if org_id is not None:
                entry["organization_id"] = str(org_id)
            (clone_dir / ".bifrost" / "workflows.yaml").write_text(
                yaml.dump({"workflows": {"identity_import_wf": entry}}, default_flow_style=False)
            )
            working_clone.index.add([path, ".bifrost/workflows.yaml"])
            working_clone.index.commit(message)
            working_clone.remotes.origin.push("main")

        async def stored():
            db_session.expire_all()
            return (
                await db_session.execute(
                    select(Workflow.organization_id, Workflow.run_identity_id).where(Workflow.id == wf_id)
                )
            ).one()

        try:
            push(None, "Workflow stays global")
            kept = await sync_service.desktop_sync(confirm_deletes=True)
            assert kept.success, f"Sync failed: {kept.error}"
            assert tuple(await stored()) == (None, provider_identity)

            push(organization_id, "Workflow moves to a customer organization")
            moved = await sync_service.desktop_sync(confirm_deletes=True)
            assert not moved.success
            assert "run_identity_id" in (moved.error or "")
            assert tuple(await stored()) == (None, provider_identity)
        finally:
            await db_session.execute(delete(Workflow).where(Workflow.id == wf_id))
            await db_session.commit()

    async def test_workspace_sync_leaves_solution_workflow_with_same_path(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """A workspace manifest entry sharing (path, function_name) with a
        Solution-owned workflow becomes its own row; the Solution row keeps its
        id and ownership."""
        from sqlalchemy import insert
        from src.models.orm.solutions import Solution

        path = "workflows/git_sync_test_solution_owned.py"
        solution = Solution(
            id=uuid4(),
            slug=f"git-sync-guard-{uuid4().hex[:8]}",
            name="Git sync guard",
            organization_id=None,
        )
        solution_id = solution.id
        db_session.add(solution)
        await db_session.flush()
        solution_wf_id = uuid4()
        await db_session.execute(insert(Workflow).values(
            id=solution_wf_id,
            name="Solution copy",
            function_name="git_sync_test_wf",
            path=path,
            solution_id=solution_id,
        ))
        await db_session.commit()

        try:
            workspace_wf_id = uuid4()
            clone_dir = Path(working_clone.working_dir)
            (clone_dir / "workflows").mkdir(exist_ok=True)
            (clone_dir / path).write_text(SAMPLE_WORKFLOW_PY)
            (clone_dir / ".bifrost").mkdir(exist_ok=True)
            (clone_dir / ".bifrost" / "workflows.yaml").write_text(yaml.dump({
                "workflows": {
                    "git_sync_test_wf": {
                        "id": str(workspace_wf_id),
                        "path": path,
                        "function_name": "git_sync_test_wf",
                        "type": "workflow",
                    }
                }
            }, default_flow_style=False))
            working_clone.index.add([path, ".bifrost/workflows.yaml"])
            working_clone.index.commit("Add workspace workflow at a Solution path")
            working_clone.remotes.origin.push("main")

            sync_result = await sync_service.desktop_sync(confirm_deletes=True)
            assert sync_result.success, f"Sync failed: {sync_result.error}"

            db_session.expire_all()
            rows = (await db_session.execute(
                select(Workflow.id, Workflow.solution_id).where(Workflow.path == path)
            )).all()
            assert {row.id: row.solution_id for row in rows} == {
                solution_wf_id: solution_id,
                workspace_wf_id: None,
            }
        finally:
            await db_session.execute(delete(Workflow).where(Workflow.path == path))
            await db_session.execute(delete(Solution).where(Solution.id == solution_id))
            await db_session.commit()

    async def test_workspace_prefetch_excludes_solution_owned_rows(
        self,
        db_session: AsyncSession,
    ):
        """Every natural-key map the workspace importer matches against omits
        Solution-owned rows, so no manifest entry can re-key or overwrite one."""
        from src.models.orm.applications import Application
        from src.models.orm.custom_claims import CustomClaim
        from src.models.orm.policy_rule import PolicyRule
        from src.models.orm.solutions import Solution
        from src.models.orm.tables import Table
        from src.services.manifest_import import ManifestResolver

        suffix = uuid4().hex[:8]
        solution = Solution(
            id=uuid4(),
            slug=f"git-sync-prefetch-{suffix}",
            name="Prefetch guard",
            organization_id=None,
        )
        db_session.add(solution)
        await db_session.flush()
        db_session.add_all([
            Workflow(
                name="wf", function_name="wf", path=f"workflows/prefetch_{suffix}.py",
                solution_id=solution.id,
            ),
            Application(name="app", slug=f"prefetch-{suffix}", solution_id=solution.id),
            Table(name=f"prefetch_{suffix}", solution_id=solution.id),
            CustomClaim(name=f"prefetch_{suffix}", query={}, solution_id=solution.id),
            PolicyRule(
                name=f"prefetch_{suffix}", domain="table", body={},
                solution_id=solution.id,
            ),
        ])
        await db_session.flush()

        try:
            cache = await ManifestResolver(db_session)._prefetch_existing_entities()
        finally:
            # This module's cleanup fixture commits; keep the seeded rows out of it.
            await db_session.rollback()

        assert (f"workflows/prefetch_{suffix}.py", "wf") not in cache["wf_by_natural"]
        assert f"prefetch-{suffix}" not in cache["app_by_slug"]
        assert (f"prefetch_{suffix}", None) not in cache["table_by_natural"]
        assert (f"prefetch_{suffix}", None) not in cache["claim_by_natural"]
        assert (f"prefetch_{suffix}", "table", None) not in cache["policy_rule_by_natural"]

    async def test_integration_import_with_different_id(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """When an integration exists with same name but different ID,
        the import should update the existing row's ID to match the manifest."""
        from src.models.orm.integrations import Integration

        # Create integration in DB with ID_A
        id_a = uuid4()
        integ = Integration(id=id_a, name="NaturalKeyTestInteg", is_deleted=False)
        db_session.add(integ)
        await db_session.commit()

        # Push from "another instance" with same name but ID_B
        id_b = uuid4()
        clone_dir = Path(working_clone.working_dir)

        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        manifest_content = yaml.dump({
            "integrations": {
                "NaturalKeyTestInteg": {
                    "id": str(id_b),
                    "entity_id": "tenant_id",
                }
            }
        }, default_flow_style=False, sort_keys=False)
        (bifrost_dir / "metadata.yaml").write_text(manifest_content)

        working_clone.index.add([".bifrost/metadata.yaml"])
        working_clone.index.commit("Add integration with different ID")
        working_clone.remotes.origin.push("main")

        # Pull — should NOT raise IntegrityError
        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        # Verify: one integration with manifest ID
        result = await db_session.execute(
            select(Integration).where(Integration.name == "NaturalKeyTestInteg")
        )
        rows = result.scalars().all()
        assert len(rows) == 1, f"Expected 1 integration, got {len(rows)}"
        assert rows[0].id == id_b, f"Expected manifest ID {id_b}, got {rows[0].id}"

    async def test_integration_import_with_different_id_and_config_schema(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """Regression for #148: integration UUID rewrite + existing config_schema rows
        must not collide with the FK ON UPDATE CASCADE-migrated rows.

        Pre-fix: prefetch cache is keyed on the OLD integration_id. After the
        upsert rewrites the integration's id, the cascade migrates the schema
        rows to the new id, but the cache lookup at the new id returns {},
        the loop falls through to INSERT, and hits a unique violation on
        (integration_id, key).
        """
        from src.models.orm.integrations import Integration, IntegrationConfigSchema

        # Existing integration with config_schema rows under id_a
        id_a = uuid4()
        integ = Integration(id=id_a, name="CascadeSchemaInteg", is_deleted=False)
        db_session.add(integ)
        await db_session.flush()
        db_session.add_all([
            IntegrationConfigSchema(
                integration_id=id_a, key="api_key", type="secret",
                required=True, position=0,
            ),
            IntegrationConfigSchema(
                integration_id=id_a, key="region", type="string",
                required=False, position=1,
            ),
        ])
        await db_session.commit()

        # Manifest references the same integration name with a different UUID,
        # plus the same two schema keys.
        id_b = uuid4()
        clone_dir = Path(working_clone.working_dir)
        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "CascadeSchemaInteg": {
                    "id": str(id_b),
                    "config_schema": [
                        {"key": "api_key", "type": "secret", "required": True, "position": 0},
                        {"key": "region", "type": "string", "required": False, "position": 1},
                    ],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/integrations.yaml"])
        working_clone.index.commit("integration with cross-env id + config schema")
        working_clone.remotes.origin.push("main")

        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        # Integration now has id_b and exactly the two schema rows under id_b.
        integ_rows = (await db_session.execute(
            select(Integration).where(Integration.name == "CascadeSchemaInteg")
        )).scalars().all()
        assert len(integ_rows) == 1
        assert integ_rows[0].id == id_b

        cs_rows = (await db_session.execute(
            select(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == id_b
            ).order_by(IntegrationConfigSchema.position)
        )).scalars().all()
        assert [c.key for c in cs_rows] == ["api_key", "region"]
        # No orphan rows under id_a
        orphans = (await db_session.execute(
            select(IntegrationConfigSchema).where(
                IntegrationConfigSchema.integration_id == id_a
            )
        )).scalars().all()
        assert orphans == []

    async def test_integration_import_with_different_id_and_mapping(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """Same #148 cache-staleness pattern, applied to integration_mappings:
        the unique index is (integration_id, organization_id), and the cache
        key is the OLD integration_id."""
        from src.models.orm.integrations import Integration, IntegrationMapping
        from src.models.orm.organizations import Organization

        org_id = uuid4()
        db_session.add(Organization(id=org_id, name="MappingCascadeOrg", created_by="test"))

        id_a = uuid4()
        db_session.add(Integration(id=id_a, name="CascadeMappingInteg", is_deleted=False))
        await db_session.flush()
        db_session.add(IntegrationMapping(
            integration_id=id_a, organization_id=org_id, entity_id="tenant-a",
        ))
        await db_session.commit()

        id_b = uuid4()
        clone_dir = Path(working_clone.working_dir)
        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "CascadeMappingInteg": {
                    "id": str(id_b),
                    "mappings": [
                        {"organization_id": str(org_id), "entity_id": "tenant-a"},
                    ],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/integrations.yaml"])
        working_clone.index.commit("integration with cross-env id + mapping")
        working_clone.remotes.origin.push("main")

        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        m_rows = (await db_session.execute(
            select(IntegrationMapping).where(
                IntegrationMapping.integration_id == id_b
            )
        )).scalars().all()
        assert len(m_rows) == 1
        assert m_rows[0].entity_id == "tenant-a"
        assert m_rows[0].organization_id == org_id

    async def test_integration_import_with_different_id_and_config(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """Same #148 cache-staleness pattern, applied to configs that
        reference the integration. The Config unique index is
        (integration_id, organization_id, key); after CASCADE the existing
        config row sits at the new integ_id, so a fresh INSERT collides."""
        from src.models.orm.config import Config
        from src.models.orm.integrations import Integration

        id_a = uuid4()
        db_session.add(Integration(id=id_a, name="CascadeConfigInteg", is_deleted=False))
        await db_session.flush()
        cfg_id = uuid4()
        db_session.add(Config(
            id=cfg_id, key="api_url", value={"value": "https://old.example.com"},
            integration_id=id_a, organization_id=None,
            updated_by="test",
        ))
        await db_session.commit()

        id_b = uuid4()
        clone_dir = Path(working_clone.working_dir)
        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "CascadeConfigInteg": {
                    "id": str(id_b),
                },
            },
        }, default_flow_style=False))
        # Manifest carries the same config under the NEW integ_id (cross-env
        # parent rewrite is the trigger for the cache-staleness bug here).
        new_cfg_id = uuid4()
        (bifrost_dir / "configs.yaml").write_text(yaml.dump({
            "configs": {
                "api_url": {
                    "id": str(new_cfg_id),
                    "key": "api_url",
                    "config_type": "string",
                    "value": {"value": "https://new.example.com"},
                    "integration_id": str(id_b),
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([
            ".bifrost/integrations.yaml",
            ".bifrost/configs.yaml",
        ])
        working_clone.index.commit("integration with cross-env id + config")
        working_clone.remotes.origin.push("main")

        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        cfg_rows = (await db_session.execute(
            select(Config).where(
                Config.key == "api_url",
                Config.integration_id == id_b,
            )
        )).scalars().all()
        assert len(cfg_rows) == 1, f"Expected 1 config row under integ id_b, got {len(cfg_rows)}"
        assert cfg_rows[0].value == {"value": "https://new.example.com"}
        # And nothing left under the old integ id (CASCADE moved them all)
        orphans = (await db_session.execute(
            select(Config).where(Config.integration_id == id_a)
        )).scalars().all()
        assert orphans == []

    async def test_app_import_with_different_id(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """When an app exists with same slug but different ID,
        the import should update the existing row's ID to match the manifest."""
        from src.models.orm.applications import Application

        # Create app in DB with ID_A
        id_a = uuid4()
        app = Application(
            id=id_a, name="Natural Key App", slug="natural-key-app",
            organization_id=None,
            repo_path="apps/natural-key-app",
        )
        db_session.add(app)
        await db_session.commit()

        # Push from "another instance" with same slug but ID_B
        id_b = uuid4()
        clone_dir = Path(working_clone.working_dir)

        # Write app layout file
        app_dir = clone_dir / "apps" / "natural-key-app"
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "_layout.tsx").write_text("export default function Layout({ children }) { return <>{children}</>; }\n")

        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        manifest_content = yaml.dump({
            "apps": {
                "natural-key-app": {
                    "id": str(id_b),
                    "path": "apps/natural-key-app",
                    "slug": "natural-key-app",
                    "name": "Natural Key App Updated",
                    "description": "Updated from remote",
                }
            }
        }, default_flow_style=False, sort_keys=False)
        (bifrost_dir / "metadata.yaml").write_text(manifest_content)

        working_clone.index.add([
            "apps/natural-key-app/_layout.tsx",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("Add app with different ID")
        working_clone.remotes.origin.push("main")

        # Pull — should NOT raise IntegrityError
        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        # Verify: one app with manifest ID
        result = await db_session.execute(
            select(Application).where(Application.slug == "natural-key-app")
        )
        rows = result.scalars().all()
        assert len(rows) == 1, f"Expected 1 app, got {len(rows)}"
        assert rows[0].id == id_b, f"Expected manifest ID {id_b}, got {rows[0].id}"

    async def test_config_import_with_different_id(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """When a config exists with same (integration_id, org_id, key) but different ID,
        the import should update the existing row's ID to match the manifest."""
        from src.models.orm.config import Config
        from src.models.orm.integrations import Integration

        # Create integration first (needed for FK)
        integ_id = uuid4()
        integ = Integration(id=integ_id, name="ConfigTestInteg", is_deleted=False)
        db_session.add(integ)
        await db_session.flush()

        # Create config in DB with ID_A
        id_a = uuid4()
        cfg = Config(
            id=id_a, key="natural_key_cfg", value={"test": True},
            integration_id=integ_id, updated_by="test",
        )
        db_session.add(cfg)
        await db_session.commit()

        # Push from "another instance" with same natural key but ID_B
        id_b = uuid4()
        clone_dir = Path(working_clone.working_dir)

        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        manifest_content = yaml.dump({
            "integrations": {
                "ConfigTestInteg": {
                    "id": str(integ_id),
                    "entity_id": "tenant_id",
                }
            },
            "configs": {
                "natural_key_cfg": {
                    "id": str(id_b),
                    "key": "natural_key_cfg",
                    "integration_id": str(integ_id),
                    "config_type": "string",
                    "value": {"test": True, "updated": True},
                }
            }
        }, default_flow_style=False, sort_keys=False)
        (bifrost_dir / "metadata.yaml").write_text(manifest_content)

        working_clone.index.add([".bifrost/metadata.yaml"])
        working_clone.index.commit("Add config with different ID")
        working_clone.remotes.origin.push("main")

        # Pull — should NOT raise IntegrityError
        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        # Verify: one config row with manifest ID
        result = await db_session.execute(
            select(Config).where(
                Config.key == "natural_key_cfg",
                Config.integration_id == integ_id,
            )
        )
        rows = result.scalars().all()
        assert len(rows) == 1, f"Expected 1 config, got {len(rows)}"
        assert rows[0].id == id_b, f"Expected manifest ID {id_b}, got {rows[0].id}"

    async def test_event_subscription_import_with_different_id(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """When an event subscription exists with same (event_source_id, workflow_id)
        but different ID, the import should update the existing row."""
        from src.models.orm.events import EventSource, EventSubscription

        # Create a workflow (needed for FK)
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id, name="SubTestWF", function_name="sub_test_wf",
            path="workflows/sub_test.py", is_active=True,
        )
        db_session.add(wf)

        # Create event source
        es_id = uuid4()
        es = EventSource(
            id=es_id, name="SubTestSource", source_type="schedule",
            is_active=True, created_by="test",
        )
        db_session.add(es)

        # Create subscription with ID_A
        sub_id_a = uuid4()
        sub = EventSubscription(
            id=sub_id_a, event_source_id=es_id, workflow_id=wf_id,
            is_active=True, created_by="test",
        )
        db_session.add(sub)
        await db_session.commit()

        # Push from "another instance" with same (event_source_id, workflow_id) but ID_B
        sub_id_b = uuid4()
        clone_dir = Path(working_clone.working_dir)

        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        # Need workflow file + manifest for the pull to work
        wf_dir = clone_dir / "workflows"
        wf_dir.mkdir(exist_ok=True)
        (wf_dir / "sub_test.py").write_text(SAMPLE_WORKFLOW_PY)

        # Write persistent workflow file too
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/sub_test.py",
            SAMPLE_WORKFLOW_PY,
        )

        manifest_content = yaml.dump({
            "workflows": {
                "sub_test_wf": {
                    "id": str(wf_id),
                    "path": "workflows/sub_test.py",
                    "function_name": "sub_test_wf",
                    "type": "workflow",
                }
            },
            "events": {
                str(es_id): {
                    "id": str(es_id),
                    "source_type": "schedule",
                    "is_active": True,
                    "cron_expression": "0 * * * *",
                    "subscriptions": [
                        {
                            "id": str(sub_id_b),
                            "workflow_id": str(wf_id),
                            "is_active": True,
                        }
                    ],
                }
            },
        }, default_flow_style=False, sort_keys=False)
        (bifrost_dir / "metadata.yaml").write_text(manifest_content)

        working_clone.index.add([
            "workflows/sub_test.py",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("Add event subscription with different ID")
        working_clone.remotes.origin.push("main")

        # Pull — should NOT raise IntegrityError
        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        # Verify: one subscription with manifest ID
        result = await db_session.execute(
            select(EventSubscription).where(
                EventSubscription.event_source_id == es_id,
                EventSubscription.workflow_id == wf_id,
            )
        )
        rows = result.scalars().all()
        assert len(rows) == 1, f"Expected 1 subscription, got {len(rows)}"
        assert rows[0].id == sub_id_b, f"Expected manifest ID {sub_id_b}, got {rows[0].id}"

    async def test_app_import_custom_repo_path(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """Importing an app at a non-apps/{slug} path should preserve the canonical repo_path."""
        clone_dir = Path(working_clone.working_dir)

        app_id = uuid4()
        # App lives at a custom path, NOT apps/{slug}
        custom_path = "custom/team/dashboard"
        app_dir = clone_dir / custom_path
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "_layout.tsx").write_text("export default function Layout({ children }) { return <>{children}</>; }\n")

        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        manifest_content = yaml.dump({
            "apps": {
                "team-dashboard": {
                    "id": str(app_id),
                    "path": custom_path,
                    "slug": "team-dashboard",
                    "name": "Team Dashboard",
                    "description": "Custom path app",
                }
            }
        }, default_flow_style=False, sort_keys=False)
        (bifrost_dir / "metadata.yaml").write_text(manifest_content)

        working_clone.index.add([
            f"{custom_path}/_layout.tsx",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("Add app at custom path")
        working_clone.remotes.origin.push("main")

        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        # Verify: repo_path is the custom path, not apps/{slug}
        from src.models.orm.applications import Application
        result = await db_session.execute(
            select(Application).where(Application.slug == "team-dashboard")
        )
        app = result.scalar_one_or_none()
        assert app is not None, "App not imported"
        assert app.repo_path == custom_path, (
            f"Expected repo_path='{custom_path}', got '{app.repo_path}'"
        )

    async def test_app_import_underscore_in_slug(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        """Importing an app whose slug contains _ (SQL LIKE wildcard) should work correctly."""
        clone_dir = Path(working_clone.working_dir)

        app_id = uuid4()
        slug = "my_app"
        app_dir = clone_dir / "apps" / slug
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "_layout.tsx").write_text("export default function Layout({ children }) { return <>{children}</>; }\n")

        bifrost_dir = clone_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        manifest_content = yaml.dump({
            "apps": {
                slug: {
                    "id": str(app_id),
                    "path": f"apps/{slug}",
                    "slug": slug,
                    "name": "My Underscore App",
                    "description": "Has underscores in slug",
                }
            }
        }, default_flow_style=False, sort_keys=False)
        (bifrost_dir / "metadata.yaml").write_text(manifest_content)

        working_clone.index.add([
            f"apps/{slug}/_layout.tsx",
            ".bifrost/metadata.yaml",
        ])
        working_clone.index.commit("Add app with underscore slug")
        working_clone.remotes.origin.push("main")

        sync_result = await sync_service.desktop_sync(confirm_deletes=True)
        assert sync_result.success, f"Sync failed: {sync_result.error}"

        from src.models.orm.applications import Application
        result = await db_session.execute(
            select(Application).where(Application.slug == slug)
        )
        app = result.scalar_one_or_none()
        assert app is not None, "App not imported"
        assert app.repo_path == f"apps/{slug}"


# =============================================================================
# Organization & Role Import Tests
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestOrgImport:
    """Organizations: CREATE / UPDATE / RENAME / DEACTIVATE."""

    async def test_create_org(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Org in manifest, not in DB → created, with its default identity."""
        from uuid import UUID

        from src.models.orm.organizations import Organization
        from src.models.orm.users import User

        org_id = str(uuid4())
        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": org_id, "name": "TestOrg"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/organizations.yaml"])
        working_clone.index.commit("Add org")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success, f"Sync failed: {result.error}"

        org = await db_session.get(Organization, org_id)
        assert org is not None, "Org not created"
        assert org.name == "TestOrg"
        assert org.is_active is True
        identity_kinds = (
            await db_session.scalars(
                select(User.identity_kind).where(
                    User.organization_id == UUID(org_id), User.identity_kind.is_not(None)
                )
            )
        ).all()
        assert identity_kinds == ["org_default"], "Imported org has its default identity"

    async def test_update_org_by_id_rename(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Org exists by ID, manifest has new name → name updated."""
        from src.models.orm.organizations import Organization

        org_id = uuid4()
        db_session.add(Organization(id=org_id, name="OldName", is_active=True, created_by="git-sync"))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": str(org_id), "name": "NewName"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/organizations.yaml"])
        working_clone.index.commit("Rename org")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        row = (await db_session.execute(
            select(Organization).where(Organization.id == org_id)
        )).scalar_one()
        assert row.name == "NewName"

    async def test_update_org_by_name_new_id(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Org exists by name with different UUID → ID updated (cross-env),
        and its accounts (here its default identity) follow it."""
        from shared.identities import ensure_default_identity
        from src.models.orm.organizations import Organization
        from src.models.orm.users import User

        old_id = uuid4()
        new_id = uuid4()
        organization = Organization(id=old_id, name="SharedOrg", is_active=True, created_by="git-sync")
        db_session.add(organization)
        await db_session.flush()
        identity_id = (await ensure_default_identity(db_session, organization)).id
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": str(new_id), "name": "SharedOrg"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/organizations.yaml"])
        working_clone.index.commit("Cross-env org")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        row = (await db_session.execute(
            select(Organization).where(Organization.id == new_id)
        )).scalar_one_or_none()
        assert row is not None, "Org should have new ID"
        assert row.name == "SharedOrg"
        identity_org = (
            await db_session.execute(select(User.organization_id).where(User.id == identity_id))
        ).scalar_one()
        assert identity_org == new_id

    async def test_org_preserves_domain(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Org exists with domain/settings, manifest only has id+name → preserved."""
        from src.models.orm.organizations import Organization

        org_id = uuid4()
        db_session.add(Organization(
            id=org_id, name="DomainOrg", domain="example.com",
            is_active=True, is_provider=False, settings={"key": "val"},
            created_by="git-sync",
        ))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": str(org_id), "name": "DomainOrg"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/organizations.yaml"])
        working_clone.index.commit("Preserve domain")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        row = (await db_session.execute(
            select(Organization).where(Organization.id == org_id)
        )).scalar_one()
        assert row.domain == "example.com", "Domain should be preserved"
        assert row.is_provider is False, "is_provider should be preserved"
        assert row.settings == {"key": "val"}, "Settings should be preserved"

    async def test_org_idempotent(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Same manifest pulled twice → no errors, same state."""
        org_id = str(uuid4())
        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": org_id, "name": "IdempotentOrg"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/organizations.yaml"])
        working_clone.index.commit("Idempotent org")
        working_clone.remotes.origin.push("main")

        r1 = await sync_service.desktop_sync(confirm_deletes=True)
        assert r1.success
        r2 = await sync_service.desktop_sync(confirm_deletes=True)
        assert r2.success

    async def test_deactivate_removed_org(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Org in DB (is_active=True, created_by=git-sync), not in manifest → is_active=False.
        The provider organization is never in a manifest and stays active."""
        from src.core.constants import PROVIDER_ORG_ID
        from src.models.orm.organizations import Organization

        org_id = uuid4()
        keep_id = uuid4()
        db_session.add(Organization(id=org_id, name="ToDeactivate", is_active=True, created_by="git-sync"))
        db_session.add(Organization(id=keep_id, name="KeepOrg", is_active=True, created_by="git-sync"))
        await db_session.commit()

        # Manifest only has keep_id
        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": str(keep_id), "name": "KeepOrg"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/organizations.yaml"])
        working_clone.index.commit("Remove org")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        deactivated = (await db_session.execute(
            select(Organization).where(Organization.id == org_id)
        )).scalar_one()
        assert deactivated.is_active is False

        kept = (await db_session.execute(
            select(Organization).where(Organization.id == keep_id)
        )).scalar_one()
        assert kept.is_active is True

        provider = (await db_session.execute(
            select(Organization).where(Organization.id == PROVIDER_ORG_ID)
        )).scalar_one()
        assert provider.is_active is True

    async def test_reactivate_org(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Org in DB (is_active=False), appears in manifest → is_active=True."""
        from src.models.orm.organizations import Organization

        org_id = uuid4()
        db_session.add(Organization(id=org_id, name="Reactivate", is_active=False, created_by="git-sync"))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": str(org_id), "name": "Reactivate"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/organizations.yaml"])
        working_clone.index.commit("Reactivate org")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        row = (await db_session.execute(
            select(Organization).where(Organization.id == org_id)
        )).scalar_one()
        assert row.is_active is True


@pytest.mark.e2e
@pytest.mark.asyncio
class TestRoleImport:
    """Roles: CREATE / UPDATE / RENAME / DEACTIVATE."""

    async def test_create_role(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Role in manifest → created."""
        from src.models.orm.users import Role

        role_id = str(uuid4())
        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [{"id": role_id, "name": "TestRole"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/roles.yaml"])
        working_clone.index.commit("Add role")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        row = (await db_session.execute(
            select(Role).where(Role.id == role_id)
        )).scalar_one_or_none()
        assert row is not None
        assert row.name == "TestRole"

    async def test_update_role_by_id_rename(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Role exists by ID, new name → name updated."""
        from src.models.orm.users import Role

        role_id = uuid4()
        db_session.add(Role(id=role_id, name="OldRole", created_by="git-sync"))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [{"id": str(role_id), "name": "RenamedRole"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/roles.yaml"])
        working_clone.index.commit("Rename role")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        row = (await db_session.execute(
            select(Role).where(Role.id == role_id)
        )).scalar_one()
        assert row.name == "RenamedRole"

    async def test_update_role_by_name_new_id(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Role exists by name, different UUID → ID updated."""
        from src.models.orm.users import Role

        old_id = uuid4()
        new_id = uuid4()
        db_session.add(Role(id=old_id, name="SharedRole", created_by="git-sync"))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [{"id": str(new_id), "name": "SharedRole"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/roles.yaml"])
        working_clone.index.commit("Cross-env role")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        row = (await db_session.execute(
            select(Role).where(Role.id == new_id)
        )).scalar_one_or_none()
        assert row is not None
        assert row.name == "SharedRole"

    async def test_role_preserves_description(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Role exists with a description → preserved on pull.

        Roles aren't portable manifest content: the manifest carries only
        identity (id/name), never `role_permissions` grants (R2b removed the
        old free-form `permissions` JSONB this test used to check)."""
        from src.models.orm.users import Role

        role_id = uuid4()
        db_session.add(Role(
            id=role_id, name="PermRole", created_by="git-sync",
            description="Important role",
        ))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [{"id": str(role_id), "name": "PermRole"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/roles.yaml"])
        working_clone.index.commit("Preserve description")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        row = (await db_session.execute(
            select(Role).where(Role.id == role_id)
        )).scalar_one()
        assert row.description == "Important role"

    async def test_delete_removed_role(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Role in DB not in manifest → deleted."""
        from src.models.orm.users import Role

        role_id = uuid4()
        keep_id = uuid4()
        db_session.add(Role(id=role_id, name="ToDeleteRole", created_by="git-sync"))
        db_session.add(Role(id=keep_id, name="KeepRole", created_by="git-sync"))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [{"id": str(keep_id), "name": "KeepRole"}]
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/roles.yaml"])
        working_clone.index.commit("Remove role")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        deleted = (await db_session.execute(
            select(Role).where(Role.id == role_id)
        )).scalar_one_or_none()
        assert deleted is None

        kept = (await db_session.execute(
            select(Role).where(Role.id == keep_id)
        )).scalar_one_or_none()
        assert kept is not None


@pytest.mark.e2e
@pytest.mark.asyncio
class TestRoleAssignmentSync:
    """Junction tables: ADD / REMOVE / FULL REPLACE."""

    async def test_workflow_role_assignment_created(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Workflow with roles:[A,B] → workflow_roles has A,B."""
        from src.models.orm.users import Role
        from src.models.orm.workflow_roles import WorkflowRole

        role_a = uuid4()
        role_b = uuid4()
        db_session.add(Role(id=role_a, name="RoleA", created_by="git-sync"))
        db_session.add(Role(id=role_b, name="RoleB", created_by="git-sync"))
        await db_session.commit()

        wf_id = str(uuid4())
        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        # Write workflow file
        wf_path = work_dir / "workflows" / "role_test.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        # Write manifest with roles
        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [
                {"id": str(role_a), "name": "RoleA"},
                {"id": str(role_b), "name": "RoleB"},
            ]
        }, default_flow_style=False))
        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "role_test_wf": {
                    "id": wf_id,
                    "path": "workflows/role_test.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                    "roles": [str(role_a), str(role_b)],
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/role_test.py",
            ".bifrost/roles.yaml",
            ".bifrost/workflows.yaml",
        ])
        working_clone.index.commit("Add workflow with roles")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success, f"Sync failed: {result.error}"

        # Check junction table
        rows = (await db_session.execute(
            select(WorkflowRole.role_id).where(WorkflowRole.workflow_id == wf_id)
        )).all()
        assigned_role_ids = {row[0] for row in rows}
        assert role_a in assigned_role_ids
        assert role_b in assigned_role_ids

    async def test_workflow_role_assignment_removed(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Existing roles A,B, manifest has only A → B removed."""
        from src.models.orm.users import Role
        from src.models.orm.workflow_roles import WorkflowRole

        role_a = uuid4()
        role_b = uuid4()
        wf_id = uuid4()

        db_session.add(Role(id=role_a, name="KeepRA", created_by="git-sync"))
        db_session.add(Role(id=role_b, name="RemoveRB", created_by="git-sync"))
        db_session.add(Workflow(
            id=wf_id, name="role_removal_wf", function_name="git_sync_test",
            path="workflows/role_removal.py", is_active=True,
        ))
        await db_session.flush()

        # Pre-assign both roles
        db_session.add(WorkflowRole(workflow_id=wf_id, role_id=role_a, assigned_by="test"))
        db_session.add(WorkflowRole(workflow_id=wf_id, role_id=role_b, assigned_by="test"))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        wf_path = work_dir / "workflows" / "role_removal.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [
                {"id": str(role_a), "name": "KeepRA"},
                {"id": str(role_b), "name": "RemoveRB"},
            ]
        }, default_flow_style=False))
        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "role_removal_wf": {
                    "id": str(wf_id),
                    "path": "workflows/role_removal.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                    "roles": [str(role_a)],  # Only A
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/role_removal.py",
            ".bifrost/roles.yaml",
            ".bifrost/workflows.yaml",
        ])
        working_clone.index.commit("Remove role B from workflow")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        rows = (await db_session.execute(
            select(WorkflowRole.role_id).where(WorkflowRole.workflow_id == wf_id)
        )).all()
        assigned = {row[0] for row in rows}
        assert role_a in assigned
        assert role_b not in assigned

    async def test_workflow_all_roles_removed_when_manifest_roles_empty(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Existing roles A,B; manifest workflow has roles:[] → BOTH removed.

        Regression for B3: the git-sync resolver gated SyncRoles on a truthy
        roles list, so emptying a manifest entry's roles silently left the old
        bindings in place — diverging from install deploy, which full-syncs roles
        (empty list clears them). git-sync always serializes `roles` (the model
        default is []), so a present-and-empty list reliably means "no roles".
        """
        from src.models.orm.users import Role
        from src.models.orm.workflow_roles import WorkflowRole

        role_a = uuid4()
        role_b = uuid4()
        wf_id = uuid4()

        db_session.add(Role(id=role_a, name="EmptyClearRA", created_by="git-sync"))
        db_session.add(Role(id=role_b, name="EmptyClearRB", created_by="git-sync"))
        db_session.add(Workflow(
            id=wf_id, name="role_empty_wf", function_name="git_sync_test",
            path="workflows/role_empty.py", is_active=True,
        ))
        await db_session.flush()
        db_session.add(WorkflowRole(workflow_id=wf_id, role_id=role_a, assigned_by="test"))
        db_session.add(WorkflowRole(workflow_id=wf_id, role_id=role_b, assigned_by="test"))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        wf_path = work_dir / "workflows" / "role_empty.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [
                {"id": str(role_a), "name": "EmptyClearRA"},
                {"id": str(role_b), "name": "EmptyClearRB"},
            ]
        }, default_flow_style=False))
        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "role_empty_wf": {
                    "id": str(wf_id),
                    "path": "workflows/role_empty.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                    "roles": [],  # all roles removed
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/role_empty.py",
            ".bifrost/roles.yaml",
            ".bifrost/workflows.yaml",
        ])
        working_clone.index.commit("Empty workflow roles")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        rows = (await db_session.execute(
            select(WorkflowRole.role_id).where(WorkflowRole.workflow_id == wf_id)
        )).all()
        assert {row[0] for row in rows} == set(), "empty manifest roles must clear all bindings"

    async def test_form_role_assignment_synced(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Form with roles → form_roles synced."""
        from src.models.orm.forms import FormRole
        from src.models.orm.users import Role

        role_id = uuid4()
        db_session.add(Role(id=role_id, name="FormRole", created_by="git-sync"))
        await db_session.commit()

        wf_id = uuid4()
        form_id = str(uuid4())
        org_id = uuid4()

        # Create supporting entities
        db_session.add(Workflow(
            id=wf_id, name="form_role_wf", function_name="git_sync_test",
            path="workflows/form_role.py", is_active=True,
        ))
        from src.models.orm.organizations import Organization
        db_session.add(Organization(id=org_id, name="FormRoleOrg", is_active=True, created_by="git-sync"))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        # Write workflow file
        wf_path = work_dir / "workflows" / "form_role.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": str(org_id), "name": "FormRoleOrg"}]
        }, default_flow_style=False))
        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [{"id": str(role_id), "name": "FormRole"}]
        }, default_flow_style=False))
        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "form_role_wf": {
                    "id": str(wf_id),
                    "path": "workflows/form_role.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "forms.yaml").write_text(yaml.dump({
            "forms": {
                "RoleForm": {
                    "id": form_id,
                    "name": "RoleForm",
                    "workflow_id": str(wf_id),
                    "organization_id": str(org_id),
                    "roles": [str(role_id)],
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/form_role.py",
            ".bifrost/organizations.yaml",
            ".bifrost/roles.yaml",
            ".bifrost/workflows.yaml",
            ".bifrost/forms.yaml",
        ])
        working_clone.index.commit("Add form with role")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success, f"Sync failed: {result.error}"

        rows = (await db_session.execute(
            select(FormRole.role_id).where(FormRole.form_id == form_id)
        )).all()
        assert {row[0] for row in rows} == {role_id}


@pytest.mark.e2e
@pytest.mark.asyncio
class TestImportOrder:
    """Dependency chain correctness."""

    async def test_event_sub_workflow_ref_by_path(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Subscription workflow_id is path::func → resolves."""
        from src.models.orm.events import EventSubscription

        wf_id = str(uuid4())
        es_id = str(uuid4())
        sub_id = str(uuid4())

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        # Write workflow file so it's included in manifest
        wf_path = work_dir / "workflows" / "path_ref.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "path_ref_wf": {
                    "id": wf_id,
                    "path": "workflows/path_ref.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "events.yaml").write_text(yaml.dump({
            "events": {
                "PathRefSource": {
                    "id": es_id,
                    "source_type": "schedule",
                    "is_active": True,
                    "cron_expression": "0 * * * *",
                    "subscriptions": [{
                        "id": sub_id,
                        "workflow_id": "workflows/path_ref.py::git_sync_test",
                        "is_active": True,
                    }],
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/path_ref.py",
            ".bifrost/workflows.yaml",
            ".bifrost/events.yaml",
        ])
        working_clone.index.commit("Event sub with path ref")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success, f"Sync failed: {result.error}"

        sub = (await db_session.execute(
            select(EventSubscription).where(EventSubscription.id == sub_id)
        )).scalar_one_or_none()
        assert sub is not None, "Subscription not created"
        assert str(sub.workflow_id) == wf_id

    async def test_event_sub_workflow_ref_by_name(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Subscription workflow_id is workflow name → resolves."""
        from src.models.orm.events import EventSubscription

        wf_id = str(uuid4())
        es_id = str(uuid4())
        sub_id = str(uuid4())

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        # Write workflow file so it's included in manifest
        wf_path = work_dir / "workflows" / "name_ref.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "name_ref_wf": {
                    "id": wf_id,
                    "path": "workflows/name_ref.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "events.yaml").write_text(yaml.dump({
            "events": {
                "NameRefSource": {
                    "id": es_id,
                    "source_type": "schedule",
                    "is_active": True,
                    "cron_expression": "0 * * * *",
                    "subscriptions": [{
                        "id": sub_id,
                        "workflow_id": "name_ref_wf",
                        "is_active": True,
                    }],
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/name_ref.py",
            ".bifrost/workflows.yaml",
            ".bifrost/events.yaml",
        ])
        working_clone.index.commit("Event sub with name ref")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success, f"Sync failed: {result.error}"

        sub = (await db_session.execute(
            select(EventSubscription).where(EventSubscription.id == sub_id)
        )).scalar_one_or_none()
        assert sub is not None
        assert str(sub.workflow_id) == wf_id

    async def test_event_sub_workflow_ref_missing(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Subscription references nonexistent workflow → graceful skip."""
        from src.models.orm.events import EventSubscription

        es_id = str(uuid4())
        sub_id = str(uuid4())

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        (bifrost_dir / "events.yaml").write_text(yaml.dump({
            "events": {
                "MissingWFSource": {
                    "id": es_id,
                    "source_type": "schedule",
                    "is_active": True,
                    "cron_expression": "0 * * * *",
                    "subscriptions": [{
                        "id": sub_id,
                        "workflow_id": "nonexistent_workflow",
                        "is_active": True,
                    }],
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/events.yaml"])
        working_clone.index.commit("Event sub with missing wf")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success, "Pull should succeed even with missing workflow ref"

        sub = (await db_session.execute(
            select(EventSubscription).where(EventSubscription.id == sub_id)
        )).scalar_one_or_none()
        assert sub is None, "Subscription should be skipped when workflow not found"

    async def test_full_manifest_all_entity_types(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Manifest with org, role, workflow, integration, config, app, table,
        event source, form, agent — all cross-referenced — single pull succeeds."""
        from src.models.orm.organizations import Organization
        from src.models.orm.tables import Table
        from src.models.orm.applications import Application

        org_id = str(uuid4())
        role_id = str(uuid4())
        wf_id = str(uuid4())
        integ_id = str(uuid4())
        config_id = str(uuid4())
        app_id = str(uuid4())
        table_id = str(uuid4())
        es_id = str(uuid4())
        sub_id = str(uuid4())
        form_id = str(uuid4())
        agent_id = str(uuid4())

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        # Write workflow file
        wf_path = work_dir / "workflows" / "full_test.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        # Write app layout file
        app_dir = work_dir / "apps" / "fullapp"
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "_layout.tsx").write_text("export default function Layout({ children }) { return <>{children}</>; }\n")

        # Write all manifest files
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": org_id, "name": "FullOrg"}]
        }, default_flow_style=False))
        (bifrost_dir / "roles.yaml").write_text(yaml.dump({
            "roles": [{"id": role_id, "name": "FullRole"}]
        }, default_flow_style=False))
        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "full_test_wf": {
                    "id": wf_id,
                    "path": "workflows/full_test.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                    "organization_id": org_id,
                    "roles": [role_id],
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "integrations.yaml").write_text(yaml.dump({
            "integrations": {
                "TestFullInteg": {
                    "id": integ_id,
                    "config_schema": [],
                    "mappings": [],
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "configs.yaml").write_text(yaml.dump({
            "configs": {
                "full_cfg": {
                    "id": config_id,
                    "integration_id": integ_id,
                    "key": "full_test_key",
                    "config_type": "string",
                    "organization_id": org_id,
                    "value": "test_value",
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "apps.yaml").write_text(yaml.dump({
            "apps": {
                "fullapp": {
                    "id": app_id,
                    "path": "apps/fullapp",
                    "slug": "fullapp",
                    "name": "FullTestApp",
                    "organization_id": org_id,
                    "roles": [role_id],
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "tables.yaml").write_text(yaml.dump({
            "tables": {
                "FullTable": {
                    "id": table_id,
                    "organization_id": org_id,
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "events.yaml").write_text(yaml.dump({
            "events": {
                "FullEventSource": {
                    "id": es_id,
                    "source_type": "schedule",
                    "is_active": True,
                    "cron_expression": "0 * * * *",
                    "organization_id": org_id,
                    "subscriptions": [{
                        "id": sub_id,
                        "workflow_id": wf_id,
                        "is_active": True,
                    }],
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "forms.yaml").write_text(yaml.dump({
            "forms": {
                "FullTestForm": {
                    "id": form_id,
                    "name": "FullTestForm",
                    "workflow_id": wf_id,
                    "organization_id": org_id,
                    "roles": [role_id],
                }
            }
        }, default_flow_style=False))
        (bifrost_dir / "agents.yaml").write_text(yaml.dump({
            "agents": {
                "FullTestAgent": {
                    "id": agent_id,
                    "name": "FullTestAgent",
                    "system_prompt": "test",
                    "tool_ids": [wf_id],
                    "organization_id": org_id,
                    "roles": [role_id],
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/full_test.py",
            "apps/fullapp/_layout.tsx",
            ".bifrost/organizations.yaml",
            ".bifrost/roles.yaml",
            ".bifrost/workflows.yaml",
            ".bifrost/integrations.yaml",
            ".bifrost/configs.yaml",
            ".bifrost/apps.yaml",
            ".bifrost/tables.yaml",
            ".bifrost/events.yaml",
            ".bifrost/forms.yaml",
            ".bifrost/agents.yaml",
        ])
        working_clone.index.commit("Full manifest")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success, f"Sync failed: {result.error}"

        # Verify key entities exist
        org = await db_session.get(Organization, org_id)
        assert org is not None, "Org not created"

        app = (await db_session.execute(
            select(Application).where(Application.id == app_id)
        )).scalar_one_or_none()
        assert app is not None, "App not created"

        table = (await db_session.execute(
            select(Table).where(Table.id == table_id)
        )).scalar_one_or_none()
        assert table is not None, "Table not created"


@pytest.mark.e2e
@pytest.mark.asyncio
class TestEventSourceNameFix:
    """Event source name = manifest dict key, not UUID."""

    async def test_event_source_name_from_manifest_key(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """EventSource name = manifest dict key, not UUID."""
        from src.models.orm.events import EventSource

        es_id = str(uuid4())

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        (bifrost_dir / "events.yaml").write_text(yaml.dump({
            "events": {
                "My Cron Source": {
                    "id": es_id,
                    "source_type": "schedule",
                    "is_active": True,
                    "cron_expression": "0 * * * *",
                    "subscriptions": [],
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/events.yaml"])
        working_clone.index.commit("Event source name test")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        row = (await db_session.execute(
            select(EventSource).where(EventSource.id == es_id)
        )).scalar_one_or_none()
        assert row is not None
        assert row.name == "My Cron Source", f"Expected 'My Cron Source', got '{row.name}'"


@pytest.mark.e2e
@pytest.mark.asyncio
class TestAccessLevelSync:
    """Access level synced from manifest on import."""

    async def test_workflow_access_level_synced(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Workflow with access_level in manifest → DB updated."""
        wf_id = str(uuid4())
        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        wf_path = work_dir / "workflows" / "access_test.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "access_test_wf": {
                    "id": wf_id,
                    "path": "workflows/access_test.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                    "access_level": "authenticated",
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/access_test.py",
            ".bifrost/workflows.yaml",
        ])
        working_clone.index.commit("Workflow access level")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        wf = (await db_session.execute(
            select(Workflow).where(Workflow.id == wf_id)
        )).scalar_one()
        assert wf.access_level == "authenticated"

    async def test_app_access_level_synced(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """App with access_level in manifest → DB updated."""
        from src.models.orm.applications import Application

        app_id = str(uuid4())
        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        app_dir = work_dir / "apps" / "accessapp"
        app_dir.mkdir(parents=True, exist_ok=True)
        (app_dir / "_layout.tsx").write_text("export default function Layout({ children }) { return <>{children}</>; }\n")

        (bifrost_dir / "apps.yaml").write_text(yaml.dump({
            "apps": {
                "accessapp": {
                    "id": app_id,
                    "path": "apps/accessapp",
                    "slug": "accessapp",
                    "name": "AccessApp",
                    "access_level": "public",
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "apps/accessapp/_layout.tsx",
            ".bifrost/apps.yaml",
        ])
        working_clone.index.commit("App access level")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        app = (await db_session.execute(
            select(Application).where(Application.id == app_id)
        )).scalar_one()
        assert app.access_level == "public"


@pytest.mark.e2e
@pytest.mark.asyncio
class TestOrgScopedEntities:
    """organization_id FK resolution across entity types."""

    async def test_workflow_with_org_id(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Workflow references org from manifest → FK satisfied."""
        org_id = str(uuid4())
        wf_id = str(uuid4())

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        wf_path = work_dir / "workflows" / "org_test.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": org_id, "name": "WFOrg"}]
        }, default_flow_style=False))
        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "org_test_wf": {
                    "id": wf_id,
                    "path": "workflows/org_test.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                    "organization_id": org_id,
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/org_test.py",
            ".bifrost/organizations.yaml",
            ".bifrost/workflows.yaml",
        ])
        working_clone.index.commit("Workflow with org")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success, f"Sync failed: {result.error}"

        wf = (await db_session.execute(
            select(Workflow).where(Workflow.id == wf_id)
        )).scalar_one()
        assert str(wf.organization_id) == org_id

    async def test_workflow_org_id_updated_on_pull(
        self, db_session: AsyncSession, sync_service, working_clone,
    ):
        """Existing workflow with no org, manifest adds org → org_id updated."""
        from src.models.orm.organizations import Organization

        org_id = uuid4()
        wf_id = uuid4()

        db_session.add(Organization(id=org_id, name="AddOrgLater", is_active=True, created_by="git-sync"))
        db_session.add(Workflow(
            id=wf_id, name="no_org_wf", function_name="git_sync_test",
            path="workflows/no_org.py", is_active=True, organization_id=None,
        ))
        await db_session.commit()

        work_dir = Path(working_clone.working_dir)
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        wf_path = work_dir / "workflows" / "no_org.py"
        wf_path.parent.mkdir(parents=True, exist_ok=True)
        wf_path.write_text(SAMPLE_WORKFLOW_PY)

        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": str(org_id), "name": "AddOrgLater"}]
        }, default_flow_style=False))
        (bifrost_dir / "workflows.yaml").write_text(yaml.dump({
            "workflows": {
                "no_org_wf": {
                    "id": str(wf_id),
                    "path": "workflows/no_org.py",
                    "function_name": "git_sync_test",
                    "type": "workflow",
                    "organization_id": str(org_id),
                }
            }
        }, default_flow_style=False))

        working_clone.index.add([
            "workflows/no_org.py",
            ".bifrost/organizations.yaml",
            ".bifrost/workflows.yaml",
        ])
        working_clone.index.commit("Add org to workflow")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success

        wf = (await db_session.execute(
            select(Workflow).where(Workflow.id == wf_id)
        )).scalar_one()
        assert wf.organization_id == org_id, "org_id should be updated on existing workflow"


# =============================================================================
# Desktop Sync (combined pull + push)
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestDesktopSync:
    """Combined sync operation: pull + push in a single call."""

    async def test_sync_returns_manifest_conflict_until_desktop_resolve(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """A manifest conflict stays unmerged until the user explicitly resolves it."""
        workflow = Workflow(
            id=uuid4(),
            name="Manifest Conflict Test",
            function_name="manifest_conflict_wf",
            path="workflows/git_sync_test_manifest_conflict.py",
            is_active=True,
        )
        db_session.add(workflow)
        await db_session.commit()

        workflow_path = "workflows/git_sync_test_manifest_conflict.py"
        manifest_path = ".bifrost/workflows.yaml"
        write_entity_to_repo(sync_service._persistent_dir, workflow_path, SAMPLE_WORKFLOW_PY)
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial manifest conflict state")
        await sync_service.desktop_sync(confirm_deletes=True)

        remote_manifest = Path(working_clone.working_dir) / manifest_path
        working_clone.remotes.origin.pull()
        remote_manifest.write_text(
            remote_manifest.read_text().replace(
                "Manifest Conflict Test", "Remote Manifest Conflict"
            )
        )
        working_clone.index.add([manifest_path])
        working_clone.index.commit("remote: change manifest")
        working_clone.remotes.origin.push()

        workflow.name = "Local Manifest Conflict"
        await db_session.commit()
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("local: change manifest")

        result = await sync_service.desktop_sync(confirm_deletes=True)

        assert result.success is False
        assert result.pull_success is False
        assert [conflict.path for conflict in result.conflicts] == [manifest_path]
        assert manifest_path in {
            str(path) for path in Repo(sync_service._persistent_dir).index.unmerged_blobs()
        }

        resolve_result = await sync_service.desktop_resolve({manifest_path: "ours"})

        assert resolve_result.success is True
        assert not Repo(sync_service._persistent_dir).index.unmerged_blobs()

    async def test_sync_pull_and_push_combined(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
        bare_repo,
        tmp_path,
    ):
        """Commit locally + commit in repo -> sync -> both directions work."""
        # Setup: create initial state and push to repo
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Sync Combined Test",
            function_name="sync_combined_wf",
            path="workflows/git_sync_test_combined.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_combined.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Make a change in the remote repo via working_clone
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        extra_file = work_dir / "workflows" / "git_sync_test_remote_extra.py"
        extra_file.parent.mkdir(parents=True, exist_ok=True)
        extra_file.write_text(SAMPLE_WORKFLOW_CLEAN)
        working_clone.index.add(["workflows/git_sync_test_remote_extra.py"])
        working_clone.index.commit("remote: add extra workflow")
        working_clone.remotes.origin.push()

        # Make a local change (modify the workflow file)
        wf.name = "Sync Combined Test Updated"
        await db_session.commit()
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_combined.py",
            SAMPLE_WORKFLOW_UPDATED,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("local: update workflow")

        # Sync should pull remote changes and push local changes
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True
        assert result.pushed_commits > 0, "Should have pushed local changes"

        # Verify: the remote extra file should now be in persistent dir
        assert (sync_service._persistent_dir / "workflows" / "git_sync_test_remote_extra.py").exists()

        # Verify: our local change should be in the remote repo
        verify_path = tmp_path / "verify_combined"
        Repo.clone_from(f"file://{bare_repo}", str(verify_path), branch="main")
        combined_file = verify_path / "workflows" / "git_sync_test_combined.py"
        assert combined_file.exists()
        assert "Updated" in combined_file.read_text()

    async def test_sync_with_conflicts_returns_sync_result(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Create divergent history -> sync -> SyncResult has conflicts, pull_success=False."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Sync Conflict Test",
            function_name="sync_conflict_wf",
            path="workflows/git_sync_test_sync_conflict.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_sync_conflict.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Modify in repo via working clone
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        wf_file = work_dir / "workflows" / "git_sync_test_sync_conflict.py"
        wf_file.write_text(SAMPLE_WORKFLOW_UPDATED)
        working_clone.index.add(["workflows/git_sync_test_sync_conflict.py"])
        working_clone.index.commit("remote: modify workflow")
        working_clone.remotes.origin.push()

        # Modify locally (different content)
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_sync_conflict.py",
            SAMPLE_WORKFLOW_CLEAN,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("local: different modification")

        # Sync should detect conflict
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is False
        assert result.pull_success is False
        assert len(result.conflicts) > 0

    async def test_sync_after_resolve_pushes_merge_commit(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
        bare_repo,
        tmp_path,
    ):
        """Create conflict -> sync -> resolve -> sync again -> success, pushed_commits > 0."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Resolve Push Test",
            function_name="resolve_push_wf",
            path="workflows/git_sync_test_resolve_push.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_resolve_push.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Create conflict: modify both sides
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        wf_file = work_dir / "workflows" / "git_sync_test_resolve_push.py"
        wf_file.write_text(SAMPLE_WORKFLOW_UPDATED)
        working_clone.index.add(["workflows/git_sync_test_resolve_push.py"])
        working_clone.index.commit("remote: modify")
        working_clone.remotes.origin.push()

        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_resolve_push.py",
            SAMPLE_WORKFLOW_CLEAN,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("local: different change")

        # First sync: should fail with conflicts
        result1 = await sync_service.desktop_sync(confirm_deletes=True)
        assert result1.success is False
        assert len(result1.conflicts) > 0

        # Resolve conflicts by choosing "ours" for all files
        resolutions = {c.path: "ours" for c in result1.conflicts}
        resolve_result = await sync_service.desktop_resolve(resolutions)
        assert resolve_result.success is True

        # Second sync: should succeed and push the merge commit
        result2 = await sync_service.desktop_sync(confirm_deletes=True)
        assert result2.success is True
        assert result2.pushed_commits > 0


# =============================================================================
# Abort Merge
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestAbortMerge:
    """Abort an in-progress merge."""

    async def test_abort_merge_during_conflict(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Create conflict -> sync -> abort_merge -> success. Status shows clean state."""
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Abort Merge Test",
            function_name="abort_merge_wf",
            path="workflows/git_sync_test_abort_merge.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_abort_merge.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Create conflict
        work_dir = Path(working_clone.working_dir)
        working_clone.remotes.origin.pull()
        wf_file = work_dir / "workflows" / "git_sync_test_abort_merge.py"
        wf_file.write_text(SAMPLE_WORKFLOW_UPDATED)
        working_clone.index.add(["workflows/git_sync_test_abort_merge.py"])
        working_clone.index.commit("remote: modify")
        working_clone.remotes.origin.push()

        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_abort_merge.py",
            SAMPLE_WORKFLOW_CLEAN,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("local: different change")

        # Sync should fail with conflicts
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is False
        assert len(result.conflicts) > 0

        # Abort the merge
        abort_result = await sync_service.desktop_abort_merge()
        assert abort_result.success is True

        # Status should show clean state (no unresolved conflicts)
        status = await sync_service.desktop_status()
        assert len(status.conflicts) == 0

    async def test_abort_merge_with_no_merge_in_progress(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Call abort_merge when there's no merge -> returns success=False, error message."""
        # Setup: just have a clean repo with no merge in progress
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="No Merge Test",
            function_name="no_merge_wf",
            path="workflows/git_sync_test_no_merge.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/git_sync_test_no_merge.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("initial commit")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Try to abort when there's no merge
        abort_result = await sync_service.desktop_abort_merge()
        assert abort_result.success is False
        assert abort_result.error is not None


# =============================================================================
# Delete Confirmation Gate
# =============================================================================


@pytest.mark.e2e
@pytest.mark.asyncio
class TestSyncPublicationOrdering:
    """Validation and confirmation must precede all workspace publication."""

    async def test_unknown_manifest_field_preserves_active_workspace(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """An invalid candidate cannot update, delete, publish or refresh active state."""
        import hashlib

        from src.core import module_cache
        from src.services.repo_storage import RepoStorage

        workflow_id, omitted_id = uuid4(), uuid4()
        source_path = "workflows/git_sync_test_strict.py"
        active_source = SAMPLE_WORKFLOW_PY.encode()
        active_hash = hashlib.sha256(active_source).hexdigest()
        db_session.add_all([
            Workflow(
                id=workflow_id,
                name="Active Strict Workspace",
                function_name="git_sync_test_wf",
                path=source_path,
                is_active=True,
            ),
            Workflow(
                id=omitted_id,
                name="Keep Omitted Workflow",
                function_name="omitted_wf",
                path="workflows/git_sync_test_strict_omitted.py",
                is_active=True,
            ),
            FileIndex(path=source_path, content=active_source.decode(), content_hash=active_hash),
        ])
        await db_session.commit()
        storage = RepoStorage()
        await storage.write(source_path, active_source)
        await module_cache.set_module(source_path, active_source.decode(), active_hash)
        active_module = await module_cache.get_module(source_path)

        remote_dir = Path(working_clone.working_dir)
        write_entity_to_repo(remote_dir, source_path, SAMPLE_WORKFLOW_UPDATED)
        write_entity_to_repo(remote_dir, ".bifrost/workflows.yaml", yaml.safe_dump({
            "workflows": {
                str(workflow_id): {
                    "id": str(workflow_id),
                    "name": "Must Not Replace Active Name",
                    "path": source_path,
                    "function_name": "git_sync_test_wf",
                    "timeout_second": 30,
                },
            },
        }))
        working_clone.index.add([source_path, ".bifrost/workflows.yaml"])
        working_clone.index.commit("invalid workspace candidate")
        working_clone.remotes.origin.push()
        before_remote = Repo(str(bare_repo)).commit("main").hexsha
        plan_import = AsyncMock(wraps=sync_service._resolver.plan_import)
        plan_deletions = AsyncMock(wraps=sync_service._resolver._resolve_deletions)
        refresh_modules = AsyncMock()
        monkeypatch.setattr(sync_service._resolver, "plan_import", plan_import)
        monkeypatch.setattr(sync_service._resolver, "_resolve_deletions", plan_deletions)
        monkeypatch.setattr(module_cache, "refresh_modules_from_directory", refresh_modules)

        try:
            result = await sync_service.desktop_sync(confirm_deletes=True)

            assert result.success is False
            assert ".bifrost/workflows.yaml" in (result.error or "")
            assert "timeout_second" in (result.error or "")
            plan_import.assert_not_awaited()
            plan_deletions.assert_not_awaited()
            refresh_modules.assert_not_awaited()
            assert sync_service._sync_up_calls == []
            assert Repo(str(bare_repo)).commit("main").hexsha == before_remote
            db_session.expire_all()
            active = await db_session.get(Workflow, workflow_id)
            omitted = await db_session.get(Workflow, omitted_id)
            indexed = await db_session.get(FileIndex, source_path)
            assert active is not None and active.name == "Active Strict Workspace"
            assert omitted is not None and omitted.is_active is True
            assert indexed is not None and indexed.content_hash == active_hash
            assert await storage.read(source_path) == active_source
            assert await module_cache.get_module(source_path) == active_module
        finally:
            await storage.delete(source_path)
            await module_cache.invalidate_module(source_path)

    async def test_invalid_decorator_in_unregistered_python_preserves_active_workspace(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """Every publishable Python file is checked before Git publication."""
        import hashlib

        from src.core import module_cache
        from src.services.repo_storage import RepoStorage

        source_path = "helpers/decorator_candidate.py"
        active_source = b"def current_helper(): return 'active'\n"
        active_hash = hashlib.sha256(active_source).hexdigest()
        db_session.add(FileIndex(
            path=source_path, content=active_source.decode(), content_hash=active_hash,
        ))
        await db_session.commit()
        storage = RepoStorage()
        await storage.write(source_path, active_source)
        await module_cache.set_module(source_path, active_source.decode(), active_hash)
        active_module = await module_cache.get_module(source_path)

        remote_dir = Path(working_clone.working_dir)
        write_entity_to_repo(
            remote_dir,
            source_path,
            "from bifrost import workflow\n"
            "@workflow(timeout_seconds=30)\n"
            "def rejected_helper(): pass\n",
        )
        working_clone.index.add([source_path])
        working_clone.index.commit("invalid unregistered Python candidate")
        working_clone.remotes.origin.push()
        before_remote = Repo(str(bare_repo)).commit("main").hexsha
        refresh_modules = AsyncMock()
        monkeypatch.setattr(module_cache, "refresh_modules_from_directory", refresh_modules)

        try:
            result = await sync_service.desktop_sync(confirm_deletes=True)

            assert result.success is False
            assert source_path in (result.error or "")
            assert "timeout_seconds" in (result.error or "")
            refresh_modules.assert_not_awaited()
            assert sync_service._sync_up_calls == []
            assert Repo(str(bare_repo)).commit("main").hexsha == before_remote
            db_session.expire_all()
            indexed = await db_session.get(FileIndex, source_path)
            assert indexed is not None and indexed.content_hash == active_hash
            assert await storage.read(source_path) == active_source
            assert await module_cache.get_module(source_path) == active_module
        finally:
            await storage.delete(source_path)
            await module_cache.invalidate_module(source_path)

    async def test_import_failure_does_not_push_or_sync_storage(
        self,
        sync_service,
        bare_repo,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A failed import leaves the remote and RepoStorage publication untouched."""
        await sync_service.desktop_commit("initial commit")
        initial = await sync_service.desktop_sync(confirm_deletes=True)
        assert initial.success is True

        write_entity_to_repo(sync_service._persistent_dir, "README.md", "not published yet\n")
        committed = await sync_service.desktop_commit("publish only after import")
        assert committed.success is True

        before_remote = Repo(str(bare_repo)).commit("main").hexsha
        sync_service._sync_up_calls.clear()
        monkeypatch.setattr(
            sync_service,
            "_import_all_entities",
            AsyncMock(side_effect=ValueError("bad manifest")),
        )

        result = await sync_service.desktop_sync(confirm_deletes=True)

        assert result.success is False
        assert Repo(str(bare_repo)).commit("main").hexsha == before_remote
        assert sync_service._sync_up_calls == []

    async def test_delete_confirmation_occurs_before_publish(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
    ):
        """A deletion preview requires action without publishing its commit."""
        wf = Workflow(
            id=uuid4(),
            name="Confirmation Ordering",
            function_name="confirmation_ordering",
            path="workflows/confirmation_ordering.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/confirmation_ordering.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        assert (await sync_service.desktop_commit("add confirmation workflow")).success
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success

        remove_entity_from_repo(sync_service._persistent_dir, "workflows/confirmation_ordering.py")
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        assert (await sync_service.desktop_commit("remove confirmation workflow")).success

        before_remote = Repo(str(bare_repo)).commit("main").hexsha
        sync_service._sync_up_calls.clear()

        result = await sync_service.desktop_sync(confirm_deletes=False)

        assert result.success is False
        assert result.requires_action == "confirm_deletes"
        assert result.pending_deletes
        assert Repo(str(bare_repo)).commit("main").hexsha == before_remote
        assert sync_service._sync_up_calls == []

    async def test_apply_rejects_a_stale_plan_before_publish(
        self,
        sync_service,
    ):
        """A commit after validation invalidates the plan instead of publishing it."""
        from src.services.github_sync import WorkspacePlanStale

        await sync_service.desktop_commit("initial commit")
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success

        async with sync_service.repo_manager.lock() as work_dir:
            repo = await sync_service._open_or_init(work_dir)
            plan = await sync_service.prepare_desktop_sync(work_dir, repo)
            write_entity_to_repo(work_dir, "README.md", "stale plan\n")
            repo.index.add(["README.md"])
            repo.index.commit("make plan stale")
            sync_service._sync_up_calls.clear()

            with pytest.raises(WorkspacePlanStale, match="changed after validation"):
                await sync_service.apply_desktop_sync(
                    work_dir,
                    repo,
                    plan,
                    confirm_deletes=True,
                )

        assert sync_service._sync_up_calls == []

    async def test_apply_rejects_an_uncommitted_workspace_mutation(
        self,
        sync_service,
    ):
        """An untracked edit after preparation invalidates the reviewed plan."""
        from src.services.github_sync import WorkspacePlanStale

        await sync_service.desktop_commit("initial commit")
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success

        async with sync_service.repo_manager.lock() as work_dir:
            repo = await sync_service._open_or_init(work_dir)
            plan = await sync_service.prepare_desktop_sync(work_dir, repo)
            write_entity_to_repo(work_dir, "uncommitted.txt", "not in the plan\n")
            sync_service._sync_up_calls.clear()

            with pytest.raises(WorkspacePlanStale, match="changed after validation"):
                await sync_service.apply_desktop_sync(
                    work_dir, repo, plan, confirm_deletes=True,
                )

        assert sync_service._sync_up_calls == []

    async def test_apply_rejects_delete_set_changed_after_confirmation(
        self,
        db_session: AsyncSession,
        sync_service,
    ):
        """A concurrent stale entity cannot be deleted under an older confirmation."""
        from src.services.github_sync import WorkspacePlanStale

        approved = Workflow(
            id=uuid4(),
            name="Approved deletion",
            function_name="approved_deletion",
            path="workflows/approved_deletion.py",
            is_active=True,
        )
        db_session.add(approved)
        await db_session.commit()
        write_entity_to_repo(
            sync_service._persistent_dir,
            approved.path,
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        assert (await sync_service.desktop_commit("add approved workflow")).success
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success

        remove_entity_from_repo(sync_service._persistent_dir, approved.path)
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        assert (await sync_service.desktop_commit("remove approved workflow")).success

        async with sync_service.repo_manager.lock() as work_dir:
            repo = await sync_service._open_or_init(work_dir)
            plan = await sync_service.prepare_desktop_sync(work_dir, repo)
            concurrent = Workflow(
                id=uuid4(),
                name="Unreviewed deletion",
                function_name="unreviewed_deletion",
                path="workflows/unreviewed_deletion.py",
                is_active=True,
            )
            db_session.add(concurrent)
            await db_session.commit()
            sync_service._sync_up_calls.clear()

            with pytest.raises(WorkspacePlanStale, match="pending entity deletions changed"):
                await sync_service.apply_desktop_sync(
                    work_dir, repo, plan, confirm_deletes=True,
                )

        assert await db_session.get(Workflow, approved.id) is not None
        assert await db_session.get(Workflow, concurrent.id) is not None
        assert sync_service._sync_up_calls == []

    async def test_push_failure_returns_a_retryable_plan(
        self,
        sync_service,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A post-import push failure preserves the exact plan for retry."""
        from src.models.contracts.github import PushResult

        await sync_service.desktop_commit("initial commit")
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success
        write_entity_to_repo(sync_service._persistent_dir, "README.md", "retry me\n")
        assert (await sync_service.desktop_commit("retryable push")).success

        async with sync_service.repo_manager.lock() as work_dir:
            repo = await sync_service._open_or_init(work_dir)
            plan = await sync_service.prepare_desktop_sync(work_dir, repo)
            original_push = sync_service._do_push
            sync_service._sync_up_calls.clear()
            monkeypatch.setattr(
                sync_service,
                "_do_push",
                AsyncMock(return_value=PushResult(success=False, error="remote unavailable")),
            )
            failed = await sync_service.apply_desktop_sync(
                work_dir, repo, plan, confirm_deletes=True,
            )

            assert failed.retryable is True
            assert failed.retry_plan == plan.model_copy(
                update={"db_applied": True, "checkpoint_id": failed.retry_plan.checkpoint_id}
            )
            assert failed.retry_plan.checkpoint_id is not None
            assert sync_service._sync_up_calls == []

            monkeypatch.setattr(sync_service, "_do_push", original_push)
            retried = await sync_service.apply_desktop_sync(
                work_dir, repo, failed.retry_plan, confirm_deletes=True,
            )

        assert retried.success is True

    async def test_storage_failure_returns_a_retryable_plan(
        self,
        sync_service,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A failed _repo publication can be retried after its Git push succeeds."""
        await sync_service.desktop_commit("initial commit")
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success
        write_entity_to_repo(sync_service._persistent_dir, "README.md", "retry storage\n")
        assert (await sync_service.desktop_commit("retryable storage")).success

        async with sync_service.repo_manager.lock() as work_dir:
            repo = await sync_service._open_or_init(work_dir)
            plan = await sync_service.prepare_desktop_sync(work_dir, repo)
            original_sync_up = sync_service.repo_manager.sync_up

            async def fail_sync_up(_source, *, publication_id=None):
                raise RuntimeError("storage unavailable")

            monkeypatch.setattr(sync_service.repo_manager, "sync_up", fail_sync_up)
            failed = await sync_service.apply_desktop_sync(
                work_dir, repo, plan, confirm_deletes=True,
            )

            assert failed.retryable is True
            assert failed.retry_plan == plan.model_copy(
                update={"db_applied": True, "checkpoint_id": failed.retry_plan.checkpoint_id}
            )
            assert failed.retry_plan.checkpoint_id is not None

            monkeypatch.setattr(sync_service.repo_manager, "sync_up", original_sync_up)
            retried = await sync_service.apply_desktop_sync(
                work_dir, repo, failed.retry_plan, confirm_deletes=True,
            )

        assert retried.success is True

    async def test_push_retry_reuses_an_applied_delete_plan(
        self,
        db_session: AsyncSession,
        sync_service,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """Publication retry does not re-run a deletion already committed to DB."""
        from src.models.contracts.github import PushResult

        workflow = Workflow(
            id=uuid4(),
            name="Retry confirmed deletion",
            function_name="retry_confirmed_deletion",
            path="workflows/retry_confirmed_deletion.py",
            is_active=True,
        )
        db_session.add(workflow)
        await db_session.commit()
        write_entity_to_repo(sync_service._persistent_dir, workflow.path, SAMPLE_WORKFLOW_PY)
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        assert (await sync_service.desktop_commit("add retry deletion workflow")).success
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success

        remove_entity_from_repo(sync_service._persistent_dir, workflow.path)
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        assert (await sync_service.desktop_commit("remove retry deletion workflow")).success

        async with sync_service.repo_manager.lock() as work_dir:
            repo = await sync_service._open_or_init(work_dir)
            plan = await sync_service.prepare_desktop_sync(work_dir, repo)
            original_push = sync_service._do_push
            monkeypatch.setattr(
                sync_service,
                "_do_push",
                AsyncMock(return_value=PushResult(success=False, error="remote unavailable")),
            )
            failed = await sync_service.apply_desktop_sync(
                work_dir, repo, plan, confirm_deletes=True,
            )

            assert failed.retryable is True
            assert failed.retry_plan.db_applied is True
            assert await db_session.get(Workflow, workflow.id) is None

            monkeypatch.setattr(sync_service, "_do_push", original_push)
            retried = await sync_service.apply_desktop_sync(
                work_dir, repo, failed.retry_plan, confirm_deletes=True,
            )

        assert retried.success is True

    async def test_publication_retry_restores_a_durable_workspace_checkpoint(
        self,
        sync_service,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A retry can publish after a new worker loses its local /tmp/git tree."""
        import shutil

        from src.models.contracts.github import PushResult

        await sync_service.desktop_commit("checkpoint base")
        assert (await sync_service.desktop_sync(confirm_deletes=True)).success
        write_entity_to_repo(sync_service._persistent_dir, "README.md", "checkpoint retry\n")
        assert (await sync_service.desktop_commit("checkpoint retry")).success

        original_push = sync_service._do_push
        monkeypatch.setattr(
            sync_service,
            "_do_push",
            AsyncMock(return_value=PushResult(success=False, error="remote unavailable")),
        )
        failed = await sync_service.desktop_sync(confirm_deletes=True)

        assert failed.retryable is True
        assert failed.retry_plan is not None
        assert failed.retry_plan.checkpoint_id is not None

        shutil.rmtree(sync_service._persistent_dir)
        sync_service._persistent_dir.mkdir()
        monkeypatch.setattr(sync_service, "_do_push", original_push)

        retried = await sync_service.desktop_sync(retry_plan=failed.retry_plan)

        assert retried.success is True
        assert sync_service._persistent_dir.joinpath("README.md").read_text() == "checkpoint retry\n"

    async def test_prepare_validation_rolls_back_database_mutations(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Prepare validates dependent manifest rows without retaining their inserts."""
        from uuid import UUID as UUIDType

        from src.models.orm.custom_claims import CustomClaim
        from src.models.orm.organizations import Organization

        work_dir = Path(working_clone.working_dir)
        org_id = str(uuid4())
        claim_id = str(uuid4())
        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)
        (bifrost_dir / "organizations.yaml").write_text(yaml.dump({
            "organizations": [{"id": org_id, "name": "Validation Org"}],
        }, default_flow_style=False))
        (bifrost_dir / "claims.yaml").write_text(yaml.dump({
            "claims": {
                claim_id: {
                    "id": claim_id,
                    "name": "validation_claim",
                    "organization_id": org_id,
                    "type": "list",
                    "query": {"table": "users", "select": "id"},
                },
            },
        }, default_flow_style=False))
        working_clone.index.add([".bifrost/organizations.yaml", ".bifrost/claims.yaml"])
        working_clone.index.commit("manifest validated without applying")
        working_clone.remotes.origin.push()

        async with sync_service.repo_manager.lock() as persistent_dir:
            repo = await sync_service._open_or_init(persistent_dir)
            plan = await sync_service.prepare_desktop_sync(persistent_dir, repo)

        assert any(change.entity_type == "claims" for change in plan.entity_changes)
        assert await db_session.get(Organization, UUIDType(org_id)) is None
        assert await db_session.get(CustomClaim, UUIDType(claim_id)) is None
        assert sync_service._sync_up_calls == []


@pytest.mark.e2e
@pytest.mark.asyncio
class TestDeleteConfirmation:
    """Verify confirm_deletes gate blocks or allows entity deletion."""

    async def test_sync_blocks_when_stale_entities_detected(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
    ):
        """
        When DB has entities not in the manifest and confirm_deletes is False,
        sync returns an explicit confirmation requirement.
        """
        # Create a workflow in DB
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Stale Entity Test",
            function_name="stale_entity_wf",
            path="workflows/stale_entity_wf.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write the file and manifest (includes this workflow)
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/stale_entity_wf.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("add stale entity test wf")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Now remove the file from repo but keep it in DB → makes it "stale"
        remove_entity_from_repo(sync_service._persistent_dir, "workflows/stale_entity_wf.py")
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("remove stale wf from manifest")

        # Sync WITHOUT confirm_deletes → should be blocked
        result = await sync_service.desktop_sync()
        assert result.success is False
        assert result.needs_delete_confirmation is True
        assert result.requires_action == "confirm_deletes"
        assert len(result.pending_deletes) > 0

        # The workflow should still exist in DB (not deleted)
        row = await db_session.execute(
            select(Workflow).where(Workflow.id == wf_id)
        )
        assert row.scalar_one_or_none() is not None

    async def test_sync_deletes_when_confirmed(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
    ):
        """
        When confirm_deletes=True, stale entities are deleted and
        needs_delete_confirmation is False.
        """
        # Create a workflow in DB
        wf_id = uuid4()
        wf = Workflow(
            id=wf_id,
            name="Confirm Delete Test",
            function_name="confirm_delete_wf",
            path="workflows/confirm_delete_wf.py",
            is_active=True,
        )
        db_session.add(wf)
        await db_session.commit()

        # Write file and manifest
        write_entity_to_repo(
            sync_service._persistent_dir,
            "workflows/confirm_delete_wf.py",
            SAMPLE_WORKFLOW_PY,
        )
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("add confirm delete test wf")
        await sync_service.desktop_sync(confirm_deletes=True)

        # Remove file → stale
        remove_entity_from_repo(sync_service._persistent_dir, "workflows/confirm_delete_wf.py")
        await write_manifest_to_repo(db_session, sync_service._persistent_dir)
        await sync_service.desktop_commit("remove confirm delete wf")

        # Sync WITH confirm_deletes → should proceed and delete
        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True
        assert result.needs_delete_confirmation is False

        # The workflow should be deactivated
        db_session.expire_all()
        row = await db_session.execute(
            select(Workflow).where(Workflow.id == wf_id)
        )
        deleted_wf = row.scalar_one_or_none()
        # Either deleted or deactivated
        assert deleted_wf is None or deleted_wf.is_active is False


@pytest.mark.e2e
@pytest.mark.asyncio
class TestMissingManifestGuard:
    """A source with no workspace manifest must never become a delete-everything plan."""

    async def test_sync_refuses_remote_without_manifest(
        self,
        db_session: AsyncSession,
        sync_service,
        bare_repo,
        working_clone,
    ):
        wf_id = uuid4()
        db_session.add(Workflow(
            id=wf_id,
            name="Missing Manifest Guard",
            function_name="git_sync_test_wf",
            path="workflows/git_sync_test_guard.py",
            is_active=True,
        ))
        await db_session.commit()

        clone_dir = Path(working_clone.working_dir)
        (clone_dir / "workflows").mkdir(exist_ok=True)
        (clone_dir / "workflows" / "git_sync_test_guard.py").write_text(SAMPLE_WORKFLOW_PY)
        working_clone.index.add(["workflows/git_sync_test_guard.py"])
        working_clone.index.commit("Remote without .bifrost/")
        working_clone.remotes.origin.push("main")

        result = await sync_service.desktop_sync(confirm_deletes=True)

        assert result.success is False
        assert "Nothing was changed" in (result.error or "")
        db_session.expire_all()
        assert await db_session.get(Workflow, wf_id) is not None

    async def test_reimport_refuses_empty_workspace_storage(
        self,
        db_session: AsyncSession,
        sync_service,
    ):
        from src.services.github_sync import WorkspaceSourceMissing

        wf_id = uuid4()
        db_session.add(Workflow(
            id=wf_id,
            name="Empty Storage Guard",
            function_name="git_sync_test_wf",
            path="workflows/git_sync_test_reimport_guard.py",
            is_active=True,
        ))
        await db_session.commit()

        with pytest.raises(WorkspaceSourceMissing, match="Nothing was changed"):
            await sync_service.reimport_from_repo()

        db_session.expire_all()
        assert await db_session.get(Workflow, wf_id) is not None


@pytest.mark.e2e
@pytest.mark.asyncio
class TestDeletionSweepMatchesExport:
    """The deletion sweep only considers rows the workspace export would write."""

    async def test_sweep_never_removes_rows_the_export_excludes(
        self,
        db_session: AsyncSession,
        tmp_path: Path,
    ):
        from bifrost.manifest import get_all_entity_ids
        from src.models.orm.agents import Agent
        from src.models.orm.applications import Application
        from src.models.orm.config import Config
        from src.models.orm.events import EventSource, EventSubscription
        from src.models.orm.integrations import Integration
        from src.services.github_sync import GitHubSyncService
        from src.services.manifest_import import ManifestResolver

        suffix = uuid4().hex[:8]
        wf = Workflow(
            id=uuid4(), name="Sweep WF", function_name="sweep_wf",
            path=f"workflows/git_sync_test_sweep_{suffix}.py", is_active=True,
        )
        active_source = EventSource(
            id=uuid4(), name=f"sweep-active-{suffix}", source_type="schedule",
            is_active=True, created_by="test",
        )
        excluded = [
            Agent(
                id=uuid4(), name=f"sweep-inactive-{suffix}", system_prompt="x",
                channels=["chat"], is_active=False, created_by="test",
            ),
            Application(
                id=uuid4(), name="Independent V2", slug=f"sweep-v2-{suffix}",
                repo_path=None,
            ),
            EventSource(
                id=uuid4(), name=f"sweep-inactive-{suffix}", source_type="schedule",
                is_active=False, created_by="test",
            ),
        ]
        db_session.add_all([wf, active_source, *excluded])
        await db_session.flush()
        inactive_sub = EventSubscription(
            id=uuid4(), event_source_id=active_source.id, workflow_id=wf.id,
            is_active=False, created_by="test",
        )
        exported_agent = Agent(
            id=uuid4(), name=f"sweep-active-{suffix}", system_prompt="x",
            channels=["chat"], is_active=True, created_by="test",
        )
        exported_integration = Integration(name=f"sweep-exported-{suffix}")
        excluded_integration = Integration(
            name=f"sweep-deleted-{suffix}", is_deleted=True,
        )
        db_session.add_all([
            inactive_sub,
            exported_agent,
            exported_integration,
            excluded_integration,
        ])
        await db_session.flush()
        exported_config = Config(
            key=f"sweep_exported_{suffix}", value={"value": "exported"},
            integration_id=exported_integration.id, updated_by="test",
        )
        standalone_config = Config(
            key=f"sweep_standalone_{suffix}", value={"value": "standalone"},
            updated_by="test",
        )
        excluded_config = Config(
            key=f"sweep_excluded_{suffix}", value={"value": "excluded"},
            integration_id=excluded_integration.id, updated_by="test",
        )
        db_session.add_all([exported_config, standalone_config, excluded_config])
        await db_session.flush()
        excluded_ids = {
            *(str(row.id) for row in [*excluded, inactive_sub]),
            str(excluded_integration.id),
            str(excluded_config.id),
        }

        try:
            await GitHubSyncService._regenerate_manifest_to_dir(db_session, tmp_path)
            manifest = read_manifest_from_dir(tmp_path / ".bifrost")
            assert not excluded_ids & get_all_entity_ids(manifest)
            # Removing exported rows from the manifest still sweeps them.
            del manifest.agents[str(exported_agent.id)]
            del manifest.configs[str(exported_config.id)]
            del manifest.configs[str(standalone_config.id)]
            changes = await ManifestResolver(db_session)._resolve_deletions(
                manifest=manifest, dry_run=True,
            )
        finally:
            await db_session.rollback()

        removed = {c.entity_id for c in changes if c.action == "removed"}
        assert not removed & excluded_ids
        assert str(exported_agent.id) in removed
        assert str(exported_config.id) in removed
        assert str(standalone_config.id) in removed

    async def test_workspace_export_omits_solution_owned_events(
        self,
        db_session: AsyncSession,
    ):
        """A Solution's event source subscribes a Solution workflow the workspace
        manifest excludes, so exporting it would fail manifest validation."""
        from bifrost.manifest import validate_manifest
        from src.models.orm.events import EventSource, EventSubscription
        from src.models.orm.solutions import Solution
        from src.services.manifest_generator import generate_manifest
        from src.services.manifest_import import ManifestResolver

        suffix = uuid4().hex[:8]
        solution = Solution(
            id=uuid4(), slug=f"git-sync-events-{suffix}", name="Events guard",
            organization_id=None,
        )
        db_session.add(solution)
        await db_session.flush()
        wf = Workflow(
            id=uuid4(), name="Solution WF", function_name="solution_wf",
            path=f"workflows/solution_events_{suffix}.py", is_active=True,
            solution_id=solution.id,
        )
        source = EventSource(
            id=uuid4(), name=f"solution-events-{suffix}", source_type="schedule",
            is_active=True, created_by="test", solution_id=solution.id,
        )
        db_session.add_all([wf, source])
        await db_session.flush()
        sub = EventSubscription(
            id=uuid4(), event_source_id=source.id, workflow_id=wf.id,
            is_active=True, created_by="test", solution_id=solution.id,
        )
        db_session.add(sub)
        await db_session.flush()

        try:
            manifest = await generate_manifest(db_session)
            changes = await ManifestResolver(db_session)._resolve_deletions(
                manifest=manifest, dry_run=True,
            )
        finally:
            await db_session.rollback()

        assert str(source.id) not in manifest.events
        assert not [error for error in validate_manifest(manifest) if str(wf.id) in error]
        removed = {c.entity_id for c in changes if c.action == "removed"}
        assert not removed & {str(source.id), str(sub.id)}


@pytest.mark.e2e
@pytest.mark.asyncio
class TestReimportNonDestructive:
    """Maintenance Reimport imports, but leaves deletions to a confirmed git sync."""

    async def test_reimport_reports_missing_entities_instead_of_deleting(
        self,
        db_session: AsyncSession,
        sync_service,
    ):
        kept_path = "workflows/git_sync_test_reimport_kept.py"
        write_entity_to_repo(sync_service._persistent_dir, kept_path, SAMPLE_WORKFLOW_PY)
        missing_id = uuid4()
        db_session.add(Workflow(
            id=missing_id,
            name="Reimport Missing File",
            function_name="git_sync_test_wf",
            path="workflows/git_sync_test_reimport_missing.py",
            is_active=True,
        ))
        await db_session.commit()

        result = await sync_service.reimport_from_repo()

        db_session.expire_all()
        assert await db_session.get(Workflow, missing_id) is not None
        assert str(missing_id) in {change.entity_id for change in result.pending_deletes}


@pytest.mark.e2e
@pytest.mark.asyncio
class TestSolutionFilesManifestRoundTrip:
    """Task 22: solution_files manifest + import round-trip (files + sha256 match).

    Uses ManifestResolver._resolve_solution_files directly rather than the full
    git-sync path, since file bytes travel via the encrypted sidecar (not git).
    The generator side is verified by confirming generate_manifest(solution_id=…)
    emits a non-empty solution_files list matching the installed files.
    """

    async def test_solution_files_round_trip(
        self,
        db_session: AsyncSession,
        sync_service,
    ):
        """Export solution → generate_manifest emits index → import restores files.

        Flow:
        1. Create a Solution install and write two files via write_solution_file.
        2. Call generate_manifest(solution_id=…) and verify solution_files index.
        3. Call _resolve_solution_files with a SolutionContent sidecar on a
           fresh install (simulating a clean-DB import).
        4. Verify both files are present with matching sha256.
        """
        import base64
        import hashlib
        from uuid import uuid4 as _uuid4

        from src.models.orm.organizations import Organization
        from src.models.orm.solutions import Solution
        from src.services.manifest_generator import generate_manifest
        from src.services.manifest_import import ManifestResolver
        from src.services.solution_files import (
            enumerate_solution_files,
            write_solution_file,
        )
        from src.services.solutions.secrets_blob import SolutionContent

        # 1. Create org + Solution install
        org = Organization(name=f"test-org-{_uuid4().hex[:6]}", created_by="test")
        db_session.add(org)
        await db_session.flush()

        sol = Solution(
            slug=f"test-sol-{_uuid4().hex[:6]}",
            name="Test Solution",
            organization_id=org.id,
            version="1.0.0",
        )
        db_session.add(sol)
        await db_session.flush()

        content_a = b"hello from file A"
        content_b = b"hello from file B"
        sha_a = hashlib.sha256(content_a).hexdigest()
        sha_b = hashlib.sha256(content_b).hexdigest()

        await write_solution_file(db_session, sol.id, "shared", "docs/a.txt", content_a, mode="replace")
        await write_solution_file(db_session, sol.id, "shared", "docs/b.txt", content_b, mode="replace")
        await db_session.commit()

        # 2. Generate manifest and check solution_files index
        manifest = await generate_manifest(db_session, solution_id=sol.id)
        assert len(manifest.solution_files) == 2, (
            f"Expected 2 solution_files in manifest, got {len(manifest.solution_files)}: "
            f"{[sf.path for sf in manifest.solution_files]}"
        )
        paths_in_index = {sf.path for sf in manifest.solution_files}
        assert "docs/a.txt" in paths_in_index
        assert "docs/b.txt" in paths_in_index

        sf_a = next(sf for sf in manifest.solution_files if sf.path == "docs/a.txt")
        sf_b = next(sf for sf in manifest.solution_files if sf.path == "docs/b.txt")
        assert sf_a.sha256 == sha_a
        assert sf_b.sha256 == sha_b

        # 3. Import into a new solution install (clean-DB import simulation)
        new_install = Solution(
            slug=f"test-sol-import-{_uuid4().hex[:6]}",
            name="Test Solution Import",
            organization_id=org.id,
            version="1.0.0",
        )
        db_session.add(new_install)
        await db_session.flush()

        sidecar = SolutionContent(
            solution_files=[
                {
                    "location": "shared",
                    "path": "docs/a.txt",
                    "sha256": sha_a,
                    "size": len(content_a),
                    "content_b64": base64.b64encode(content_a).decode(),
                },
                {
                    "location": "shared",
                    "path": "docs/b.txt",
                    "sha256": sha_b,
                    "size": len(content_b),
                    "content_b64": base64.b64encode(content_b).decode(),
                },
            ]
        )

        resolver = ManifestResolver(db_session)
        await resolver._resolve_solution_files(
            manifest, install_id=new_install.id, sidecar_content=sidecar
        )
        await db_session.commit()

        # 4. Verify files are present with matching sha256
        imported_entries = await enumerate_solution_files(db_session, new_install.id)
        assert len(imported_entries) == 2
        imported_by_path = {e.path: e for e in imported_entries}
        assert imported_by_path["docs/a.txt"].sha256 == sha_a
        assert imported_by_path["docs/b.txt"].sha256 == sha_b

    async def test_solution_files_missing_sidecar_fails_closed(
        self,
        db_session: AsyncSession,
        sync_service,
    ):
        """Import with a manifest entry but no matching sidecar must raise, not partial-write."""
        import pytest
        from uuid import uuid4 as _uuid4

        from bifrost.manifest import Manifest, ManifestSolutionFile
        from src.models.orm.organizations import Organization
        from src.models.orm.solutions import Solution
        from src.services.manifest_import import ManifestResolver
        from src.services.solution_files import enumerate_solution_files
        from src.services.solutions.secrets_blob import SolutionContent

        org = Organization(name=f"test-fail-org-{_uuid4().hex[:6]}", created_by="test")
        db_session.add(org)
        await db_session.flush()

        sol = Solution(
            slug=f"test-fail-sol-{_uuid4().hex[:6]}",
            name="Test Fail Solution",
            organization_id=org.id,
            version="1.0.0",
        )
        db_session.add(sol)
        await db_session.flush()

        manifest = Manifest(
            solution_files=[
                ManifestSolutionFile(
                    location="shared",
                    path="secret.txt",
                    sha256="00" * 32,
                    size=5,
                )
            ]
        )

        # Sidecar has no matching file → must fail closed
        sidecar = SolutionContent(solution_files=[])

        resolver = ManifestResolver(db_session)
        with pytest.raises(ValueError, match="secret.txt"):
            await resolver._resolve_solution_files(
                manifest, install_id=sol.id, sidecar_content=sidecar
            )

        # No files should have been written
        entries = await enumerate_solution_files(db_session, sol.id)
        assert len(entries) == 0, "Fail-closed: no files should be written on partial import"

    async def test_file_policy_solution_id_round_trips_in_generate_manifest(
        self,
        db_session: AsyncSession,
        sync_service,
    ):
        """FilePolicy.solution_id survives generate_manifest round-trip."""
        from uuid import uuid4 as _uuid4

        from sqlalchemy.dialects.postgresql import insert
        from src.models.orm.file_metadata import FilePolicy
        from src.models.orm.organizations import Organization
        from src.models.orm.solutions import Solution
        from src.services.manifest_generator import generate_manifest

        org = Organization(name=f"test-fp-org-{_uuid4().hex[:6]}", created_by="test")
        db_session.add(org)
        await db_session.flush()

        sol = Solution(
            slug=f"test-fp-sol-{_uuid4().hex[:6]}",
            name="Test FP Solution",
            organization_id=org.id,
            version="1.0.0",
        )
        db_session.add(sol)
        await db_session.flush()

        fp_id = _uuid4()
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        await db_session.execute(
            insert(FilePolicy).values(
                id=fp_id,
                organization_id=org.id,
                location="shared",
                path="reports",
                policies={"policies": [{"name": "allow_all", "actions": ["read"], "when": None}]},
                solution_id=sol.id,
                created_at=now,
                updated_at=now,
            )
        )
        await db_session.flush()

        # When generating a solution-scoped manifest, the file policy's solution_id
        # should be preserved in the serialized entry.
        manifest = await generate_manifest(db_session, solution_id=sol.id)
        assert fp_id.__str__() in manifest.file_policies, (
            "FilePolicy should appear in solution-scoped manifest"
        )
        mfp = manifest.file_policies[str(fp_id)]
        assert mfp.solution_id == str(sol.id), (
            f"Expected solution_id={sol.id}, got {mfp.solution_id}"
        )

    async def test_resolve_file_policy_natural_key_includes_solution_id(
        self,
        db_session: AsyncSession,
        sync_service,
    ):
        """Fix 1: _resolve_file_policy must NOT corrupt an existing org policy when
        importing a SOLUTION policy at the same (org, location, path) prefix.

        The natural key used for upsert must include solution_id so the two tiers
        are addressed independently.  Before the fix, the solution import would
        match and overwrite the org row (data corruption).
        """
        from uuid import uuid4 as _uuid4

        from sqlalchemy.dialects.postgresql import insert
        from src.models.orm.file_metadata import FilePolicy
        from src.models.orm.organizations import Organization
        from src.models.orm.solutions import Solution
        from src.services.manifest_import import ManifestResolver

        org = Organization(name=f"test-fp-key-{_uuid4().hex[:6]}", created_by="test")
        db_session.add(org)
        await db_session.flush()

        sol = Solution(
            slug=f"test-fp-key-sol-{_uuid4().hex[:6]}",
            name="Test FP Key Solution",
            organization_id=org.id,
            version="1.0.0",
        )
        db_session.add(sol)
        await db_session.flush()

        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)

        # Pre-existing ORG policy at (org, "shared", "reports").
        org_fp_id = _uuid4()
        org_policies_doc = {"policies": [{"name": "org_allow", "actions": ["read"]}]}
        await db_session.execute(
            insert(FilePolicy).values(
                id=org_fp_id,
                organization_id=org.id,
                location="shared",
                path="reports",
                policies=org_policies_doc,
                solution_id=None,
                created_at=now,
                updated_at=now,
            )
        )
        await db_session.flush()

        # Build a minimal manifest entry for a SOLUTION policy at the same prefix.
        sol_fp_id = _uuid4()
        sol_policies_doc = {"policies": [{"name": "sol_allow", "actions": ["read", "write"]}]}
        mpolicy = {
            "id": str(sol_fp_id),
            "organization_id": str(org.id),
            "location": "shared",
            "path": "reports",
            "policies": sol_policies_doc.get("policies", []),
            "solution_id": str(sol.id),
        }

        importer = ManifestResolver(db=db_session)
        await importer._resolve_file_policy(mpolicy, cache=None)
        await db_session.flush()

        # The org row must still have its original content — NOT overwritten.
        from sqlalchemy import select as sa_select
        org_row = (await db_session.execute(
            sa_select(FilePolicy).where(
                FilePolicy.id == org_fp_id,
            )
        )).scalar_one_or_none()
        assert org_row is not None, "Org row disappeared after importing solution policy"
        assert org_row.policies == org_policies_doc, (
            f"Org row was corrupted by solution import: {org_row.policies}"
        )

        # The solution row must also exist.
        sol_row = (await db_session.execute(
            sa_select(FilePolicy).where(
                FilePolicy.id == sol_fp_id,
            )
        )).scalar_one_or_none()
        assert sol_row is not None, "Solution policy row was not created"
        assert sol_row.solution_id == sol.id, (
            f"Solution row has wrong solution_id: {sol_row.solution_id}"
        )


@pytest.mark.asyncio
class TestPolicyRuleRoundTrip:
    """Task 10: PolicyRule export → import round-trip via git sync."""

    async def test_pull_policy_rule_from_manifest(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """Pull manifest with a PolicyRule → row created in DB before any table using it."""
        from uuid import UUID as UUIDType

        from src.models.orm.policy_rule import PolicyRule

        work_dir = Path(working_clone.working_dir)
        rule_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        (bifrost_dir / "policy-rules.yaml").write_text(yaml.dump({
            "policy_rules": {
                rule_id: {
                    "id": rule_id,
                    "name": "ops_read_only",
                    "domain": "table",
                    "description": "Read-only access for ops team.",
                    "body": {
                        "actions": ["read"],
                        "when": {"user": "is_platform_admin"},
                    },
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([".bifrost/policy-rules.yaml"])
        working_clone.index.commit("add policy rule")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True, f"Sync failed: {result}"

        # Verify rule is in DB
        db_session.expire_all()
        rule = await db_session.get(PolicyRule, UUIDType(rule_id))
        assert rule is not None
        assert rule.name == "ops_read_only"
        assert rule.domain == "table"
        assert rule.description == "Read-only access for ops team."
        assert rule.body["when"] == {"user": "is_platform_admin"}
        assert rule.is_builtin is False

    async def test_policy_rule_runs_before_table_in_import(
        self,
        db_session: AsyncSession,
        sync_service,
        working_clone,
    ):
        """PolicyRule imported before the table that references it via $ref."""
        from uuid import UUID as UUIDType

        from src.models.orm.policy_rule import PolicyRule
        from src.models.orm.tables import Table

        work_dir = Path(working_clone.working_dir)
        rule_id = str(uuid4())
        table_id = str(uuid4())

        bifrost_dir = work_dir / ".bifrost"
        bifrost_dir.mkdir(exist_ok=True)

        (bifrost_dir / "policy-rules.yaml").write_text(yaml.dump({
            "policy_rules": {
                rule_id: {
                    "id": rule_id,
                    "name": "ops_access",
                    "domain": "table",
                    "body": {"actions": ["read"], "when": {"call": "has_role", "args": ["ops"]}},
                },
            },
        }, default_flow_style=False))

        (bifrost_dir / "tables.yaml").write_text(yaml.dump({
            "tables": {
                table_id: {
                    "id": table_id,
                    "name": "work_orders",
                    "policies": [
                        {"$ref": "ops_access"},
                    ],
                },
            },
        }, default_flow_style=False))

        working_clone.index.add([
            ".bifrost/policy-rules.yaml",
            ".bifrost/tables.yaml",
        ])
        working_clone.index.commit("add rule + table with ref")
        working_clone.remotes.origin.push()

        result = await sync_service.desktop_sync(confirm_deletes=True)
        assert result.success is True, f"Sync failed: {result}"

        db_session.expire_all()
        rule = await db_session.get(PolicyRule, UUIDType(rule_id))
        assert rule is not None, "PolicyRule must exist before table import resolves $ref"

        table = await db_session.get(Table, UUIDType(table_id))
        assert table is not None
        assert table.name == "work_orders"


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_private_mcp_catalog_round_trip_does_not_share_or_replace_credentials(db_session):
    from bifrost.manifest import ManifestMCPConnection
    from src.models.orm.external_mcp import MCPConnection, MCPServer
    from src.services.manifest_generator import serialize_mcp_connection
    from src.services.manifest_import import ManifestResolver

    server = MCPServer(name=f"private-{uuid4()}", server_url="https://example.com/mcp", allow_personal_connections=True)
    db_session.add(server)
    await db_session.flush()
    resolver = ManifestResolver(db_session)
    cid, sid = str(uuid4()), str(server.id)
    entry = ManifestMCPConnection(
        organization_id=None, client_id="registered", token_endpoint_auth_method="client_secret_basic",
        use_personal_connections=True,
    )
    try:
        await resolver._resolve_mcp_connection(cid, entry, {sid}, server_id=sid)
        connection = await db_session.get(MCPConnection, UUID(cid))
        assert connection.organization_id is None
        assert connection.token_endpoint_auth_method == "client_secret_basic"
        connection.encrypted_client_secret = "local-only"
        await db_session.flush()
        snapshot = serialize_mcp_connection(connection)
        assert "local-only" not in snapshot.model_dump_json()
        assert snapshot == entry
        moved = snapshot.model_copy(update={"organization_id": str(uuid4())})
        with pytest.raises(ValueError, match="Cannot move"):
            await resolver._resolve_mcp_connection(cid, moved, {sid}, server_id=sid)
        await resolver._resolve_mcp_connection(cid, snapshot, {sid}, server_id=sid)
        await db_session.refresh(connection)
        assert connection.encrypted_client_secret == "local-only"
        assert connection.organization_id is None and connection.use_personal_connections
    finally:
        await db_session.execute(delete(MCPServer).where(MCPServer.id == server.id))
        await db_session.flush()
