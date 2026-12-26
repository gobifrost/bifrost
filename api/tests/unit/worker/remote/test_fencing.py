"""Remote API-owner context is carried by the tasks that mutate work."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError

from src.models.orm.execution_workers import ExecutionWorker
from src.services.worker_pool import claims
from src.worker.remote.fencing import LeaseRef, fence_owner_lease, fence_remote_owner, remote_owner_context
from src.worker.remote.ownership import RemoteOwnerLease


def _lease(generation: int = 1) -> RemoteOwnerLease:
    return RemoteOwnerLease(
        worker_id=uuid4(),
        owner_id=uuid4(),
        launcher_id=uuid4(),
        session_generation=generation,
    )


def test_remote_owner_context_observes_a_same_owner_reconnect() -> None:
    ref = LeaseRef(_lease())

    with remote_owner_context(ref):
        assert ref.lease.session_generation == 1
        ref.lease = replace(ref.lease, session_generation=2)
        assert ref.lease.session_generation == 2


@pytest.mark.asyncio
async def test_fence_holds_the_worker_row_lock_until_the_result_transaction_commits(
    async_session_factory,
) -> None:
    worker_id, owner_id, launcher_id = uuid4(), uuid4(), uuid4()
    lease = RemoteOwnerLease(worker_id, owner_id, launcher_id, 1)
    async with async_session_factory() as session:
        session.add(
            ExecutionWorker(
                id=worker_id,
                form="static",
                state="ready",
                resource_class="standard",
                remote_owner_id=owner_id,
                remote_launcher_id=launcher_id,
                remote_session_generation=1,
                remote_owner_lease_expires_at=(
                    datetime.now(timezone.utc) + timedelta(minutes=1)
                ),
            )
        )
        await session.commit()

    try:
        async with async_session_factory() as result_session:
            with remote_owner_context(LeaseRef(lease)):
                assert await fence_remote_owner(result_session)
                async with async_session_factory() as replacement_session:
                    await replacement_session.execute(text("SET LOCAL lock_timeout = '100ms'"))
                    with pytest.raises(DBAPIError):
                        await replacement_session.execute(
                            update(ExecutionWorker)
                            .where(ExecutionWorker.id == worker_id)
                            .values(remote_owner_id=uuid4())
                        )
                    await replacement_session.rollback()
                await result_session.commit()
    finally:
        async with async_session_factory() as session:
            await session.execute(delete(ExecutionWorker).where(ExecutionWorker.id == worker_id))
            await session.commit()


async def test_static_drain_ack_is_fenced_and_draining_owners_can_only_finish_work(
    async_session_factory, monkeypatch,
) -> None:
    lease = _lease(generation=2)
    monkeypatch.setattr(claims, "get_liveness_db_context", async_session_factory.begin)
    async with async_session_factory.begin() as db:
        db.add(ExecutionWorker(
            id=lease.worker_id,
            form="static",
            state="draining",
            remote_owner_id=lease.owner_id,
            remote_launcher_id=lease.launcher_id,
            remote_session_generation=lease.session_generation,
            remote_owner_lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        ))

    async def acknowledged_at() -> datetime | None:
        async with async_session_factory() as db:
            return await db.scalar(select(ExecutionWorker.drain_acknowledged_at).where(
                ExecutionWorker.id == lease.worker_id,
            ))

    try:
        await claims.acknowledge_drain(lease.worker_id)
        assert await acknowledged_at() is None
        with remote_owner_context(LeaseRef(replace(lease, session_generation=1))):
            await claims.acknowledge_drain(lease.worker_id)
        assert await acknowledged_at() is None

        with remote_owner_context(LeaseRef(lease)):
            async with async_session_factory() as db:
                assert not await fence_remote_owner(db, claiming=True)
                assert await fence_remote_owner(db)
            await claims.acknowledge_drain(lease.worker_id)
            first = await acknowledged_at()
            await claims.acknowledge_drain(lease.worker_id)
        assert first is not None
        assert await acknowledged_at() == first
    finally:
        async with async_session_factory.begin() as db:
            await db.execute(delete(ExecutionWorker).where(ExecutionWorker.id == lease.worker_id))


async def test_owner_lease_fence_reports_the_time_left_and_locks_the_row_in_one_statement(
    async_session_factory,
) -> None:
    from tests.helpers.statements import recorded_statements

    lease = _lease(generation=2)
    async with async_session_factory.begin() as db:
        db.add(ExecutionWorker(
            id=lease.worker_id,
            form="static",
            state="ready",
            remote_owner_id=lease.owner_id,
            remote_launcher_id=lease.launcher_id,
            remote_session_generation=lease.session_generation,
            remote_owner_lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        ))

    try:
        async with async_session_factory() as db:
            with recorded_statements() as statements:
                seconds = await fence_owner_lease(db, lease)
            assert len(statements) == 1
            assert seconds is not None and 30 < seconds <= 60
            async with async_session_factory() as replacement:
                await replacement.execute(text("SET LOCAL lock_timeout = '100ms'"))
                with pytest.raises(DBAPIError):
                    await replacement.execute(
                        update(ExecutionWorker)
                        .where(ExecutionWorker.id == lease.worker_id)
                        .values(remote_owner_id=uuid4())
                    )
                await replacement.rollback()

        for stale in (
            replace(lease, session_generation=1),
            replace(lease, owner_id=uuid4()),
            replace(lease, launcher_id=uuid4()),
        ):
            async with async_session_factory() as db:
                assert await fence_owner_lease(db, stale) is None

        async with async_session_factory.begin() as db:
            await db.execute(
                update(ExecutionWorker)
                .where(ExecutionWorker.id == lease.worker_id)
                .values(remote_owner_lease_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
            )
        async with async_session_factory() as db:
            assert await fence_owner_lease(db, lease) is None
    finally:
        async with async_session_factory.begin() as db:
            await db.execute(delete(ExecutionWorker).where(ExecutionWorker.id == lease.worker_id))
