"""The authority epoch: reads, run-token validation queries and the fact registry.

One global epoch in ``authz_versions`` changes whenever a committed
transaction changes a fact that an access token carries; Postgres triggers
installed by ``alembic/versions/20261030_authz_versions.py`` write it, so no
application write path does. An access token records the epoch it was minted
under (``av``) and is current only while that value still equals the row.
Values are compared for equality only, never ordered.

**Primary only.** The minter and the validator must read the primary
database. Any future read-replica routing must exclude these queries: a
lagging replica would accept a token its primary already refuses.

``AUTHZ_FACTS`` declares, per table, which events change the epoch and which
columns are read live on every request instead. The completeness tests hold
the minter's reads, this registry and the installed triggers equal; change
them together.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from functools import cache
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import ColumnElement, Select, and_, bindparam, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db_context
from src.models.enums import LIVE_EXECUTION_STATUSES
from src.models.orm.agent_runs import LIVE_AGENT_RUN_STATUSES, AgentRun
from src.models.orm.authz import AuthzVersion
from src.models.orm.federated_credentials import FederatedCredential
from src.models.orm.users import User
from src.models.orm.executions import Execution
from src.models.orm.services import _SERVICE_LIVE_STATES, ServiceAttempt
from src.services.authorization.runtime import RuntimeKind

GLOBAL_SUBJECT_KIND = "global"
GLOBAL_SUBJECT_ID = UUID("00000000-0000-0000-0000-000000000000")

# The credential protocol this API speaks. 1: validates every runtime token
# from the database and redeems run refresh tokens. 2: also mints runtime
# access tokens that carry their authorization facts (``ver: 1``) and
# validates them against the authority epoch.
CREDENTIAL_PROTOCOL = 2

class AuthorityStateMissing(RuntimeError):
    """The global epoch row is missing; never treat that as a default."""


ANY_COLUMN = "*"


@dataclass(frozen=True)
class FactTable:
    """How changes to one table reach the authority epoch.

    ``update`` names the columns whose change bumps (``ANY_COLUMN`` for every
    column). ``live`` names columns read on every request instead, which
    never bump. ``row_filter`` restricts every event to matching rows.
    """

    table: str
    insert: bool
    update: frozenset[str] | Literal["*"]
    delete: bool
    live: frozenset[str] = frozenset()
    row_filter: str | None = None


_DEFAULT_MODE_ROW = (
    "category = 'workflow_permissions' AND key = 'default_mode' AND organization_id IS NULL"
)

AUTHZ_FACTS: tuple[FactTable, ...] = (
    FactTable(
        "users",
        insert=False,
        update=frozenset(
            {"id", "email", "name", "organization_id", "base_role_id", "is_external", "identity_kind", "is_active", "is_system"}
        ),
        delete=True,
    ),
    FactTable("organizations", insert=False, update=frozenset({"id", "is_provider"}), delete=True),
    FactTable("user_roles", insert=True, update=ANY_COLUMN, delete=True),
    FactTable("user_role_boundaries", insert=True, update=ANY_COLUMN, delete=True),
    FactTable("role_permissions", insert=True, update=ANY_COLUMN, delete=True),
    FactTable("role_inclusions", insert=True, update=ANY_COLUMN, delete=True),
    FactTable("roles", insert=False, update=frozenset({"id", "name"}), delete=True),
    FactTable("federated_credentials", insert=True, update=ANY_COLUMN, delete=True),
    FactTable("workflows", insert=False, update=frozenset({"id", "solution_id", "permission_mode", "is_active"}), delete=True),
    FactTable("workflow_permission_grants", insert=True, update=ANY_COLUMN, delete=True),
    FactTable("solution_workflow_permission_requests", insert=True, update=ANY_COLUMN, delete=True),
    FactTable("system_configs", insert=True, update=ANY_COLUMN, delete=True, row_filter=_DEFAULT_MODE_ROW),
    FactTable("solutions", insert=False, update=frozenset({"id", "status"}), delete=True),
    FactTable("agents", insert=False, update=frozenset({"id", "solution_id"}), delete=True),
    # Deleting a definition deletes its attempts; liveness then refuses.
    FactTable(
        "service_definitions", insert=False, update=frozenset({"id", "workflow_id", "organization_id"}), delete=False
    ),
    # Runs: carried columns are fixed at creation; a deleted or ended run
    # fails the liveness read.
    FactTable(
        "executions",
        insert=False,
        update=frozenset(
            {
                "id",
                "run_user_id",
                "executed_by",
                "workflow_id",
                "organization_id",
                "started_by_user_id",
                "root_execution_id",
                "impersonated_by_user_id",
                "impersonation_session_id",
            }
        ),
        delete=False,
        live=frozenset({"status"}),
    ),
    FactTable(
        "agent_runs",
        insert=False,
        update=frozenset(
            {"id", "run_user_id", "acting_user_id", "org_id", "agent_id", "permission_workflow_id", "impersonated_by_user_id", "impersonation_session_id"}
        ),
        delete=False,
        live=frozenset({"status"}),
    ),
    FactTable(
        "service_attempts",
        insert=False,
        update=frozenset({"id", "run_user_id", "service_id"}),
        delete=False,
        live=frozenset({"state", "lease_expires_at"}),
    ),
)


def _global_epoch_row() -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    return (
        AuthzVersion.subject_kind == GLOBAL_SUBJECT_KIND,
        AuthzVersion.subject_id == GLOBAL_SUBJECT_ID,
    )


@cache
def _epoch_statement() -> Select[Any]:
    epoch = AuthzVersion.__table__.c
    return select(epoch.version).where(
        epoch.subject_kind == GLOBAL_SUBJECT_KIND, epoch.subject_id == GLOBAL_SUBJECT_ID
    )


async def read_epoch(db: AsyncSession) -> int:
    """The current global epoch, read in the caller's transaction."""
    epoch = (await db.execute(_epoch_statement())).scalar_one_or_none()
    if epoch is None:
        raise AuthorityStateMissing("The global authority epoch row is missing.")
    return epoch


