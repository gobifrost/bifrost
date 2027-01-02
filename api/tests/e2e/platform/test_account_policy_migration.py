"""Rehearse upgrade, older writes, and downgrade on a disposable database."""

import asyncio
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID, USER_ROLE_ID
from src.core.constants import PROVIDER_ORG_ID
from tests.e2e.platform.test_r2b_roles_migration_rehearsal import (
    _alembic_config,
    _create_database,
    _direct_database_url,
    _drop_database,
    _run_in_database,
    _temporary_migration_database_url,
    _upgrade,
)

pytestmark = pytest.mark.e2e
PREVIOUS = "20270114_audit_perm_evidence"
REVISION = "20270114_reconcile_admin"


def test_human_account_policy_transition() -> None:
    name = f"bifrost_r2b_rehearsal_{uuid4().hex[:12]}"
    url = _direct_database_url(name)
    admin, ambiguous, scoped, system, identity = (uuid4() for _ in range(5))

    async def seed(db: AsyncConnection) -> None:
        for uid in (admin, ambiguous, scoped, system, identity):
            await db.execute(text("""
                INSERT INTO users (id, email, name, is_active, is_superuser, is_verified,
                    is_registered, is_system, identity_kind, organization_id, base_role_id, mfa_enabled)
                VALUES (:id, :email, 'Rehearsal', true, :flag, true, true, :system,
                    :kind, :org, :base, false)
            """), dict(id=uid, email=f"{uid}@example.test", flag=uid != identity, system=uid == system,
                       kind="custom" if uid == identity else None, org=PROVIDER_ORG_ID if uid == scoped else None,
                       base=USER_ROLE_ID))
        params = dict(uid=admin, role=PLATFORM_ADMIN_ROLE_ID)
        await db.execute(text("INSERT INTO user_roles (user_id,role_id,assigned_by) VALUES (:uid,:role,'test')"), params)
        await db.execute(text("""
            INSERT INTO user_role_boundaries (id,user_id,role_id,kind)
            VALUES (gen_random_uuid(),:uid,:role,'platform')
        """), params)
        for days in (-1, 3, 60):
            await db.execute(text("""
                INSERT INTO human_auth_sessions (id,user_id,current_jti_hash,expires_at)
                VALUES (gen_random_uuid(),:uid,:label,now() + make_interval(days => :days))
            """), dict(uid=scoped, label=str(days), days=days))

    async def preflight(db: AsyncConnection) -> None:
        await db.execute(text("SET TRANSACTION READ ONLY"))
        query = Path(__file__).parents[3] / "alembic/versions/20270114_reconcile_admin_membership.sql"
        assert list(await db.scalars(text(query.read_text()))) == [ambiguous]

    async def resolve(db: AsyncConnection) -> None:
        assert not await db.scalar(text("""
            SELECT EXISTS (SELECT FROM information_schema.columns
                WHERE table_name='human_auth_sessions' AND column_name='absolute_expires_at')
        """))
        assert await db.scalar(text("SELECT organization_id FROM users WHERE id=:id"), dict(id=admin)) is None
        await db.execute(text("DELETE FROM users WHERE id=:id"), dict(id=ambiguous))

    async def upgrade_with_writer() -> None:
        # Mirror the v2.4.0 writer: lock the person, then insert the session.
        # Release it only after observing Alembic queued on that exact lock.
        async def write(db: AsyncConnection) -> None:
            nonlocal migration
            await db.execute(text("SELECT id FROM users WHERE id=:id FOR UPDATE"), dict(id=admin))
            migration = asyncio.create_task(asyncio.to_thread(_upgrade, url, REVISION))
            async with asyncio.timeout(10):
                while not await db.scalar(text("""
                    SELECT EXISTS (SELECT FROM pg_locks
                    WHERE relation='users'::regclass AND mode='AccessExclusiveLock'
                      AND NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))
                """)):
                    if migration.done():
                        await migration
                        pytest.fail("Migration did not wait for the active session writer")
            await db.execute(text("""
                INSERT INTO human_auth_sessions (id,user_id,current_jti_hash,expires_at)
                VALUES (gen_random_uuid(),:uid,'concurrent',now()+interval '7 days')
            """), dict(uid=admin))

        migration: asyncio.Task[None] | None = None
        try:
            await _run_in_database(url, write)
        finally:
            if migration is not None:
                await migration

    async def verify(db: AsyncConnection) -> None:
        for uid, org, flag in ((admin, PROVIDER_ORG_ID, True), (scoped, PROVIDER_ORG_ID, False),
                               (system, None, True), (identity, None, False)):
            row = (await db.execute(text("SELECT organization_id,is_superuser FROM users WHERE id=:id"),
                                    dict(id=uid))).one()
            assert tuple(row) == (org, flag)
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                await db.execute(text("UPDATE users SET organization_id=NULL WHERE id=:id"), dict(id=admin))
        await db.execute(text("DELETE FROM user_roles WHERE user_id=:id"), dict(id=admin))
        assert await db.scalar(text("SELECT is_superuser FROM users WHERE id=:id"), dict(id=admin)) is False
        legacy_insert = text("""
            INSERT INTO human_auth_sessions (id,user_id,current_jti_hash,expires_at)
            VALUES (gen_random_uuid(),:uid,:label,now()+interval '60 days')
            RETURNING absolute_expires_at
        """)
        # The concurrent insert gets the same backfill as pre-existing rows.
        bound = await db.scalar(text("""
            SELECT absolute_expires_at FROM human_auth_sessions WHERE current_jti_hash='concurrent'
        """))
        assert bound is not None
        assert bound == await db.scalar(text("""
            SELECT absolute_expires_at FROM human_auth_sessions WHERE current_jti_hash='3'
        """))
        await db.execute(text("DELETE FROM human_auth_sessions WHERE current_jti_hash='concurrent'"))
        assert await db.scalar(legacy_insert, dict(uid=admin, label="old-login")) == bound
        early = await db.scalar(text("""
            UPDATE human_auth_sessions SET absolute_expires_at=now()+interval '5 minutes'
            WHERE current_jti_hash='old-login' RETURNING absolute_expires_at
        """))
        assert await db.scalar(legacy_insert, dict(uid=admin, label="old-child")) == early
        # Model a rollback past the compatibility deadline using the same trigger function.
        async with db.begin_nested() as simulation:
            await db.execute(text("DROP TRIGGER bound_human_refresh ON human_auth_sessions"))
            await db.execute(text("""
                CREATE TRIGGER bound_human_refresh BEFORE INSERT ON human_auth_sessions
                FOR EACH ROW EXECUTE FUNCTION bound_human_refresh('2000-01-01T00:00:00Z')
            """))
            with pytest.raises(DBAPIError, match="Legacy session issuer expired"):
                async with db.begin_nested():
                    await db.scalar(legacy_insert, dict(uid=admin, label="late"))
            await simulation.rollback()
        rows = await db.execute(text("""
            SELECT current_jti_hash, expires_at, absolute_expires_at, now()
            FROM human_auth_sessions WHERE user_id=:id
        """), dict(id=scoped))
        assert {label: round((expiry-now).total_seconds()/86400) for label, expiry, _, now in rows} == {
            "-1": -1, "3": 3, "60": 30,
        }
        assert await db.scalar(text("""
            UPDATE human_auth_sessions SET expires_at=now()+interval '60 days'
            WHERE current_jti_hash='3' RETURNING expires_at=absolute_expires_at
        """))

    async def verify_rollback(db: AsyncConnection) -> None:
        await db.execute(text("""
            INSERT INTO human_auth_sessions (id,user_id,current_jti_hash,expires_at)
            VALUES (gen_random_uuid(),:uid,'rollback',now()+interval '7 days')
        """), dict(uid=admin))
        assert await db.scalar(text("SELECT is_superuser FROM users WHERE id=:id"), dict(id=admin)) is False
        assert await db.scalar(text("SELECT organization_id FROM users WHERE id=:id"), dict(id=admin)) == PROVIDER_ORG_ID

    try:
        asyncio.run(_create_database(name))
        _upgrade(url, PREVIOUS)
        asyncio.run(_run_in_database(url, seed))
        asyncio.run(_run_in_database(url, preflight))
        with pytest.raises(DBAPIError, match="require explicit review"):
            _upgrade(url, REVISION)
        asyncio.run(_run_in_database(url, resolve))
        asyncio.run(upgrade_with_writer())
        asyncio.run(_run_in_database(url, verify))
        asyncio.run(_verify_concurrent_first_save(url))
        with _temporary_migration_database_url(url):
            command.downgrade(_alembic_config(), PREVIOUS)
        asyncio.run(_run_in_database(url, verify_rollback))
    finally:
        asyncio.run(_drop_database(name))


async def _verify_concurrent_first_save(url: str) -> None:
    from sqlalchemy.ext.asyncio import AsyncSession

    from src.models.contracts.oauth_config import SessionLifetimeUpdate
    from src.services.oauth_config_service import OAuthConfigService

    ready = asyncio.Barrier(2)

    async def save(connection: AsyncConnection, days: int) -> None:
        async with AsyncSession(connection) as session:
            await ready.wait()
            await OAuthConfigService(session).set_maximum_session_days(
                SessionLifetimeUpdate(maximum_session_days=days), updated_by="test"
            )
            await session.commit()

    async def check(db: AsyncConnection) -> None:
        result = await db.execute(text("""
            SELECT value_json FROM system_configs WHERE category='oauth_sso'
            AND key='maximum_session_days' AND organization_id IS NULL
        """))
        assert result.scalar_one() in ({"value": "14"}, {"value": "21"})

    await asyncio.gather(
        _run_in_database(url, lambda db: save(db, 14)),
        _run_in_database(url, lambda db: save(db, 21)),
    )
    await _run_in_database(url, check)
