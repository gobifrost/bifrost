"""Current-authority admission for running an Agent.

An Agent is both a resource and an executable capability. Each entry point
validates the current caller and active Agent before spending model credit or
dispatching a native tool. The original user in ``Caller.ctx`` decides reach and
permissions; the principal remains the effect actor.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import Select, and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.orm import load_only, selectinload

from shared.scope_resolver import UNSET, RequestedScope, shared_read_organization
from src.models.orm.agent_runs import AgentRun
from src.models.orm.agents import Agent
from src.services.agent_write_policy import can_read_agent
from src.services.authorization.authz import AuthorityStateMissing, authority_epoch_statement
from src.services.authorization.callers import CallerUnavailable, refresh_caller
from src.services.authorization.enforce import (
    Caller,
    PermissionDenied,
    require_named_permission,
    user_reach,
)
from src.services.authorization.tokens import (
    RuntimeSubject,
    load_runtime_claim_snapshot,
    principal_from_claims,
)


class AgentRuntimeAuthorizationError(CallerUnavailable):
    """The original caller may no longer execute the requested Agent."""


class AgentRunClaimLost(AgentRuntimeAuthorizationError):
    """The claimed run or its running lineage is no longer available."""


def selected_organization(caller: Caller) -> UUID | None:
    """The original execution scope, never the effect actor's home org."""
    if caller.ctx is None:
        raise AgentRuntimeAuthorizationError("Agent caller is unavailable")
    runtime = caller.principal.runtime_authority
    return runtime.organization_id if runtime is not None else caller.ctx.home_organization_id


async def authorize_agent_execution(
    db: AsyncSession,
    caller: Caller,
    agent_id: UUID,
    *,
    selected_organization_id: RequestedScope = UNSET,
    load_catalog: bool = True,
    admitted_caller: AgentCallerSnapshot | None = None,
) -> tuple[Caller, Agent]:
    """Refresh and authorize an active Agent at its actual resource boundary."""
    statement = _active_agent_statement(agent_id).options(
        selectinload(Agent.delegated_agents),
        selectinload(Agent.mcp_connections),
    )
    if load_catalog:
        statement = statement.options(selectinload(Agent.roles), selectinload(Agent.tools))
    snapshot = _matching_agent_snapshot(caller, admitted_caller)
    if snapshot is not None:
        # A check at admission or a worker guard does not cover a later
        # cancellation or grant change.
        live_run = select(AgentRun.status).where(AgentRun.id == snapshot.run_id)
        if admitted_caller is not None:
            live_run = live_run.where(AgentRun.agent_id == agent_id)
        row = (
            await db.execute(statement.add_columns(
                live_run.scalar_subquery(),
                authority_epoch_statement().scalar_subquery(),
            ))
        ).one_or_none()
        if row is None:
            raise AgentRuntimeAuthorizationError("Agent is no longer available")
        agent, status, epoch = row
        if status != "running":
            raise AgentRuntimeAuthorizationError("Agent compute run is no longer running")
        if epoch is None:
            raise AuthorityStateMissing("The global authority epoch row is missing.")
        if epoch == snapshot.epoch:
            return snapshot.caller, await _authorize_current_agent(
                db, snapshot.caller, agent, selected_organization_id=selected_organization_id,
            )

    refreshed = await refresh_caller(db, caller)
    if refreshed.ctx is None:
        raise AgentRuntimeAuthorizationError("Agent caller is unavailable")
    agent = (await db.execute(statement)).scalar_one_or_none()
    return refreshed, await _authorize_current_agent(
        db, refreshed, agent, selected_organization_id=selected_organization_id,
    )


def _active_agent_statement(agent_id: UUID) -> Select[tuple[Agent]]:
    return (
        select(Agent)
        .execution_options(populate_existing=True)
        .where(Agent.id == agent_id, Agent.is_active.is_(True))
    )


async def _authorize_current_agent(
    db: AsyncSession,
    caller: Caller,
    agent: Agent | None,
    *,
    selected_organization_id: RequestedScope = UNSET,
) -> Agent:
    """Apply the same access checks immediately after a fresh authority load."""
    if agent is None:
        raise AgentRuntimeAuthorizationError("Agent is no longer available")

    selected = (
        selected_organization(caller)
        if selected_organization_id is UNSET
        else selected_organization_id
    )
    if not user_reach(caller).covers(agent.organization_id):
        raise AgentRuntimeAuthorizationError("Agent is outside the caller's organization reach")
    if not await can_read_agent(
        db, caller, agent, selected_organization_id=selected
    ):
        raise AgentRuntimeAuthorizationError("Agent is no longer available")
    try:
        require_named_permission(
            caller,
            "agents.execute",
            shared_read_organization(
                caller, agent.organization_id, selected_organization_id=selected
            ),
        )
    except PermissionDenied as exc:
        raise AgentRuntimeAuthorizationError(str(exc)) from exc
    return agent


async def authorize_agentless_ai(
    db: AsyncSession,
    caller: Caller,
) -> Caller:
    """Refresh an agentless chat caller before it can spend AI credit."""
    refreshed = await refresh_caller(db, caller)
    _require_agentless_ai(refreshed)
    return refreshed


