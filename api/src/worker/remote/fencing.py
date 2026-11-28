"""Transaction-scoped fencing for a remote launcher's API control owner."""

from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Iterator

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.orm.execution_workers import ExecutionWorker
from src.worker.remote.ownership import RemoteOwnerLease


@dataclass
class LeaseRef:
    """Mutable lease shared by tasks for one remote launcher session.

    A same-owner reconnect advances the generation in PostgreSQL and replaces
    ``lease`` in this object. Tasks inherited from the original connection
    therefore fence against the current generation instead of retaining an
    obsolete immutable lease value.
    """

    lease: RemoteOwnerLease


_remote_lease_ref: ContextVar[LeaseRef | None] = ContextVar(
    "remote_owner_lease_ref", default=None
)


class RemoteOwnerLost(RuntimeError):
    """A previous API owner may no longer publish execution state."""


@contextmanager
def remote_owner_context(ref: LeaseRef) -> Iterator[None]:
    """Install ``ref`` for a remote API-owner task and its child tasks."""

    token: Token[LeaseRef | None] = _remote_lease_ref.set(ref)
    try:
        yield
    finally:
        _remote_lease_ref.reset(token)


def current_remote_lease_ref() -> LeaseRef | None:
    """Return the remote-owner context for this task, if it has one."""

    return _remote_lease_ref.get()


async def fence_remote_owner(db: AsyncSession, *, for_update: bool = False) -> bool:
    """Lock and validate the current remote API owner for this transaction.

    Ordinary API, scheduler, and launcher-child callers have no context and
    remain valid. A remote API-owner task must hold a shared lock on its
    still-current worker row until the caller commits its mutation. Owner
    replacement updates that row under PostgreSQL's exclusive row lock, so it
    serializes with the protected write instead of racing a prior ``EXISTS``
    check. Callers that will update the worker row itself request ``FOR
    UPDATE``; otherwise an owner heartbeat could deadlock by trying to
    upgrade its own shared lock.
    """

    ref = current_remote_lease_ref()
    if ref is None:
        return True
    return await _lock_owner_seconds(db, ref.lease, for_update=for_update) is not None


async def lock_remote_owner_deadline(db: AsyncSession, lease: RemoteOwnerLease) -> float:
    """Lock the worker and return a conservative monotonic deadline for this lease."""
    started = time.monotonic()
    seconds = await _lock_owner_seconds(db, lease)
    if seconds is None or (deadline := started + seconds) <= time.monotonic():
        raise RemoteOwnerLost("Remote worker control ownership was lost")
    return deadline


async def _lock_owner_seconds(
    db: AsyncSession, lease: RemoteOwnerLease, *, for_update: bool = False,
) -> float | None:
    # Lock the owner row first. Do not put the expiry predicate in this
    # statement: PostgreSQL may evaluate ``now()`` before it waits on another
    # transaction's row lock, then return an already-expired lease.
    locked_owner = (
        select(ExecutionWorker.id, ExecutionWorker.remote_owner_lease_expires_at)
        .where(
            ExecutionWorker.id == lease.worker_id,
            ExecutionWorker.remote_owner_id == lease.owner_id,
            ExecutionWorker.remote_launcher_id == lease.launcher_id,
            ExecutionWorker.remote_session_generation == lease.session_generation,
            ExecutionWorker.state.in_(("starting", "ready", "draining")),
        )
        .with_for_update(read=not for_update)
        .cte("locked_remote_owner")
        .prefix_with("MATERIALIZED")
    )
    # Materialization obtains the row lock before the outer clock check.
    # Keep this in one database round trip: every protected SDK mutation uses
    # this fence, including local physical workers controlled through the API.
    remaining = (
        select(func.extract(
            "epoch", locked_owner.c.remote_owner_lease_expires_at - func.clock_timestamp(),
        ).label("seconds"))
        .cte("remote_owner_remaining")
        .prefix_with("MATERIALIZED")
    )
    seconds = await db.scalar(select(remaining.c.seconds).where(remaining.c.seconds > 0))
    return float(seconds) if seconds is not None else None


async def require_remote_owner(db: AsyncSession) -> None:
    """Fence a short mutation before it takes any execution-row locks."""
    if not await fence_remote_owner(db):
        raise RemoteOwnerLost("Remote worker control ownership was lost")


__all__ = [
    "LeaseRef",
    "current_remote_lease_ref",
    "fence_remote_owner",
    "remote_owner_context",
    "require_remote_owner",
    "RemoteOwnerLost",
]
