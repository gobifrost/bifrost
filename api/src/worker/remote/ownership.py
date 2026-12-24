"""Database-clock fencing for a remote launcher's API control owner."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import bindparam, func, or_, select, text, update

from src.core.database import get_liveness_db_context
from src.models.orm.execution_workers import ExecutionWorker
from src.models.orm.package_changes import PackageChange


DEFAULT_OWNER_LEASE_SECONDS = 20


@dataclass(frozen=True)
class RemoteOwnerLease:
    worker_id: UUID
    owner_id: UUID
    launcher_id: UUID
    session_generation: int
    # The runtime credential protocol the launcher reported for this
    # session, persisted with the generation (1: legacy tokens only).
    credential_protocol: int = 1


# Every run passes these fences several times, and building a statement costs
# the API more CPU than running it. So they are built once, from Core columns,
# and take the lease as parameters (``lease_params``).
_workers = ExecutionWorker.__table__.c
CURRENT_OWNER = (
    _workers.id == bindparam("lease_worker", type_=_workers.id.type),
    _workers.remote_owner_id == bindparam("lease_owner", type_=_workers.remote_owner_id.type),
    _workers.remote_launcher_id == bindparam("lease_launcher", type_=_workers.remote_launcher_id.type),
    _workers.remote_session_generation
    == bindparam("lease_generation", type_=_workers.remote_session_generation.type),
    _workers.remote_owner_lease_expires_at > func.now(),
)
_OWNS_SESSION = select(_workers.id).where(*CURRENT_OWNER)


def lease_params(lease: RemoteOwnerLease) -> dict[str, Any]:
    """The parameters ``CURRENT_OWNER`` compares the worker row with."""
    return {
        "lease_worker": lease.worker_id,
        "lease_owner": lease.owner_id,
        "lease_launcher": lease.launcher_id,
        "lease_generation": lease.session_generation,
    }


async def acquire_remote_owner(
    *,
    worker_id: UUID,
    owner_id: UUID,
    launcher_id: UUID,
    nonce_digest: str,
    hello_sequence: int,
    credential_protocol: int = 1,
    lease_seconds: int = DEFAULT_OWNER_LEASE_SECONDS,
    before_package_setup: bool = False,
) -> RemoteOwnerLease | None:
    """Acquire one fenced API owner session for an admitted launcher.

    PostgreSQL decides expiry.  A new API owner may only replace an expired
    one; the current owner may rotate its own session on reconnect.  Every
    accepted hello consumes its nonce, preventing a captured hello from being
    replayed after a replica restart.

    The launcher's credential protocol is written in the same statement that
    advances the session generation, so a generation always names the
    protocol its launcher reported.
    """
    if lease_seconds <= 0:
        raise ValueError("remote owner lease must be positive")
    if hello_sequence < 1:
        raise ValueError("remote hello sequence must be positive")
    interval = f"{lease_seconds} seconds"
    checkpoint = {}
    if before_package_setup:
        # The launcher starts its requirements helper after this transaction
        # commits and the owner sends welcome. A reconnect keeps its progress.
        current_generation = select(func.coalesce(func.max(PackageChange.id), 0)).scalar_subquery()
        checkpoint["package_generation"] = func.coalesce(
            ExecutionWorker.package_generation, current_generation,
        )
    async with get_liveness_db_context() as db:
        row = await db.execute(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == worker_id,
                # Static launchers register a fresh canonical row before the
                # API-side executor has measured its admission budget. Jobs
                # are already ready after admit_worker; allowing ``starting``
                # here is therefore limited to the authenticated static path.
                ExecutionWorker.state.in_(("starting", "ready", "draining")),
                or_(
                    ExecutionWorker.remote_launcher_id.is_(None),
                    ExecutionWorker.remote_launcher_id == launcher_id,
                ),
                ExecutionWorker.remote_hello_sequence < hello_sequence,
                or_(
                    ExecutionWorker.remote_owner_id.is_(None),
                    ExecutionWorker.remote_owner_id == owner_id,
                    ExecutionWorker.remote_owner_lease_expires_at <= func.now(),
                ),
            )
            .values(
                remote_launcher_id=launcher_id,
                remote_owner_id=owner_id,
                remote_session_generation=ExecutionWorker.remote_session_generation + 1,
                remote_owner_lease_expires_at=func.now() + text(f"INTERVAL '{interval}'"),
                remote_auth_nonce_digest=nonce_digest,
                remote_hello_sequence=hello_sequence,
                remote_credential_protocol=credential_protocol,
                **checkpoint,
            )
            .returning(ExecutionWorker.remote_session_generation, ExecutionWorker.remote_credential_protocol)
        )
        acquired = row.one_or_none()
    if acquired is None:
        return None
    generation, protocol = acquired
    return RemoteOwnerLease(worker_id, owner_id, launcher_id, generation, protocol)


async def renew_remote_owner(
    lease: RemoteOwnerLease, *, lease_seconds: int = DEFAULT_OWNER_LEASE_SECONDS
) -> bool:
    """Renew only the still-current owner generation using the DB clock."""
    if lease_seconds <= 0:
        raise ValueError("remote owner lease must be positive")
    interval = f"{lease_seconds} seconds"
    async with get_liveness_db_context() as db:
        renewed = await db.scalar(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == lease.worker_id,
                ExecutionWorker.remote_owner_id == lease.owner_id,
                ExecutionWorker.remote_launcher_id == lease.launcher_id,
                ExecutionWorker.remote_session_generation == lease.session_generation,
                ExecutionWorker.remote_owner_lease_expires_at > func.now(),
            )
            .values(remote_owner_lease_expires_at=func.now() + text(f"INTERVAL '{interval}'"))
            .returning(ExecutionWorker.id)
        )
    return renewed is not None


async def owns_remote_session(lease: RemoteOwnerLease) -> bool:
    """Fence commands and result commits before they reach canonical consumers."""
    async with get_liveness_db_context() as db:
        worker_id = await db.scalar(_OWNS_SESSION, lease_params(lease))
    return worker_id is not None


async def release_remote_owner(lease: RemoteOwnerLease) -> bool:
    """Best-effort graceful release; stale owners cannot clear a newer fence."""
    async with get_liveness_db_context() as db:
        released = await db.scalar(
            update(ExecutionWorker)
            .where(
                ExecutionWorker.id == lease.worker_id,
                ExecutionWorker.remote_owner_id == lease.owner_id,
                ExecutionWorker.remote_session_generation == lease.session_generation,
            )
            .values(remote_owner_lease_expires_at=func.now())
            .returning(ExecutionWorker.id)
        )
    return released is not None
