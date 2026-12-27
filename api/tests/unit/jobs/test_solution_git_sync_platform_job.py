"""Platform-job handler behavior for managed Solution Git updates."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from shared.app_build_errors import AppBuildMemoryError
from src.jobs.platform.base import PlatformJobFailure
from src.jobs.platform.solution_git_sync import (
    SOLUTION_GIT_SYNC_DEFINITION,
    SolutionGitSyncPayload,
    run_solution_git_sync,
)
from src.models.orm.solutions import Solution
from src.services.solutions.deploy import SolutionFinalizeIncomplete, SolutionTableDataConflict
from src.services.solutions.git_sync import NotASolutionWorkspace


def test_solution_git_sync_definition_has_durable_per_install_policy() -> None:
    policy = SOLUTION_GIT_SYNC_DEFINITION.policy

    assert SOLUTION_GIT_SYNC_DEFINITION.job_type == "solution.git_sync"
    assert SOLUTION_GIT_SYNC_DEFINITION.payload_model is SolutionGitSyncPayload
    assert SOLUTION_GIT_SYNC_DEFINITION.payload_version == 3
    assert SOLUTION_GIT_SYNC_DEFINITION.payload_model_for_version(1) is SolutionGitSyncPayload
    assert SOLUTION_GIT_SYNC_DEFINITION.payload_model_for_version(2) is SolutionGitSyncPayload
    assert policy.timeout_seconds == 60 * 60
    assert policy.max_attempts == 2
    assert policy.retry_on_runner_loss is True
    assert policy.allow_running_cancellation is True


def test_solution_git_sync_payload_fences_an_automatic_delivery_to_its_commit() -> None:
    """Automatic delivery records the commit it observed, unlike a manual sync."""
    target_sha = "a" * 40

    automatic = SolutionGitSyncPayload(
        solution_id=uuid4(),
        target_sha=target_sha,
        automatic=True,
    )
    manual = SolutionGitSyncPayload(solution_id=uuid4())

    assert automatic.target_sha == target_sha
    assert automatic.automatic is True
    assert manual.target_sha is None
    assert manual.automatic is False


@pytest.mark.asyncio
async def test_solution_git_sync_runs_the_existing_single_writer_and_clears_update_badge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    solution = Solution(
        id=uuid4(),
        slug="managed-git",
        name="Managed Git",
        git_connected=True,
        git_repo_url="https://example.test/managed-git.git",
        update_available_version="2.0.0",
    )
    db = SimpleNamespace(get=AsyncMock(return_value=solution), commit=AsyncMock())
    context = SimpleNamespace(requested_by_user_id=str(uuid4()), report=AsyncMock(), log=AsyncMock())
    sync = AsyncMock()

    @asynccontextmanager
    async def fake_db_context():
        yield db

    monkeypatch.setattr(
        "src.jobs.platform.solution_git_sync.get_db_context", fake_db_context
    )
    monkeypatch.setattr(
        "src.services.solutions.git_sync.sync", sync
    )

    result = await run_solution_git_sync(
        context, SolutionGitSyncPayload(solution_id=solution.id)
    )

    assert result == {"solution_id": str(solution.id), "status": "synced"}
    sync.assert_awaited_once_with(db, solution, expected_sha=None)
    assert solution.update_available_version is None
    db.commit.assert_awaited_once()
    assert context.report.await_args_list[-1].kwargs == {"percent": 100}


@pytest.mark.asyncio
async def test_solution_git_sync_retries_when_the_single_writer_only_queued_a_pending_rerun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lock-contended sync is not a completed Git update."""
    solution = Solution(
        id=uuid4(),
        slug="managed-git",
        name="Managed Git",
        git_connected=True,
        git_repo_url="https://example.test/managed-git.git",
        update_available_version="2.0.0",
    )
    db = SimpleNamespace(get=AsyncMock(return_value=solution), commit=AsyncMock())

    @asynccontextmanager
    async def fake_db_context():
        yield db

    monkeypatch.setattr(
        "src.jobs.platform.solution_git_sync.get_db_context", fake_db_context
    )
    monkeypatch.setattr(
        "src.services.solutions.git_sync.sync", AsyncMock(return_value=False)
    )

    with pytest.raises(PlatformJobFailure) as error:
        await run_solution_git_sync(
            SimpleNamespace(requested_by_user_id=str(uuid4()), report=AsyncMock(), log=AsyncMock()),
            SolutionGitSyncPayload(solution_id=solution.id),
        )

    assert error.value.code == "solution_git_sync_deferred"
    assert error.value.retryable is True
    assert solution.update_available_version == "2.0.0"
    db.commit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "code"), [
    (NotASolutionWorkspace("descriptor missing"), "invalid_solution_workspace"),
    (SolutionTableDataConflict("cannot remove populated table"), "solution_table_data_conflict"),
])
async def test_solution_git_sync_reports_non_retryable_deploy_failure(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, code: str,
) -> None:
    solution = Solution(
        id=uuid4(),
        slug="managed-git",
        name="Managed Git",
        git_connected=True,
        git_repo_url="https://example.test/managed-git.git",
    )
    db = SimpleNamespace(get=AsyncMock(return_value=solution), commit=AsyncMock())

    @asynccontextmanager
    async def fake_db_context():
        yield db

    monkeypatch.setattr(
        "src.jobs.platform.solution_git_sync.get_db_context", fake_db_context
    )
    monkeypatch.setattr(
        "src.services.solutions.git_sync.sync",
        AsyncMock(side_effect=failure),
    )

    with pytest.raises(PlatformJobFailure) as error:
        await run_solution_git_sync(
            SimpleNamespace(requested_by_user_id=str(uuid4()), report=AsyncMock(), log=AsyncMock()),
            SolutionGitSyncPayload(solution_id=solution.id),
        )

    assert error.value.code == code
    assert error.value.message == str(failure)
    assert error.value.retryable is False


