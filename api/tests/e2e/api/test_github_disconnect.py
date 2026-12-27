"""Disconnect transaction boundaries against PostgreSQL; no GitHub credentials required."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from src.core.database import get_db_context
from src.routers import github
from src.services.github_config import delete_github_config, get_github_config, save_github_config

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


@pytest.mark.parametrize("scrub_fails", [False, True])
async def test_disconnect_releases_request_transaction_before_scrub(monkeypatch, scrub_fails):
    """Keep config until scrub succeeds, without holding the authorization transaction."""
    async with get_db_context() as setup_db:
        await save_github_config(
            setup_db, None, token="synthetic-disconnect-test-token",
            repo_url="https://github.com/example/disconnect-test.git",
            branch="main", updated_by="disconnect-regression",
        )
    try:
        async with get_db_context() as request_db:
            # Tag the request transaction itself. PgBouncer can immediately
            # reuse its backend PID for another transaction after commit.
            lock_key = uuid4().int >> 65
            await request_db.execute(
                text("SELECT pg_advisory_xact_lock(:key)"), {"key": lock_key}
            )
            assert request_db.in_transaction()

            async def scrub():
                assert not request_db.in_transaction()
                async with get_db_context() as observer:
                    lock_released = await observer.scalar(
                        text("SELECT pg_try_advisory_xact_lock(:key)"),
                        {"key": lock_key},
                    )
                    assert lock_released is True
                    assert await get_github_config(observer, None) is not None
                if scrub_fails:
                    raise RuntimeError("synthetic scrub failure")

            async def delete_in_fresh_session(db, org_id):
                assert db is not request_db
                await delete_github_config(db, org_id)

            monkeypatch.setattr(github.GitRepoManager, "remove_stored_credentials", AsyncMock(side_effect=scrub))
            monkeypatch.setattr(github, "delete_github_config", delete_in_fresh_session)
            if scrub_fails:
                with pytest.raises(HTTPException) as error:
                    await github.disconnect_github(SimpleNamespace(org_id=None), None, request_db)
                assert error.value.status_code == 500
                assert error.value.detail == "Failed to disconnect GitHub"
            else:
                result = await github.disconnect_github(SimpleNamespace(org_id=None), None, request_db)
                assert result == {"success": True, "message": "GitHub integration disconnected"}

        async with get_db_context() as verify_db:
            assert (await get_github_config(verify_db, None) is not None) == scrub_fails
    finally:
        async with get_db_context() as cleanup_db:
            await delete_github_config(cleanup_db, None)
