"""Resolve the caller, selected organization and audience before accessing memory."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.scope_resolver import ScopeNotAllowed, resolve_effective_scope
from shared.system_account_guard import is_system_account
from src.core.principal import UserPrincipal
from src.models.orm import AgentRun, Conversation
from src.services.authorization.enforce import Caller

MEMORY_READ = "memory.read"
MEMORY_WRITE = "memory.readwrite"
PRIVATE_CHAT_MEMORY = "owner_only_memory"


class MemoryAccessDenied(ValueError):
    """The credential, audience or selected organization cannot use memory."""


def is_direct_memory_user(principal: UserPrincipal) -> bool:
    return not (
        principal.embed
        or principal.runtime_authority is not None
        or principal.workload_credential_id is not None
        or principal.impersonated_by_user_id is not None
        or principal.impersonation_session_id is not None
        or principal.engine_execution_id is not None
        or principal.service_id is not None
        or is_system_account(principal.user_id)
    )


async def private_chat_memory_run(db: AsyncSession, caller: Caller) -> AgentRun | None:
    """Only a direct owner's web turn has an attested private audience."""
    principal = caller.principal
    runtime = principal.runtime_authority
    if (
        caller.ctx is None
        or runtime is None
        or runtime.kind != "agent_run"
        or runtime.impersonated_by_user_id is not None
        or runtime.run_user.identity_kind is not None
        or caller.ctx.user_id != runtime.acting_user_id
    ):
        return None
    owner_id = caller.ctx.user_id
    return await db.scalar(
        select(AgentRun)
        .join(Conversation, Conversation.id == AgentRun.conversation_id)
        .where(
            AgentRun.id == runtime.credential_id,
            AgentRun.trigger_type == "chat",
            AgentRun.status == "running",
            AgentRun.run_user_id == owner_id,
            AgentRun.acting_user_id == owner_id,
            AgentRun.caller_user_id == str(owner_id),
            AgentRun.run_as_user_id.is_(None),
            AgentRun.parent_run_id.is_(None),
            AgentRun.permission_workflow_id.is_(None),
            AgentRun.input.contains({PRIVATE_CHAT_MEMORY: True}).is_(True),
            Conversation.user_id == owner_id,
            Conversation.channel == "chat",
            Conversation.is_active.is_(True),
        )
    )


def require_memory_organization(
    caller: Caller, organization_id: UUID, *, run: AgentRun | None
) -> None:
    if run is not None and organization_id != run.org_id:
        raise MemoryAccessDenied("Select the active organization to use shared memory")
    try:
        resolve_effective_scope(caller=caller, requested_scope=organization_id)
    except ScopeNotAllowed as exc:
        raise MemoryAccessDenied(str(exc)) from exc