@pytest.mark.asyncio
async def test_solution_git_sync_keeps_update_badge_when_storage_finalization_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    solution = Solution(
        id=uuid4(),
        slug="managed-git",
        name="Managed Git",
        git_connected=True,
        git_repo_url="https://example.test/managed-git.git",
        update_available_version="2.0.0",
    )
    db = SimpleNamespace(get=AsyncMock(return_value=solution), commit=AsyncMock())
    context = SimpleNamespace(requested_by_user_id=str(uuid4()), report=AsyncMock(), log=AsyncMock())

    @asynccontextmanager
    async def fake_db_context():
        yield db

    monkeypatch.setattr(
        "src.jobs.platform.solution_git_sync.get_db_context", fake_db_context
    )
    monkeypatch.setattr(
        "src.services.solutions.git_sync.sync",
        AsyncMock(side_effect=SolutionFinalizeIncomplete(str(solution.id))),
    )

    with pytest.raises(PlatformJobFailure) as error:
        await run_solution_git_sync(
            context, SolutionGitSyncPayload(solution_id=solution.id)
        )

    assert error.value.code == "solution_git_finalize_incomplete"
    assert solution.update_available_version == "2.0.0"
    db.commit.assert_not_awaited()
    assert all(
        report.kwargs.get("percent") != 100
        for report in context.report.await_args_list
    )


@pytest.mark.asyncio
async def test_solution_git_sync_preserves_build_memory_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    solution = Solution(
        id=uuid4(),
        slug="managed-git",
        name="Managed Git",
        git_connected=True,
        git_repo_url="https://example.test/managed-git.git",
    )
    db = SimpleNamespace(get=AsyncMock(return_value=solution), commit=AsyncMock())

    @asynccontextmanager
    async def fake_db_context():
        yield db

    monkeypatch.setattr(
        "src.jobs.platform.solution_git_sync.get_db_context", fake_db_context
    )
    monkeypatch.setattr(
        "src.services.solutions.git_sync.sync",
        AsyncMock(side_effect=AppBuildMemoryError()),
    )

    with pytest.raises(PlatformJobFailure) as failure:
        await run_solution_git_sync(
            SimpleNamespace(requested_by_user_id=str(uuid4()), report=AsyncMock(), log=AsyncMock()),
            SolutionGitSyncPayload(solution_id=solution.id),
        )

    assert failure.value.code == "memory_pressure"
    assert failure.value.retryable is False
    assert "increase the build container's memory limit" in failure.value.message


