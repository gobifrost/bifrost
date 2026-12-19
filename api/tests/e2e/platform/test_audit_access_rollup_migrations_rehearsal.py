"""Rehearse the audit workflow index, delete trigger and lock key migrations.

The downgrade must restore exactly the triggers, trigger function and indexes
that 20270104 left behind.
"""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.e2e.platform.test_r2b_roles_migration_rehearsal import (
    _alembic_config,
    _assert_safe_database_name,
    _create_database,
    _direct_database_url,
    _drop_database,
    _run_in_database,
    _temporary_migration_database_url,
    _upgrade,
)

pytestmark = pytest.mark.e2e

BEFORE = "20270104_audit_access_rollups"


def _downgrade(database_url: str, revision: str) -> None:
    with _temporary_migration_database_url(database_url):
        command.downgrade(_alembic_config(), revision)


async def _audit_schema(database_url: str) -> dict[str, dict[str, str]]:
    async def read(connection: AsyncConnection) -> dict[str, dict[str, str]]:
        triggers = await connection.execute(
            sa.text(
                "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger "
                "WHERE tgrelid = 'audit_logs'::regclass AND NOT tgisinternal"
            )
        )
        indexes = await connection.execute(
            sa.text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'audit_logs'")
        )
        functions = await connection.execute(
            sa.text(
                "SELECT proname, prosrc FROM pg_proc WHERE proname IN "
                "('invalidate_changed_audit_access_rollups', 'invalidate_deleted_audit_access_rollups')"
            )
        )
        lock_key = await connection.execute(
            sa.text("""
                SELECT provolatile::text,
                       audit_access_rollup_lock_key(TIMESTAMPTZ '2026-11-01 01:00-04'),
                       audit_access_rollup_lock_key(TIMESTAMPTZ '2026-11-01 01:00-05')
                FROM pg_proc
                WHERE oid = 'audit_access_rollup_lock_key(timestamptz)'::regprocedure
            """)
        )
        volatility, first, second = lock_key.one()
        return {
            "lock_key": {"volatility": volatility, "first": str(first), "second": str(second)},
            "triggers": {str(name): str(definition) for name, definition in triggers.all()},
            "indexes": {str(name): str(definition) for name, definition in indexes.all()},
            "functions": {str(name): str(source) for name, source in functions.all()},
        }

    return await _run_in_database(database_url, read)


async def _create_index(database_url: str, ddl: str) -> None:
    async def create(connection: AsyncConnection) -> None:
        await connection.execute(sa.text(ddl))

    await _run_in_database(database_url, create)


def test_audit_rollup_migrations_round_trip() -> None:
    database_name = f"bifrost_r2b_rehearsal_{uuid4().hex[:12]}"
    _assert_safe_database_name(database_name)
    database_url = _direct_database_url(database_name)
    try:
        asyncio.run(_create_database(database_name))
        _upgrade(database_url, BEFORE)
        before = asyncio.run(_audit_schema(database_url))

        # Rehearse a restart after CREATE INDEX committed and before the old index was dropped.
        asyncio.run(_create_index(
            database_url,
            "CREATE INDEX ix_audit_logs_access_check_unnamed ON audit_logs (created_at, id) "
            "WHERE action = 'access.check' AND (details ->> 'workflow_id') IS NULL",
        ))
        _upgrade(database_url, "head")
        at_head = asyncio.run(_audit_schema(database_url))
        # Both occurrences of the repeated local hour must still lock the original UTC buckets.
        assert before["lock_key"]["volatility"] == "i"
        assert at_head["lock_key"] == {**before["lock_key"], "volatility": "s"}
        assert "ix_audit_logs_access_check_workflow" not in at_head["indexes"]
        assert at_head["indexes"]["ix_audit_logs_access_check_unnamed"].endswith(
            "(created_at, id) WHERE (((action)::text = 'access.check'::text) "
            "AND ((details ->> 'workflow_id'::text) IS NULL))"
        )
        assert "AFTER INSERT OR UPDATE OF" in at_head["triggers"]["invalidate_audit_access_rollups"]
        assert at_head["triggers"]["invalidate_deleted_audit_access_rollups"] == (
            "CREATE TRIGGER invalidate_deleted_audit_access_rollups AFTER DELETE ON public.audit_logs "
            "REFERENCING OLD TABLE AS deleted_audit_logs FOR EACH STATEMENT "
            "EXECUTE FUNCTION invalidate_deleted_audit_access_rollups()"
        )

        asyncio.run(_create_index(database_url, before["indexes"]["ix_audit_logs_access_check_workflow"]))
        _downgrade(database_url, BEFORE)
        assert asyncio.run(_audit_schema(database_url)) == before
    finally:
        asyncio.run(_drop_database(database_name))
