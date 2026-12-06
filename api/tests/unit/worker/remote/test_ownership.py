"""Persisted remote API owner-generation fencing contracts."""

from __future__ import annotations

from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from src.models.orm.execution_workers import ExecutionWorker
from src.models.orm.package_changes import PackageChange
from src.services.worker_pool import claims
from src.worker.remote import ownership
from src.worker.remote.fencing import LeaseRef, remote_owner_context


@pytest.mark.parametrize(("form", "state"), [("static", "starting"), ("job", "ready"), ("external", "ready")])
async def test_startup_hello_captures_package_generation_before_helper_and_preserves_it_on_takeover(
    async_session_factory, monkeypatch, form: str, state: str,
) -> None:
    @asynccontextmanager
    async def context():
        async with async_session_factory() as session:
            yield session
            await session.commit()

    monkeypatch.setattr(ownership, "get_liveness_db_context", context)
    monkeypatch.setattr(claims, "get_liveness_db_context", context)
    worker_id, launcher, first_owner = uuid4(), uuid4(), uuid4()
    run_id = str(uuid4())

    async def record_change() -> int:
        async with context() as db:
            change = PackageChange(action="install", package="fixture", run_id=run_id)
            db.add(change)
            await db.flush()
            return change.id

    async def checkpoint() -> int | None:
        async with context() as db:
            return await db.scalar(
                select(ExecutionWorker.package_generation).where(ExecutionWorker.id == worker_id)
            )

    async with context() as db:
        db.add(ExecutionWorker(id=worker_id, form=form, state=state, resource_class="standard"))
    try:
        before_install = await record_change()
        first = await ownership.acquire_remote_owner(
            worker_id=worker_id, owner_id=first_owner, launcher_id=launcher,
            nonce_digest="a" * 64, hello_sequence=1, before_package_setup=True,
        )
        assert first is not None
        assert await checkpoint() == before_install

        during_install = await record_change()
        assert during_install > before_install
        assert await ownership.release_remote_owner(first)
        takeover = await ownership.acquire_remote_owner(
            worker_id=worker_id, owner_id=uuid4(), launcher_id=launcher,
            nonce_digest="b" * 64, hello_sequence=2, before_package_setup=True,
        )
        assert takeover is not None
        with remote_owner_context(LeaseRef(takeover)):
            assert await claims.heartbeat_worker(
                worker_id, active_runs=0, runs_handled=0, package_generation=None,
                memory_pressured=False, memory_budget_bytes=None, memory_reserved_bytes=0,
            ) == state
        assert await checkpoint() == before_install
    finally:
        async with context() as db:
            await db.execute(delete(PackageChange).where(PackageChange.run_id == run_id))
            await db.execute(delete(ExecutionWorker).where(ExecutionWorker.id == worker_id))


@pytest.mark.asyncio
async def test_active_owner_blocks_replacement_and_stale_generation_cannot_renew(
    async_session_factory, monkeypatch
) -> None:
    @asynccontextmanager
    async def context():
        async with async_session_factory() as session:
            yield session
            await session.commit()

    monkeypatch.setattr(ownership, "get_liveness_db_context", context)
    worker_id = uuid4()
    async with async_session_factory() as session:
        session.add(ExecutionWorker(
            id=worker_id, form="job", state="ready", resource_class="standard",
        ))
        await session.commit()
    owner, replacement, launcher = uuid4(), uuid4(), uuid4()
    try:
        first = await ownership.acquire_remote_owner(
            worker_id=worker_id, owner_id=owner, launcher_id=launcher,
            nonce_digest="a" * 64, hello_sequence=1,
        )
        assert first is not None
        assert await ownership.acquire_remote_owner(
            worker_id=worker_id, owner_id=replacement, launcher_id=launcher,
            nonce_digest="b" * 64, hello_sequence=2,
        ) is None

        current = await ownership.acquire_remote_owner(
            worker_id=worker_id, owner_id=owner, launcher_id=launcher,
            nonce_digest="b" * 64, hello_sequence=2,
        )
        assert current is not None
        assert current.session_generation == first.session_generation + 1
        assert not await ownership.renew_remote_owner(first)
        assert not await ownership.owns_remote_session(first)
        assert await ownership.owns_remote_session(current)
    finally:
        async with async_session_factory() as session:
            await session.execute(delete(ExecutionWorker).where(ExecutionWorker.id == worker_id))
            await session.commit()


@pytest.mark.asyncio
async def test_terminal_ack_holds_owner_lock_until_its_bounded_send_finishes(
    async_session_factory, monkeypatch,
) -> None:
    import asyncio
    from datetime import datetime, timedelta, timezone
    from unittest.mock import AsyncMock, Mock

    from sqlalchemy import select
    from sqlalchemy.exc import DBAPIError

    from src.worker.remote.fencing import LeaseRef
    from src.worker.remote.host import Bridge

    worker_id, owner_id, launcher_id = uuid4(), uuid4(), uuid4()
    lease = ownership.RemoteOwnerLease(worker_id, owner_id, launcher_id, 1)
    sending, finish_send = asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def context():
        async with async_session_factory() as db:
            yield db
            await db.commit()

    async def send(_frame):
        sending.set()
        await finish_send.wait()

    monkeypatch.setattr("src.worker.remote.host.get_db_context", context)
    async with async_session_factory() as db:
        db.add(ExecutionWorker(
            id=worker_id, form="static", state="ready", resource_class="standard",
            remote_owner_id=owner_id, remote_launcher_id=launcher_id, remote_session_generation=1,
            remote_owner_lease_expires_at=datetime.now(timezone.utc) + timedelta(minutes=1),
        ))
        await db.commit()
    bridge = Bridge(Mock(send_text=AsyncMock(side_effect=send)), {
        "current": 1, "limit": 100, "hostname": "test", "requirements": {},
    }, lease)
    bridge.lease_ref = LeaseRef(lease)
    ack = asyncio.create_task(bridge.acknowledge("terminal"))
    try:
        await sending.wait()
        # A cross-host owner update requires this exclusive lock. It cannot
        # pass the ACK's shared fence while the network send is suspended.
        async with async_session_factory() as db:
            with pytest.raises(DBAPIError) as blocked:
                await db.scalar(select(ExecutionWorker.id).where(
                    ExecutionWorker.id == worker_id
                ).with_for_update(nowait=True))
            assert blocked.value.orig.sqlstate == "55P03"
        finish_send.set()
        assert await ack is None
        async with async_session_factory() as db:
            assert await db.scalar(select(ExecutionWorker.id).where(
                ExecutionWorker.id == worker_id
            ).with_for_update(nowait=True)) == worker_id
    finally:
        finish_send.set()
        await asyncio.gather(ack, return_exceptions=True)
        async with async_session_factory() as db:
            await db.execute(delete(ExecutionWorker).where(ExecutionWorker.id == worker_id))
            await db.commit()
