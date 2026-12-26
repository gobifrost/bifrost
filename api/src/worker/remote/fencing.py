"""Transaction-scoped fencing for a remote launcher's API control owner."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Iterator

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.orm.execution_workers import ExecutionWorker
from src.worker.remote.ownership import CURRENT_OWNER, RemoteOwnerLease, lease_params

_workers = ExecutionWorker.__table__.c
_OWNER = select(_workers.id).where(*CURRENT_OWNER)
# By (for_update, claiming). Built once: see ``ownership.CURRENT_OWNER``.
_FENCES = {
    (for_update, claiming): (
        _OWNER.where(_workers.state == "ready") if claiming else _OWNER
    ).with_for_update(read=not for_update)
    for for_update in (False, True)
    for claiming in (False, True)
}
# The fence and the lease time it leaves, in one read of the locked row.
_LEASE_SECONDS = (
    select(func.extract("epoch", _workers.remote_owner_lease_expires_at - func.clock_timestamp()))
    .where(*CURRENT_OWNER)
    .with_for_update(read=True)
)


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


async def fence_remote_owner(
    db: AsyncSession, *, for_update: bool = False, claiming: bool = False
) -> bool:
    """Lock and validate the current remote API owner for this transaction.

    Ordinary API, scheduler, and launcher-child callers have no context and
    remain valid. A remote API-owner task must hold a shared lock on its
    still-current worker row until the caller commits its mutation. Owner
    replacement updates that row under PostgreSQL's exclusive row lock, so it
    serializes with the protected write instead of racing a prior ``EXISTS``
    check. Callers that will update the worker row itself request ``FOR
    UPDATE``; otherwise an owner heartbeat could deadlock by trying to
    upgrade its own shared lock. New claims also require the incarnation
    to be ready, even if a reconnecting owner has yet to observe its drain.
    """

    ref = current_remote_lease_ref()
    if ref is None:
        return True
    fence = _FENCES[for_update, claiming]
    return await db.scalar(fence, lease_params(ref.lease)) is not None


async def fence_owner_lease(db: AsyncSession, lease: RemoteOwnerLease) -> float | None:
    """Take ``fence_remote_owner``'s shared lock for ``lease``; return the
    seconds it has left by the database clock, or None if it is not current.

    A read that waited for the row lock can report the time left when the wait
    began, so callers subtract everything since before the call.
    """

    seconds = await db.scalar(_LEASE_SECONDS, lease_params(lease))
    return None if seconds is None else float(seconds)


__all__ = [
    "LeaseRef",
    "current_remote_lease_ref",
    "fence_owner_lease",
    "fence_remote_owner",
    "remote_owner_context",
]