@dataclass(frozen=True)
class AuthorityState:
    """One request's view of the epoch and its run. ``epoch`` is None when
    the epoch row is missing."""

    epoch: int | None
    live: bool


@cache
def _authority_statement(kind: RuntimeKind) -> Select[Any]:
    """The epoch and whether run ``:credential_id`` of this kind is live.

    Only the statement is kept; every request executes it. It runs on each
    request a workflow makes, and building it costs more than running it. It
    selects from the tables, not the ORM entities, and compares each live
    status separately, because an ORM select and an ``IN`` list are expanded
    again on every execution.
    """
    if kind == "workflow_execution":
        run = Execution.__table__
        live = or_(*(run.c.status == status for status in LIVE_EXECUTION_STATUSES))
    elif kind == "agent_run":
        run = AgentRun.__table__
        live = or_(*(run.c.status == status for status in LIVE_AGENT_RUN_STATUSES))
    elif kind == "service_attempt":
        run = ServiceAttempt.__table__
        live = and_(
            or_(*(run.c.state == state for state in _SERVICE_LIVE_STATES)),
            run.c.lease_expires_at > bindparam("now"),
            run.c.service_id == bindparam("service_id"),
        )
    else:
        raise ValueError(f"Unknown runtime kind: {kind!r}")
    return (
        _epoch_statement()
        .add_columns(live.label("live"))
        .select_from(AuthzVersion.__table__.outerjoin(run, run.c.id == bindparam("credential_id")))
    )


async def read_authority_state(
    db: AsyncSession,
    kind: RuntimeKind,
    credential_id: UUID,
    *,
    service_id: UUID | None,
    now: datetime,
) -> AuthorityState:
    """The epoch and the run's liveness in one statement.

    ``now`` is the validating host's clock, which the service lease is
    compared against, as the database-backed path does today. A service
    attempt read without its ``service_id`` is not live.
    """
    parameters: dict[str, Any] = {"credential_id": credential_id}
    if kind == "service_attempt":
        parameters |= {"service_id": service_id, "now": now}
    row = (await db.execute(_authority_statement(kind), parameters)).one_or_none()
    if row is None:
        return AuthorityState(epoch=None, live=False)
    return AuthorityState(epoch=row.version, live=row.live is True)


async def read_workload_authority_state(
    db: AsyncSession, credential_id: UUID, identity_id: UUID, revision: int
) -> AuthorityState:
    """Read the global epoch and live federated mapping in one statement."""
    live = and_(
        FederatedCredential.id == credential_id,
        FederatedCredential.identity_id == identity_id,
        FederatedCredential.revision == revision,
        FederatedCredential.enabled.is_(True),
        User.id == identity_id,
        User.is_active.is_(True),
        User.is_system.is_(False),
        User.identity_kind.is_not(None),
    )
    row = (
        await db.execute(
            select(AuthzVersion.version, live.label("live"))
            .select_from(AuthzVersion)
            .outerjoin(FederatedCredential, FederatedCredential.id == credential_id)
            .outerjoin(User, User.id == FederatedCredential.identity_id)
            .where(*_global_epoch_row())
        )
    ).one_or_none()
    if row is None:
        return AuthorityState(epoch=None, live=False)
    return AuthorityState(epoch=row.version, live=row.live is True)


async def record_protocol_start() -> None:
    """Durably record that an API speaking this credential protocol started.

    Runs at API startup. Later migrations require this evidence before
    switching token formats; the first start's time is kept.
    """
    async with get_db_context() as db:
        await db.execute(
            text(
                "INSERT INTO authz_protocol_state (protocol, first_started_at) "
                "VALUES (:protocol, now()) ON CONFLICT (protocol) DO NOTHING"
            ),
            {"protocol": CREDENTIAL_PROTOCOL},
        )