def _require_agentless_ai(caller: Caller) -> None:
    if caller.ctx is None:
        raise AgentRuntimeAuthorizationError("Chat caller is unavailable")
    try:
        require_named_permission(caller, "ai.execute", selected_organization(caller))
    except PermissionDenied as exc:
        raise AgentRuntimeAuthorizationError(str(exc)) from exc


async def authorize_chat_execution(db: AsyncSession, caller: Caller) -> Caller:
    """Recheck Chat access when a queued conversation turn starts executing."""
    refreshed = await refresh_caller(db, caller)
    _require_chat(refreshed)
    return refreshed


def _require_chat(caller: Caller) -> None:
    if caller.ctx is None:
        raise AgentRuntimeAuthorizationError("Chat caller is unavailable")
    try:
        require_named_permission(
            caller, "chat.execute", caller.ctx.home_organization_id
        )
    except PermissionDenied as exc:
        raise AgentRuntimeAuthorizationError(str(exc)) from exc


@dataclass(frozen=True)
class AgentCallerSnapshot:
    run_id: UUID
    epoch: int
    caller: Caller


_tool_caller_snapshot: ContextVar[AgentCallerSnapshot | None] = ContextVar(
    "agent_tool_caller_snapshot", default=None,
)


@contextmanager
def agent_tool_caller_snapshot(snapshot: AgentCallerSnapshot | None) -> Iterator[None]:
    """Reuse API-verified caller facts within a single physical tool callback."""
    token = _tool_caller_snapshot.set(snapshot)
    try:
        yield
    finally:
        _tool_caller_snapshot.reset(token)


def _matching_agent_snapshot(
    caller: Caller, admitted_caller: AgentCallerSnapshot | None,
) -> AgentCallerSnapshot | None:
    snapshot = admitted_caller if admitted_caller is not None else _tool_caller_snapshot.get()
    if admitted_caller is not None and admitted_caller.caller is not caller:
        raise AgentRuntimeAuthorizationError("Agent compute caller does not match its admission")
    runtime = caller.principal.runtime_authority
    if (
        snapshot is not None
        and not caller.principal.embed
        and runtime is not None
        and runtime.kind == "agent_run"
        and runtime.credential_id == snapshot.run_id
    ):
        return snapshot
    if admitted_caller is not None:
        raise AgentRuntimeAuthorizationError("Agent compute caller does not match its run")
    return None


class AgentRunCaller:
    """One API-owned run's caller facts, usable only after live epoch validation."""

    def __init__(self, run_id: UUID) -> None:
        self.run_id = run_id
        self._snapshot: AgentCallerSnapshot | None = None
        self._lock = asyncio.Lock()

    async def snapshot(self, stale: AgentCallerSnapshot | None = None) -> AgentCallerSnapshot:
        """Load or refresh outside any worker-owner transaction."""
        async with self._lock:
            if self._snapshot is None or self._snapshot is stale:
                claims, _ = await load_runtime_claim_snapshot(RuntimeSubject("agent_run", self.run_id))
                principal = principal_from_claims(claims)
                assert principal.runtime_authority is not None
                self._snapshot = AgentCallerSnapshot(
                    self.run_id,
                    int(claims.av),
                    Caller(principal, principal.runtime_authority.run_user.ctx),
                )
            return self._snapshot


async def authorize_agent_run_continuation(
    db: AsyncSession, snapshot: AgentCallerSnapshot,
    *, root_claim: ColumnElement[bool] | None = None,
) -> bool:
    """Check fresh run and Agent policy. False means only the epoch changed."""
    statement = (
        select(
            AgentRun.trigger_type,
            AgentRun.agent_id,
            Agent,
            authority_epoch_statement().scalar_subquery().label("epoch"),
        )
        .outerjoin(Agent, and_(Agent.id == AgentRun.agent_id, Agent.is_active.is_(True)))
        .where(AgentRun.id == snapshot.run_id, AgentRun.status == "running")
        .options(load_only(
            Agent.id, Agent.organization_id, Agent.access_level, Agent.owner_user_id,
            raiseload=True,
        ))
        .execution_options(populate_existing=True)
    )
    if root_claim is not None:
        statement = statement.where(root_claim)
    row = (await db.execute(statement)).one_or_none()
    if row is None:
        if root_claim is not None:
            raise AgentRunClaimLost("Agent compute has no running claimed lineage")
        raise AgentRuntimeAuthorizationError("Agent compute run is no longer running")
    trigger, agent_id, agent, epoch = row
    if epoch is None:
        raise AuthorityStateMissing("The global authority epoch row is missing.")
    if epoch != snapshot.epoch:
        return False

    caller = snapshot.caller
    if trigger == "chat":
        _require_chat(caller)
    if agent_id is None:
        _require_agentless_ai(caller)
    else:
        # Agent activity, ownership and access rules are read live with the
        # epoch. They may change without invalidating the caller's claims.
        await _authorize_current_agent(db, caller, agent)
    return True
