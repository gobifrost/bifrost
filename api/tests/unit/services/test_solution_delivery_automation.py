"""Automatic Solution Git delivery scheduling and webhook filtering."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services.solutions.automation import _webhook_matches, is_due_for_reconciliation


def test_webhook_delivery_is_reconciled_after_six_hours() -> None:
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    solution = SimpleNamespace(git_auto_deploy="webhook", git_last_checked_at=now - timedelta(hours=6))

    assert is_due_for_reconciliation(solution, now=now)


def test_branch_frequency_waits_for_its_selected_interval() -> None:
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    solution = SimpleNamespace(git_auto_deploy="hourly", git_last_checked_at=now - timedelta(minutes=59))

    assert not is_due_for_reconciliation(solution, now=now)


def test_push_matches_the_repository_default_branch_and_rejects_deletions() -> None:
    solution = SimpleNamespace(git_tracking="branch", git_ref=None)
    payload = {
        "ref": "refs/heads/main",
        "after": "a" * 40,
        "deleted": False,
        "repository": {"default_branch": "main"},
    }

    assert _webhook_matches(solution, "push", payload)
    assert not _webhook_matches(solution, "push", {**payload, "deleted": True})


def test_only_published_stable_releases_trigger_release_tracking() -> None:
    solution = SimpleNamespace(git_tracking="latest_release")
    stable = {"draft": False, "prerelease": False}
    payload = {"action": "published", "release": stable}
    assert _webhook_matches(solution, "release", payload)
    for release in ({}, {**stable, "draft": True}, {**stable, "prerelease": True}):
        assert not _webhook_matches(solution, "release", {**payload, "release": release})
    assert not _webhook_matches(solution, "release", {**payload, "action": "deleted"})


@pytest.mark.asyncio
async def test_scheduled_sweep_only_queues_changed_due_installs(monkeypatch):
    from contextlib import asynccontextmanager
    from unittest.mock import AsyncMock, MagicMock

    from src.services.solutions import automation

    db = MagicMock()
    db.commit = AsyncMock()
    now = datetime.now(timezone.utc)

    def install(sha, checked=None):
        return SimpleNamespace(status="active", git_auto_deploy="hourly",
                               git_last_checked_at=checked, git_deployed_sha=sha)

    changed = install("a" * 40)
    unchanged = install("b" * 40)
    early = install("a" * 40, now)
    result = MagicMock()
    result.scalars.return_value.all.return_value = [changed, unchanged, early]
    db.execute = AsyncMock(return_value=result)

    @asynccontextmanager
    async def context():
        yield db

    remote = AsyncMock(return_value="b" * 40)
    job = object()
    enqueue = AsyncMock(return_value=(job, False))
    publish = AsyncMock()
    monkeypatch.setattr(automation, "get_db_context", context)
    monkeypatch.setattr(automation, "_checkout_sha", remote)
    monkeypatch.setattr(automation, "enqueue_automatic_delivery", enqueue)
    monkeypatch.setattr(automation, "publish_platform_job_update", publish)
    assert await automation.reconcile_automatic_solution_deployments() == {"checked": 2, "queued": 1}
    assert remote.await_count == 2
    enqueue.assert_awaited_once_with(db, changed, target_sha="b" * 40)
    publish.assert_awaited_once_with(job)
    assert changed.git_last_checked_at == unchanged.git_last_checked_at
    assert early.git_last_checked_at == now
