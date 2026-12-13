"""Admission and committed outcomes for connector-addressed conversation turns."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bifrost.models import (
    AgentAddressedResult,
    ThreadAppendRequest,
    ThreadAppendResponse,
)
from src.models.contracts.agent_runs import (
    AgentRunEnqueueRequest,
    AgentRunEnqueueResponse,
    AgentRunHoldResponse,
    AgentRunStartResponse,
)
from shared.run_lineage import person_lineage, principal_lineage
from shared.scope_resolver import ScopeNotAllowed, UNSET, resolve_effective_scope
from shared.sdk_agent_runs import SdkAgentRunError, resolve_executable_agent
from src.core.principal import UserPrincipal
from src.models.enums import (
    ADDRESSED_CHANNEL,
    ADDRESSED_TRIGGER,
    AgentAccessLevel,
    MessageRole,
)
from src.models.orm import AgentRun, Conversation, Message, User
from src.repositories.workflows import WorkflowRepository
from src.models.orm.agent_intake import (
    AgentConversationAddress,
    AgentIntakeReceipt,
    ThreadMessageReceipt,
)
from src.services.authorization.agent_runtime import (
    AgentRuntimeAuthorizationError,
    authorize_agent_execution,
)
from src.services.authorization.callers import (
    CallerUnavailable,
    load_human_caller,
    refresh_caller,
)
from src.services.authorization.enforce import (
    Caller,
    load_caller,
    require_named_permission,
    user_reach,
)
from src.services.authorization.impersonation import (
    RunAsError,
    acting_target,
    recheck_run_as,
    scheduled_run_as,
)
from src.services.agent_intake_address import _matching_addresses, thread_address
from src.services.conversation_messages import add_conversation_message, thread_history
from src.services.durable_impersonation import DurableImpersonationProvenance
from src.services.events import EventProcessor, QueuedDeliveries
from src.services.events.builtins import _base_body
from src.services.execution.agent_run_service import (
    hand_off_staged_agent_run,
    release_held_agent_run,
    stage_agent_run_request,
)

REPLY_TOPIC = "agents.reply"
INPUT_REQUEST_TOPIC = "agents.input_requested"


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


async def _connector_caller(db: AsyncSession, principal: UserPrincipal) -> Caller:
    try:
        caller = await refresh_caller(db, await load_caller(db, principal))
    except CallerUnavailable as exc:
        raise SdkAgentRunError(403, "Connector authority is unavailable") from exc
    if caller.principal.runtime_authority is not None:
        if caller.principal.runtime_authority.kind != "workflow_execution":
            raise SdkAgentRunError(403, "A workflow or user credential is required")
    return caller


async def _verified_scope_user(
    db: AsyncSession,
    user_id: UUID,
    organization_id: UUID | None,
) -> Caller:
    try:
        user_caller = await load_human_caller(db, user_id)
    except CallerUnavailable as exc:
        raise SdkAgentRunError(
            403, "An active verified platform user is required"
        ) from exc
    user = await db.get_one(User, user_id)
    if not user.is_verified or user.identity_kind is not None:
        raise SdkAgentRunError(403, "An active verified platform user is required")
    if not user_reach(user_caller).covers(organization_id):
        raise SdkAgentRunError(
            403, "The verified user cannot participate in the selected organization"
        )
    return user_caller


async def _verified_author(
    db: AsyncSession,
    caller: Caller,
    author_id: UUID,
    organization_id: UUID | None,
) -> tuple[Caller, dict | None]:
    try:
        acting = await acting_target(db, caller.principal, author_id)
    except RunAsError as exc:
        raise SdkAgentRunError(
            403, "The verified author is unavailable to this connector"
        ) from exc
    author = await _verified_scope_user(db, author_id, organization_id)
    return author, scheduled_run_as(caller.principal, acting) if acting else None


async def _create_address(
    db: AsyncSession,
    *,
    key: str,
    owner_id: UUID,
    organization_id: UUID | None,
    address_data: dict,
) -> AgentConversationAddress:
    conversation = Conversation(
        id=uuid4(), user_id=owner_id, channel=ADDRESSED_CHANNEL, is_active=True
    )
    db.add(conversation)
    await db.flush()
    address = AgentConversationAddress(
        key=key,
        conversation_id=conversation.id,
        address=address_data,
        owner_id=owner_id,
        organization_id=organization_id,
    )
    db.add(address)
    await db.flush()
    return address


async def _authorize_target(
    db: AsyncSession,
    caller: Caller,
    agent_id: UUID | None,
    organization_id: UUID | None,
) -> None:
    if agent_id is None:
        require_named_permission(
            await refresh_caller(db, caller), "ai.execute", organization_id
        )
        return
    try:
        _, agent = await authorize_agent_execution(
            db, caller, agent_id, selected_organization_id=organization_id
        )
    except AgentRuntimeAuthorizationError as exc:
        raise SdkAgentRunError(403, "The selected agent is unavailable") from exc
    if agent.access_level == AgentAccessLevel.PRIVATE:
        raise SdkAgentRunError(403, "A private agent cannot receive external messages")
    if agent.organization_id not in (None, organization_id):
        raise SdkAgentRunError(
            403, "The selected agent is outside the conversation's organization"
        )


async def _lock_address(db: AsyncSession, key: str) -> None:
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


async def append(
    db: AsyncSession, principal: UserPrincipal, request: ThreadAppendRequest
) -> ThreadAppendResponse:
    """Record a provider message once. Display names never establish authority."""
    caller = await _connector_caller(db, principal)
    assert caller.ctx is not None
    if not request.content.strip() or not request.external_message_id.strip():
        raise SdkAgentRunError(422, "A message requires text and an external ID")
    owner_id = caller.ctx.user_id
    try:
        org = resolve_effective_scope(
            caller=caller, requested_scope=request.organization_id or UNSET
        )
    except ScopeNotAllowed as exc:
        raise SdkAgentRunError(403, str(exc)) from exc
    require_named_permission(caller, "ai.execute", org)
    data = request.address.model_dump(mode="json")
    bound = None
    if request.input_request_id:
        pending = await db.get(AgentIntakeReceipt, request.input_request_id)
        if not pending or not pending.question or request.sent:
            raise SdkAgentRunError(404, "Input request not found")
        bound = await db.get_one(AgentConversationAddress, pending.address_key)
        if (
            thread_address(bound.address) != data
            or bound.organization_id != org
            or (
                owner_id != bound.owner_id
                and (
                    caller.principal.runtime_authority
                    or pending.respondent_id != owner_id
                )
            )
        ):
            raise SdkAgentRunError(404, "Input request not found")
        owner_id = bound.owner_id
    key = _digest([str(owner_id), str(org), data])
    await _lock_address(db, key)
    matches = await _matching_addresses(db, owner_id, org, data)
    if not matches:
        matches = [
            await _create_address(
                db, key=key, owner_id=owner_id, organization_id=org, address_data=data
            )
        ]
    address = bound or matches[0]
    keys = [row.key for row in matches]
    fingerprint = _digest(
        {
            "external_message_id": request.external_message_id,
            "content": request.content,
            **({"author": request.author} if request.author else {}),
            **(
                {"answer": str(request.input_request_id)}
                if request.input_request_id
                else {}
            ),
            **({} if request.sent else {"inbound": True}),
        }
    )
    recorded = await db.scalar(
        select(ThreadMessageReceipt).where(
            ThreadMessageReceipt.address_key.in_(keys),
            ThreadMessageReceipt.external_message_id == request.external_message_id,
        )
    )
    if recorded:
        if (
            not recorded.message_id
            or recorded.fingerprint != fingerprint
            or (bound and recorded.address_key != bound.key)
        ):
            raise SdkAgentRunError(409, "External message ID is already in use")
        thread = await db.get_one(AgentConversationAddress, recorded.address_key)
        return ThreadAppendResponse(
            thread_id=str(thread.conversation_id),
            message_id=str(recorded.message_id),
            duplicate=True,
        )
    if request.input_request_id:
        # Enqueue closes the question under this same address lock. Replays
        # above remain valid even after the original answer was accepted.
        question = await db.get(
            AgentIntakeReceipt, request.input_request_id, populate_existing=True
        )
        if not question or question.continuation_id:
            raise SdkAgentRunError(409, "Input request is already closed")
    # Old inbound receipts may outlive their run. Never fabricate a message or
    # re-execute a retained provider action if its original payload is unavailable.
    prior = await db.scalar(
        select(AgentIntakeReceipt).where(
            AgentIntakeReceipt.address_key.in_(keys),
            AgentIntakeReceipt.external_message_id == request.external_message_id,
        )
    )
    if prior:
        raise SdkAgentRunError(409, "External message ID belongs to a pre-cutover turn")
    message = Message(
        id=uuid4(),
        conversation_id=address.conversation_id,
        role=MessageRole.ASSISTANT if request.sent else MessageRole.USER,
        content=request.content,
        thread_input={"author": request.author},
    )
    await add_conversation_message(db, message)
    await db.flush()
    db.add(
        ThreadMessageReceipt(
            id=uuid4(),
            address_key=address.key,
            input_request_id=request.input_request_id,
            message_id=message.id,
            external_message_id=request.external_message_id,
            fingerprint=fingerprint,
        )
    )
    await db.commit()
    return ThreadAppendResponse(
        thread_id=str(address.conversation_id),
        message_id=str(message.id),
        duplicate=False,
    )


async def _check_reply_workflow(db, caller, org, workflow_id):
    workflow = await WorkflowRepository(db, org, caller=caller).get(id=workflow_id)
    if workflow is None or not workflow.is_active or workflow.type != "workflow":
        raise SdkAgentRunError(404, "Reply workflow is unavailable")
    if workflow.organization_id not in (None, org):
        raise SdkAgentRunError(
            403, "Reply workflow is outside the conversation's organization"
        )
    require_named_permission(caller, "workflows.execute", org)


async def _authorize_held_run_release(
    db: AsyncSession,
    caller: Caller,
    run: AgentRun,
    address: AgentConversationAddress,
    *,
    not_found: str,
) -> None:
    """Authorize the exact connector holder and current execution authority."""
    assert caller.ctx is not None
    runtime = caller.principal.runtime_authority
    owns_address = (
        runtime is None
        and run.holding_workflow_id is None
        and address.owner_id == caller.ctx.user_id
        and run.holding_user_id == caller.ctx.user_id
    )
    admitting_workflow = (
        runtime is not None
        and runtime.kind == "workflow_execution"
        and runtime.workflow_id == run.holding_workflow_id
        and caller.ctx.user_id == run.holding_user_id
    )
    if not user_reach(caller).covers(address.organization_id) or not (
        owns_address or admitting_workflow
    ):
        raise SdkAgentRunError(404, not_found)
    if run.status != "held":
        return

    # The admitting connector and the durable execution actor differ for Run
    # As. Each must still be authorized before the dispatch can exist.
    await _authorize_target(db, caller, run.agent_id, run.org_id)
    if run.permission_workflow_id is not None:
        execution_caller = caller
    else:
        if run.acting_user_id is None:
            raise SdkAgentRunError(403, "The original actor is no longer available")
        try:
            execution_caller = await load_human_caller(db, run.acting_user_id)
        except CallerUnavailable as exc:
            raise SdkAgentRunError(
                403, "The original actor is no longer available"
            ) from exc
    await revalidate_addressed_run(db, run, execution_caller)


async def enqueue_message(
    db: AsyncSession,
    principal: UserPrincipal,
    request: AgentRunEnqueueRequest,
    *,
    hold: bool = False,
) -> AgentRunEnqueueResponse | AgentRunHoldResponse:
    """Bind one authorized execution to an immutable incoming message."""
    caller = await _connector_caller(db, principal)
    assert caller.ctx is not None
    uid = caller.ctx.user_id
    result = (
        await db.execute(
            select(Message, ThreadMessageReceipt, AgentConversationAddress)
            .join(ThreadMessageReceipt, ThreadMessageReceipt.message_id == Message.id)
            .join(
                AgentConversationAddress,
                AgentConversationAddress.key == ThreadMessageReceipt.address_key,
            )
            .where(
                Message.id == request.message_id,
                Message.role == MessageRole.USER,
                Message.conversation_id == AgentConversationAddress.conversation_id,
            )
        )
    ).one_or_none()
    if result is None:
        raise SdkAgentRunError(404, "Incoming message not found")
    message, recorded, address = result
    org = address.organization_id
    runtime = caller.principal.runtime_authority
    answer = str(recorded.input_request_id) if recorded.input_request_id else None
    if not user_reach(caller).covers(org):
        raise SdkAgentRunError(404, "Incoming message not found")
    # A read grant must never consume the connector's single run binding.
    # Answers have their own respondent and original-author checks below.
    if address.owner_id != uid and not answer:
        raise SdkAgentRunError(404, "Incoming message not found")
    await _lock_address(
        db, _digest([str(address.owner_id), str(org), thread_address(address.address)])
    )
    # Existing receipts predate ``hold``. Keep their exact normal-enqueue
    # fingerprint so deployment cannot strand retries; held admissions add it
    # deliberately so they cannot take over an already queued message.
    fingerprint_body = request.model_dump(mode="json", exclude={"hold"})
    if hold:
        fingerprint_body["hold"] = True
    fingerprint = _digest([str(uid), fingerprint_body])
    prior = await db.scalar(
        select(AgentIntakeReceipt).where(AgentIntakeReceipt.message_id == message.id)
    )
    if prior:
        if prior.fingerprint != fingerprint or not prior.run_id:
            raise SdkAgentRunError(
                409, "Message already bound to a different or expired run"
            )
        old_run = await db.get_one(AgentRun, prior.run_id)
        if hold:
            await _authorize_held_run_release(
                db, caller, old_run, address, not_found="Incoming message not found"
            )
            return AgentRunHoldResponse(
                run_id=prior.run_id,
                receipt_id=prior.id,
                run_as_user_id=old_run.run_as_user_id,
                status=old_run.status,
            )
        return AgentRunEnqueueResponse(
            run_id=prior.run_id,
            receipt_id=prior.id,
            run_as_user_id=old_run.run_as_user_id,
        )
    author_id = request.run_as
    if author_id is None and not runtime:
        author_id = uid
    author = caller
    grant = None
    if author_id:
        author, grant = await _verified_author(db, caller, author_id, org)
    target_id = None
    respondent = request.respondent_user_id or author_id
    reply_id = request.reply_workflow_id
    pending = None
    origin = None
    if answer:
        pending = await db.get(AgentIntakeReceipt, UUID(answer), populate_existing=True)
        if (
            not pending
            or pending.address_key != address.key
            or not pending.question
            or not author_id
            or pending.respondent_id != author_id
            or pending.continuation_id
            or (address.owner_id != uid and runtime is not None)
        ):
            raise SdkAgentRunError(404, "Input request not found")
        if (
            request.agent_name
            or request.respondent_user_id
            or request.input
            or request.output_schema
            or reply_id not in (None, pending.reply_workflow_id)
        ):
            raise SdkAgentRunError(
                409, "The answer must use the original execution authority"
            )
        origin = await db.get(AgentRun, pending.run_id) if pending.run_id else None
        if not origin or not origin.acting_user_id:
            raise SdkAgentRunError(409, "The input request can no longer be resumed")
        author = await _verified_scope_user(db, origin.acting_user_id, org)
        target_id = origin.agent_id
        if (origin.input or {}).get("agent_id") and target_id is None:
            raise SdkAgentRunError(409, "The original agent is no longer available")
        grant = (
            pending.author_grant
            if pending.message_id
            else (origin.input or {}).get("intake_author_grant")
        )
        if grant and await recheck_run_as(db, grant) is not None:
            raise SdkAgentRunError(403, "The original author grant is no longer valid")
        reply_id = pending.reply_workflow_id
    else:
        if respondent and respondent != author_id:
            await _verified_scope_user(db, respondent, org)
        if request.agent_name:
            agent = await resolve_executable_agent(
                db,
                agent_name=request.agent_name,
                principal=author.principal,
                selected_organization_id=org,
            )
            target_id = agent.id
        if reply_id:
            await _check_reply_workflow(db, caller, org, reply_id)
    await _authorize_target(db, author, target_id, org)
    if hold:
        # Held Run As work has two durable authorities: the connector allowed
        # to release it and the selected employee allowed to execute it.
        await _authorize_target(db, caller, target_id, org)
    automation = not answer and bool(
        request.input or request.output_schema or (runtime and not request.run_as)
    )
    if automation and (
        not target_id
        or request.respondent_user_id
        or (reply_id and request.output_schema)
    ):
        raise SdkAgentRunError(
            422,
            "Structured jobs require a named agent and cannot ask a respondent or deliver schema output",
        )
    if not automation and not author_id:
        raise SdkAgentRunError(422, "A conversational turn requires a verified sender")
    last = await db.scalar(
        select(func.max(AgentIntakeReceipt.sequence)).where(
            AgentIntakeReceipt.address_key == address.key
        )
    )
    receipt = AgentIntakeReceipt(
        id=uuid4(),
        address_key=address.key,
        sequence=(last or 0) + 1,
        message_id=message.id,
        external_message_id=recorded.external_message_id,
        author_id=author_id,
        respondent_id=respondent,
        fingerprint=fingerprint,
        reply_workflow_id=reply_id,
        author_grant=grant,
    )
    execution_uid = origin.acting_user_id if origin else author_id
    run_as = (
        origin.run_as_user_id if origin else author_id if author_id != uid else None
    )
    staged = await stage_agent_run_request(
        db,
        agent_id=str(target_id) if target_id else None,
        trigger_type=ADDRESSED_TRIGGER,
        trigger_source="thread.job" if automation else "thread.chat",
        input_data=request.input
        if automation
        else {
            "conversation_id": str(address.conversation_id),
            "user_message_id": str(message.id),
            "content": message.content,
            "agent_id": str(target_id) if target_id else None,
            "input_request_id": answer,
        },
        output_schema=request.output_schema,
        org_id=str(org) if org else None,
        conversation_id=str(address.conversation_id),
        caller_user_id=origin.caller_user_id if origin else str(uid),
        caller_email=origin.caller_email if origin else principal.email,
        caller_name=origin.caller_name if origin else principal.name,
        lineage=person_lineage(execution_uid)
        if execution_uid
        else await principal_lineage(db, principal),
        run_as_user_id=run_as,
        permission_workflow_id=runtime.workflow_id
        if runtime and not execution_uid
        else None,
        holding_user_id=uid if hold else None,
        holding_workflow_id=runtime.workflow_id if hold and runtime else None,
        impersonation=DurableImpersonationProvenance(
            origin.impersonated_by_user_id, origin.impersonation_session_id
        )
        if origin
        else None,
        hold=hold,
    )
    receipt.run_id = UUID(staged.run_id)
    db.add(receipt)
    await db.flush()
    if pending:
        pending.continuation_id = receipt.id
    await db.commit()
    await hand_off_staged_agent_run(staged)
    response = dict(
        run_id=UUID(staged.run_id), receipt_id=receipt.id, run_as_user_id=run_as
    )
    return AgentRunHoldResponse(status="held", **response) if hold else AgentRunEnqueueResponse(**response)


async def start_held_message_run(
    db: AsyncSession, principal: UserPrincipal, run_id: UUID
) -> AgentRunStartResponse:
    """Release one held message run for its connector owner or admitting workflow.

    The admission record is immutable. Every start rechecks the authenticated
    connector's current authority before materializing the first and only
    dispatch, while the run lock makes concurrent retries idempotent.
    """
    caller = await _connector_caller(db, principal)
    assert caller.ctx is not None
    run = await db.get(AgentRun, run_id, with_for_update={"of": AgentRun})
    if run is None:
        raise SdkAgentRunError(404, "Held agent run not found")
    receipt = await db.scalar(
        select(AgentIntakeReceipt).where(AgentIntakeReceipt.run_id == run.id)
    )
    if receipt is None:
        raise SdkAgentRunError(404, "Held agent run not found")
    address = await db.get(AgentConversationAddress, receipt.address_key)
    if address is None:
        raise SdkAgentRunError(404, "Held agent run not found")

    await _authorize_held_run_release(
        db, caller, run, address, not_found="Held agent run not found"
    )

    staged = None
    if run.status == "held":
        # This is intentionally repeated at release as well as at worker
        # pickup: a grant or target can change while a run is held.
        staged = await release_held_agent_run(db, run)
        await db.commit()
    if staged is not None:
        await hand_off_staged_agent_run(staged)
    return AgentRunStartResponse(run_id=run.id, status=run.status)


async def revalidate_addressed_run(
    db: AsyncSession, run: AgentRun, caller: Caller
) -> None:
    if run.acting_user_id is None:
        raise SdkAgentRunError(403, "The original actor is no longer available")
    receipt = (
        await db.scalars(
            select(AgentIntakeReceipt).where(AgentIntakeReceipt.run_id == run.id)
        )
    ).one()
    address = await db.get_one(AgentConversationAddress, receipt.address_key)
    if (
        address.organization_id != run.org_id
        or address.conversation_id != run.conversation_id
    ):
        raise SdkAgentRunError(403, "Conversation scope changed")
    if run.caller_user_id != str(address.owner_id):
        from src.services.thread_access import require_thread_access

        await require_thread_access(db, caller, address.conversation_id)
    if not receipt.author_id and run.trigger_source != "thread.job":
        raise SdkAgentRunError(403, "The verified sender is no longer available")
    if receipt.author_id:
        await _verified_scope_user(db, run.acting_user_id, run.org_id)
        await _verified_scope_user(db, receipt.author_id, run.org_id)
    grant = (
        receipt.author_grant
        if run.trigger_source
        else (run.input or {}).get("intake_author_grant")
    )
    if grant and await recheck_run_as(db, grant) is not None:
        raise SdkAgentRunError(403, "The original author grant is no longer valid")
    if run.trigger_source and not receipt.message_id:
        raise SdkAgentRunError(409, "The triggering message is unavailable")
    if (
        run.trigger_source == "thread.job" or (run.input or {}).get("agent_id")
    ) and run.agent_id is None:
        raise SdkAgentRunError(403, "The original agent is no longer available")
    await _authorize_target(db, caller, run.agent_id, run.org_id)


async def job_thread_context(
    db: AsyncSession, run: AgentRun, caller: Caller
) -> list[dict]:
    await revalidate_addressed_run(db, run, caller)
    source = (
        await db.scalars(
            select(Message)
            .join(AgentIntakeReceipt, AgentIntakeReceipt.message_id == Message.id)
            .where(
                AgentIntakeReceipt.run_id == run.id,
                Message.conversation_id == run.conversation_id,
            )
        )
    ).one()
    rows = await thread_history(db, source.conversation_id, source.sequence)
    return [
        {
            "role": m.role.value,
            "author": (m.thread_input or {}).get("author"),
            "content": m.content,
        }
        for m in rows
    ]


async def prepare_addressed_turn(
    db: AsyncSession, run: AgentRun, caller: Caller
) -> bool:
    """Revalidate admission and materialize only outstanding legacy messages."""
    await revalidate_addressed_run(db, run, caller)
    receipt = await db.scalar(
        select(AgentIntakeReceipt).where(AgentIntakeReceipt.run_id == run.id)
    )
    if receipt is None or run.conversation_id is None or run.input is None:
        raise ValueError("Addressed run lost its admission")
    if not receipt.message_id:
        # Only pre-cutover admissions still have a deferred message write.
        message_id = UUID(run.input["user_message_id"])
        await add_conversation_message(
            db,
            Message(
                id=message_id,
                conversation_id=run.conversation_id,
                role=MessageRole.USER,
                content=run.input["content"],
                local_id=str(message_id),
                thread_input={"author": None},
            ),
        )
    pending = await db.scalar(
        select(AgentIntakeReceipt.id)
        .where(
            AgentIntakeReceipt.address_key == receipt.address_key,
            AgentIntakeReceipt.question.is_not(None),
            AgentIntakeReceipt.continuation_id.is_(None),
        )
        .limit(1)
    )
    return pending is None


async def finish_thread_job(db: AsyncSession, run: AgentRun) -> QueuedDeliveries:
    """An internal analysis has no publication side effect. Delivery requires opt-in."""
    receipt = (
        await db.scalars(
            select(AgentIntakeReceipt).where(AgentIntakeReceipt.run_id == run.id)
        )
    ).one()
    if receipt.reply_workflow_id is None:
        return QueuedDeliveries()
    text = (run.output or {}).get("text")
    if not isinstance(text, str) or not text.strip():
        raise SdkAgentRunError(409, "Delivery requires a text reply")
    return await stage_addressed_result(db, run, reply=text, question=None)


async def stage_addressed_result(
    db: AsyncSession, run: AgentRun, *, reply: str | None, question: str | None
) -> QueuedDeliveries:
    receipt = await db.scalar(
        select(AgentIntakeReceipt).where(AgentIntakeReceipt.run_id == run.id)
    )
    if receipt is None:
        raise ValueError("Addressed run lost its receipt")
    if question:
        if receipt.respondent_id is None:
            raise SdkAgentRunError(
                403, "The designated respondent is no longer available"
            )
        await _verified_scope_user(db, receipt.respondent_id, run.org_id)
        receipt.question = question
        topic = INPUT_REQUEST_TOPIC
    elif reply:
        receipt.reply = reply
        topic = REPLY_TOPIC
    else:
        return QueuedDeliveries()
    processor = EventProcessor(db)
    event_id, matches = await processor.emit_topic(
        topic=topic,
        data={
            **_base_body(organization_id=run.org_id),
            "event_type": topic,
            "receipt_id": str(receipt.id),
        },
        organization_id=run.org_id,
        target_workflow_id=receipt.reply_workflow_id,
        dispatch_to_subscribers=receipt.reply_workflow_id is not None,
        require_source=True,
    )
    return (
        await processor.queue_event_deliveries(event_id)
        if matches
        else QueuedDeliveries()
    )


async def get_addressed_result(
    db: AsyncSession, principal: UserPrincipal, receipt_id: UUID
) -> AgentAddressedResult:
    caller = await _connector_caller(db, principal)
    assert caller.ctx is not None
    result = (
        await db.execute(
            select(AgentIntakeReceipt, AgentConversationAddress)
            .join(
                AgentConversationAddress,
                AgentConversationAddress.key == AgentIntakeReceipt.address_key,
            )
            .where(AgentIntakeReceipt.id == receipt_id)
        )
    ).one_or_none()
    if result is None:
        raise SdkAgentRunError(404, "Addressed receipt not found")
    receipt, address = result
    runtime = caller.principal.runtime_authority
    owns_address = address.owner_id == caller.ctx.user_id
    configured_reader = (
        runtime is not None
        and receipt.reply_workflow_id is not None
        and runtime.workflow_id == receipt.reply_workflow_id
    )
    if not (owns_address or configured_reader) or not user_reach(caller).covers(
        address.organization_id
    ):
        raise SdkAgentRunError(404, "Addressed receipt not found")
    if receipt.reply is None and receipt.question is None:
        raise SdkAgentRunError(409, "There is no committed reply or question")
    result_address = thread_address(address.address)
    if "connection_id" in address.address:
        await _matching_addresses(
            db, address.owner_id, address.organization_id, result_address
        )
    return AgentAddressedResult.model_validate(
        {
            "address": result_address,
            "external_message_id": receipt.external_message_id,
            "reply": receipt.reply,
            "question": receipt.question,
            "input_request_id": str(receipt.id)
            if receipt.question is not None
            else None,
            "respondent_user_id": str(receipt.respondent_id)
            if receipt.question and receipt.respondent_id
            else None,
        }
    )
