"""Rehearse ``alembic/versions/20261221_embed_signed_field.py`` on populated tables.

Builds a disposable database at the migration's ``down_revision``, seeds form
embed secrets with each stored scheme, upgrades to head, and checks that only
secrets that signed ``agent_id`` keep a signed field. It then downgrades and
checks that the scheme column is restored from the signed field.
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

PREVIOUS_REVISION = "20261220_agent_sent_receipts"
REVISION = "20261221_embed_signed_field"
_READ_QUERIES = {
    "signed_field": sa.text("SELECT id, signed_field FROM form_embed_secrets"),
    "hmac_scheme": sa.text("SELECT id, hmac_scheme FROM form_embed_secrets"),
}


def _downgrade(database_url: str, revision: str) -> None:
    with _temporary_migration_database_url(database_url):
        command.downgrade(_alembic_config(), revision)


async def _seed(database_url: str, form_id: str, schemes: dict[str, str]) -> None:
    async def seed(connection: AsyncConnection) -> None:
        await connection.execute(
            sa.text(
                "INSERT INTO forms (id, name, created_by) "
                "VALUES (CAST(:id AS uuid), 'Rehearsal form', 'migration-rehearsal')"
            ),
            {"id": form_id},
        )
        for secret_id, scheme in schemes.items():
            await connection.execute(
                sa.text(
                    "INSERT INTO form_embed_secrets "
                    "(id, form_id, name, secret_encrypted, hmac_scheme, is_active) "
                    "VALUES (CAST(:id AS uuid), CAST(:form_id AS uuid), :name, 'x', :scheme, TRUE)"
                ),
                {"id": secret_id, "form_id": form_id, "name": scheme, "scheme": scheme},
            )

    await _run_in_database(database_url, seed)


async def _read(database_url: str, column: str) -> dict[str, str | None]:
    async def read(connection: AsyncConnection) -> dict[str, str | None]:
        rows = await connection.execute(_READ_QUERIES[column])
        return {str(row[0]): row[1] for row in rows}

    return await _run_in_database(database_url, read)


async def _columns(database_url: str, table: str) -> set[str]:
    async def read(connection: AsyncConnection) -> set[str]:
        rows = await connection.execute(
            sa.text(
                "SELECT column_name FROM information_schema.columns WHERE table_name = :table"
            ),
            {"table": table},
        )
        return {str(row[0]) for row in rows}

    return await _run_in_database(database_url, read)


def test_signed_field_migration_round_trip() -> None:
    database_name = f"bifrost_r2b_rehearsal_{uuid4().hex[:12]}"
    _assert_safe_database_name(database_name)
    database_url = _direct_database_url(database_name)
    all_fields, agent_id, withdrawn = str(uuid4()), str(uuid4()), str(uuid4())

    try:
        asyncio.run(_create_database(database_name))
        _upgrade(database_url, PREVIOUS_REVISION)
        asyncio.run(
            _seed(
                database_url,
                str(uuid4()),
                {all_fields: "shopify", agent_id: "halopsa", withdrawn: "standard_v2"},
            )
        )

        _upgrade(database_url, REVISION)
        assert asyncio.run(_read(database_url, "signed_field")) == {
            all_fields: None,
            agent_id: "agent_id",
            withdrawn: None,
        }
        for table in ("app_embed_secrets", "form_embed_secrets"):
            columns = asyncio.run(_columns(database_url, table))
            assert "signed_field" in columns
            assert "hmac_scheme" not in columns

        _downgrade(database_url, PREVIOUS_REVISION)
        assert asyncio.run(_read(database_url, "hmac_scheme")) == {
            all_fields: "shopify",
            agent_id: "halopsa",
            withdrawn: "shopify",
        }
        for table in ("app_embed_secrets", "form_embed_secrets"):
            assert "signed_field" not in asyncio.run(_columns(database_url, table))
    finally:
        asyncio.run(_drop_database(database_name))