@pytest.mark.asyncio
async def test_queued_delivery_stops_when_the_solution_subfolder_changes(monkeypatch):
    solution = Solution(
        id=uuid4(), slug="catalog", name="Catalog", git_connected=True,
        git_repo_url="https://github.com/example/catalog", repo_subpath="new",
        git_tracking="branch", git_ref="main", git_auto_deploy="hourly",
        git_auto_deploy_user_id=uuid4(),
    )
    payload = SolutionGitSyncPayload(
        solution_id=solution.id, automatic=True, target_sha="b" * 40,
        git_repo_url=solution.git_repo_url, git_tracking="branch", git_ref="main",
        git_auto_deploy="hourly", git_auto_deploy_user_id=solution.git_auto_deploy_user_id,
        repo_subpath="previous",
    )

    @asynccontextmanager
    async def context():
        yield SimpleNamespace(get=AsyncMock(return_value=solution))

    sync = AsyncMock()
    monkeypatch.setattr("src.jobs.platform.solution_git_sync.get_db_context", context)
    monkeypatch.setattr("src.services.solutions.automation.automatic_delivery_caller", AsyncMock(return_value=object()))
    monkeypatch.setattr("src.services.solutions.git_sync.sync", sync)
    with pytest.raises(PlatformJobFailure) as failure:
        await run_solution_git_sync(SimpleNamespace(report=AsyncMock(), log=AsyncMock()), payload)
    assert failure.value.code == "automatic_delivery_stale"
    sync.assert_not_awaited()


@pytest.mark.asyncio
async def test_automatic_delivery_checks_bundle_permissions_as_the_consenting_actor(monkeypatch):
    from src.models.contracts.solutions import SolutionMissingPermission
    from src.services.solutions.deploy_authorization import (
        SolutionPermissionPrecheckFailed,
        deploy_job_caller,
    )

    actor_id = uuid4()
    solution = Solution(
        id=uuid4(), slug="catalog", name="Catalog", git_connected=True,
        git_repo_url="https://github.com/example/catalog", git_tracking="branch",
        git_ref="main", git_auto_deploy="hourly", git_auto_deploy_user_id=actor_id,
    )
    payload = SolutionGitSyncPayload(
        solution_id=solution.id, automatic=True, target_sha="b" * 40,
        git_repo_url=solution.git_repo_url, git_tracking="branch", git_ref="main",
        git_auto_deploy="hourly", git_auto_deploy_user_id=actor_id,
    )
    db = SimpleNamespace(get=AsyncMock(return_value=solution), commit=AsyncMock())

    @asynccontextmanager
    async def context():
        yield db

    caller = object()
    load_caller = AsyncMock(return_value=caller)
    monkeypatch.setattr("src.jobs.platform.solution_git_sync.get_db_context", context)
    monkeypatch.setattr("src.services.solutions.automation.automatic_delivery_caller", AsyncMock(return_value=caller))
    monkeypatch.setattr("src.services.solutions.deploy_authorization.load_human_caller", load_caller)

    async def reject_sync(session, install, *, expected_sha):
        assert install is solution
        assert expected_sha == payload.target_sha
        assert await deploy_job_caller(session) is caller
        raise SolutionPermissionPrecheckFailed([
            SolutionMissingPermission(id="events", name="Read and Write Events", scope="Platform", changes=[]),
        ])

    monkeypatch.setattr("src.services.solutions.git_sync.sync", reject_sync)
    with pytest.raises(PlatformJobFailure) as error:
        await run_solution_git_sync(
            SimpleNamespace(requested_by_user_id=str(actor_id), report=AsyncMock(), log=AsyncMock()),
            payload,
        )
    load_caller.assert_awaited_once_with(db, actor_id)
    assert error.value.code == "solution_permissions_missing"
    assert error.value.result is not None
    assert error.value.result["missing_permissions"][0]["name"] == "Read and Write Events"
    assert not error.value.retryable
    db.commit.assert_not_awaited()
