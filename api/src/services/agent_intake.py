"""Admission and committed outcomes for connector-addressed conversation turns."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bifrost.models import (
    AgentAddressedResult,
    AgentReceiveReceipt,
    AgentReceiveRequest,
    AgentRecordSentRequest,
    AgentSentReceipt,
)
from shared.run_lineage import person_lineage
from shared.scope_resolver import ScopeNotAllowed, UNSET, resolve_effective_scope
from shared.sdk_agent_runs import SdkAgentRunError, resolve_executable_agent
from src.core.principal import UserPrincipal
from src.models.enums import ADDRESSED_CHANNEL, ADDRESSED_TRIGGER, AgentAccessLevel, MessageRole
from src.models.orm import AgentRun, Conversation, Message, User
from src.repositories.workflows import WorkflowRepository
from src.models.orm.agent_intake import (
    AgentConversationAddress,
    AgentIntakeReceipt,
    AgentSentReceipt as AgentSentReceiptORM,
)
from src.services.authorization.agent_runtime import (
    AgentRuntimeAuthorizationError,
    authorize_agent_execution,
)
from src.services.authorization.callers import CallerUnavailable, load_human_caller, refresh_caller
from src.services.authorization.enforce import Caller, load_caller, require_named_permission, user_reach
from src.services.authorization.impersonation import (
    RunAsError,
    acting_target,
    recheck_run_as,
    scheduled_run_as,
)
from src.services.agent_intake_address import _matching_addresses, thread_address
from src.services.conversation_messages import add_conversation_message
from src.services.durable_impersonation import DurableImpersonationProvenance
from src.services.events import EventProcessor, QueuedDeliveries
from src.services.events.builtins import _base_body
from src.services.execution.agent_run_service import hand_off_staged_agent_run, stage_agent_run_request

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
    db: AsyncSession, user_id: UUID, organization_id: UUID | None,
) -> Caller:
    try:
        user_caller = await load_human_caller(db, user_id)
    except CallerUnavailable as exc:
        raise SdkAgentRunError(403, "An active verified platform user is required") from exc
    user = await db.get_one(User, user_id)
    if not user.is_verified or user.identity_kind is not None:
        raise SdkAgentRunError(403, "An active verified platform user is required")
    if not user_reach(user_caller).covers(organization_id):
        raise SdkAgentRunError(403, "The verified user cannot participate in the selected organization")
    return user_caller


async def _verified_author(
    db: AsyncSession, caller: Caller, author_id: UUID, organization_id: UUID | None,
) -> tuple[Caller, dict | None]:
    try:
        acting = await acting_target(db, caller.principal, author_id)
    except RunAsError as exc:
        raise SdkAgentRunError(403, "The verified author is unavailable to this connector") from exc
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
        key=key, conversation_id=conversation.id, address=address_data,
        owner_id=owner_id, organization_id=organization_id,
    )
    db.add(address)
    await db.flush()
    return address


async def _authorize_target(
    db: AsyncSession, caller: Caller, agent_id: UUID | None, organization_id: UUID | None
) -> None:
    if agent_id is None:
        require_named_permission(await refresh_caller(db, caller), "ai.execute", organization_id)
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
        raise SdkAgentRunError(403, "The selected agent is outside the conversation's organization")


def _public_receipt(
    address: AgentConversationAddress, receipt: AgentIntakeReceipt, *, duplicate: bool
) -> AgentReceiveReceipt:
    return AgentReceiveReceipt(
        receipt_id=str(receipt.id),
        conversation_id=str(address.conversation_id),
        run_id=str(receipt.run_id) if receipt.run_id is not None else None,
        duplicate=duplicate,
    )


def _public_sent_receipt(
    address: AgentConversationAddress, receipt: AgentSentReceiptORM, *, duplicate: bool
) -> AgentSentReceipt:
    return AgentSentReceipt(
        receipt_id=str(receipt.id),
        conversation_id=str(address.conversation_id),
        duplicate=duplicate,
    )


async def receive(
    db: AsyncSession, principal: UserPrincipal, request: AgentReceiveRequest
) -> AgentReceiveReceipt:
    caller = await _connector_caller(db, principal)
    assert caller.ctx is not None
    if not request.content.strip():
        raise SdkAgentRunError(422, "A message requires text")
    owner_id = caller.ctx.user_id
    runtime = caller.principal.runtime_authority
    try:
        organization_id = resolve_effective_scope(
            caller=caller, requested_scope=request.organization_id or UNSET,
        )
    except ScopeNotAllowed as exc:
        raise SdkAgentRunError(403, str(exc)) from exc
    author_caller, author_grant = await _verified_author(db, caller, request.author_user_id, organization_id)
    author_id = request.author_user_id
    execution_user_id = author_id
    address_data = request.address.model_dump(mode="json")
    canonical_key = _digest([str(owner_id), str(organization_id), address_data])
    key = canonical_key
    payload = request.model_dump(mode="json")
    # Existing receipts predate start_run. Ordinary retries must still match them.
    if request.start_run:
        payload.pop("start_run")
    fingerprint = _digest(payload)
    if request.input_request_id is not None:
        question = await db.get(AgentIntakeReceipt, request.input_request_id)
        if question is None or question.respondent_id != author_id:
            raise SdkAgentRunError(404, "Input request not found")
        bound = await db.get_one(AgentConversationAddress, question.address_key)
        self_answer = runtime is None and owner_id == author_id
        same_connector = bound.owner_id == owner_id
        if (
            thread_address(bound.address) != address_data or bound.organization_id != organization_id
            or not (same_connector or self_answer)
        ):
            raise SdkAgentRunError(404, "Input request not found")
        canonical_key = _digest([str(bound.owner_id), str(organization_id), address_data])
        key = bound.key

    # Serialize address creation and admission. Workers claim the committed
    # sequence in order, including turns accepted while another turn is running.
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(canonical_key, 0))))
    if request.input_request_id is not None:
        if "connection_id" in bound.address:
            await _matching_addresses(db, bound.owner_id, organization_id, address_data)
        matches = [bound]
    else:
        matches = await _matching_addresses(db, owner_id, organization_id, address_data)
    if matches:
        address = matches[0]
    else:
        address = await _create_address(
            db, key=key, owner_id=owner_id, organization_id=organization_id,
            address_data=address_data,
        )
        matches.append(address)
    key = address.key

    target_id: UUID | None = None
    reply_workflow_id = request.reply_workflow_id
    respondent_id = request.respondent_user_id or author_id
    origin = None
    pending = None
    if request.input_request_id is None:
        if respondent_id != author_id:
            await _verified_scope_user(db, respondent_id, organization_id)
        if request.agent_name is not None:
            agent = await resolve_executable_agent(
                db, agent_name=request.agent_name, principal=author_caller.principal,
                selected_organization_id=organization_id,
            )
            target_id = agent.id
        await _authorize_target(db, author_caller, target_id, organization_id)
        if reply_workflow_id is not None:
            workflow = await WorkflowRepository(db, organization_id, caller=caller).get(id=reply_workflow_id)
            if workflow is None or not workflow.is_active or workflow.type != "workflow":
                raise SdkAgentRunError(404, "Reply workflow is unavailable")
            if workflow.organization_id not in (None, organization_id):
                raise SdkAgentRunError(403, "Reply workflow is outside the conversation's organization")
            require_named_permission(caller, "workflows.execute", organization_id)

    receipts = await db.scalars(
        select(AgentIntakeReceipt).where(
            AgentIntakeReceipt.address_key.in_([match.key for match in matches]),
            AgentIntakeReceipt.external_message_id == request.external_message_id,
        )
    )
    prior = {receipt.address_key: receipt for receipt in receipts}
    for match in matches:
        duplicate = prior.get(match.key)
        if duplicate is None:
            continue
        historical_fingerprint = _digest({**payload, "address": match.address})
        if duplicate.fingerprint in (fingerprint, historical_fingerprint):
            return _public_receipt(match, duplicate, duplicate=True)
    if prior:
        raise SdkAgentRunError(409, "External message ID is already in use")
    sent = await db.scalar(
        select(AgentSentReceiptORM.id).where(
            AgentSentReceiptORM.address_key.in_([match.key for match in matches]),
            AgentSentReceiptORM.external_message_id == request.external_message_id,
        )
    )
    if sent is not None:
        raise SdkAgentRunError(409, "External message ID is already in use by an outbound message")

    if request.input_request_id is not None:
        pending = await db.get(AgentIntakeReceipt, request.input_request_id, populate_existing=True)
        if pending is None or pending.question is None or pending.continuation_id is not None:
            raise SdkAgentRunError(404, "Input request not found")
        origin = await db.get(AgentRun, pending.run_id) if pending.run_id else None
        if origin is None:
            raise SdkAgentRunError(409, "The input request can no longer be resumed")
        if (
            request.agent_name is not None
            or request.respondent_user_id is not None
            or reply_workflow_id not in (None, pending.reply_workflow_id)
        ):
            raise SdkAgentRunError(409, "The answer must use the original execution authority")
        reply_workflow_id = pending.reply_workflow_id
        if origin.acting_user_id is None:
            raise SdkAgentRunError(409, "The original author is no longer available")
        execution_user_id = origin.acting_user_id
        target_id = origin.agent_id
        origin_input = origin.input or {}
        author_grant = origin_input.get("intake_author_grant")
        if origin_input.get("agent_id") is not None and target_id is None:
            raise SdkAgentRunError(409, "The original agent is no longer available")
        if author_grant and await recheck_run_as(db, author_grant) is not None:
            raise SdkAgentRunError(403, "The original author grant is no longer valid")

    last_sequence = await db.scalar(
        select(func.max(AgentIntakeReceipt.sequence)).where(AgentIntakeReceipt.address_key == key)
    )
    receipt = AgentIntakeReceipt(
        id=uuid4(), address_key=key, sequence=(last_sequence or 0) + 1,
        external_message_id=request.external_message_id,
        author_id=author_id, respondent_id=respondent_id, fingerprint=fingerprint,
        reply_workflow_id=reply_workflow_id,
    )
    if not request.start_run:
        require_named_permission(caller, "ai.execute", organization_id)
        # Worker turns append their input at pickup. Never jump ahead of one.
        busy = await db.scalar(
            select(AgentIntakeReceipt.id)
            .join(AgentRun, AgentRun.id == AgentIntakeReceipt.run_id)
            .where(
                AgentIntakeReceipt.address_key == key,
                AgentRun.status.in_(("queued", "running", "cancelling")),
            ).limit(1)
        )
        if busy is not None:
            raise SdkAgentRunError(409, "An earlier turn is still running. Retry after it settles.")
        receipt.respondent_id = None
        db.add(receipt)
        await _append_inbound(db, receipt, address.conversation_id, uuid4(), request.content, None)
        await db.commit()
        return _public_receipt(address, receipt, duplicate=False)

    staged = await stage_agent_run_request(
        db,
        agent_id=str(target_id) if target_id else None,
        trigger_type=ADDRESSED_TRIGGER,
        input_data={
            "conversation_id": str(address.conversation_id),
            "user_message_id": str(uuid4()),
            "content": request.content,
            "agent_id": str(target_id) if target_id else None,
            "intake_author_grant": author_grant,
            "input_request_id": str(pending.id) if pending is not None else None,
        },
        org_id=str(organization_id) if organization_id else None,
        caller_user_id=origin.caller_user_id if origin else str(owner_id),
        caller_email=origin.caller_email if origin else caller.principal.email,
        caller_name=origin.caller_name if origin else caller.principal.name,
        conversation_id=str(address.conversation_id),
        lineage=person_lineage(execution_user_id),
        run_as_user_id=origin.run_as_user_id if origin else author_id if author_id != owner_id else None,
        impersonation=DurableImpersonationProvenance(
            origin.impersonated_by_user_id, origin.impersonation_session_id,
        ) if origin else None,
    )
    receipt.run_id = UUID(staged.run_id)
    db.add(receipt)
    await db.flush()
    if pending is not None:
        pending.continuation_id = receipt.id
    await db.commit()
    await hand_off_staged_agent_run(staged)
    return _public_receipt(address, receipt, duplicate=False)


async def record_sent(
    db: AsyncSession, principal: UserPrincipal, request: AgentRecordSentRequest
) -> AgentSentReceipt:
    """Persist one provider-acknowledged outbound message without triggering a run."""
    caller = await _connector_caller(db, principal)
    assert caller.ctx is not None
    if not request.content.strip():
        raise SdkAgentRunError(422, "A message requires text")
    owner_id = caller.ctx.user_id
    try:
        organization_id = resolve_effective_scope(
            caller=caller, requested_scope=request.organization_id or UNSET,
        )
    except ScopeNotAllowed as exc:
        raise SdkAgentRunError(403, str(exc)) from exc
    require_named_permission(await refresh_caller(db, caller), "ai.execute", organization_id)

    address_data = request.address.model_dump(mode="json")
    canonical_key = _digest([str(owner_id), str(organization_id), address_data])
    fingerprint = _digest({
        "external_message_id": request.external_message_id,
        "content": request.content,
    })

    # This shares the admission lock with inbound turns, so an address has one
    # serialized receipt history even when the provider retries a send while
    # another connector invocation is accepting an inbound message.
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(canonical_key, 0))))
    matches = await _matching_addresses(db, owner_id, organization_id, address_data)
    if matches:
        address = matches[0]
    else:
        address = await _create_address(
            db, key=canonical_key, owner_id=owner_id, organization_id=organization_id,
            address_data=address_data,
        )
        matches.append(address)

    receipts = await db.scalars(
        select(AgentSentReceiptORM).where(
            AgentSentReceiptORM.address_key.in_([match.key for match in matches]),
            AgentSentReceiptORM.external_message_id == request.external_message_id,
        )
    )
    prior = {receipt.address_key: receipt for receipt in receipts}
    for match in matches:
        duplicate = prior.get(match.key)
        if duplicate is not None and duplicate.fingerprint == fingerprint:
            return _public_sent_receipt(match, duplicate, duplicate=True)
    if prior:
        raise SdkAgentRunError(409, "External message ID is already in use")
    inbound = await db.scalar(
        select(AgentIntakeReceipt.id).where(
            AgentIntakeReceipt.address_key.in_([match.key for match in matches]),
            AgentIntakeReceipt.external_message_id == request.external_message_id,
        )
    )
    if inbound is not None:
        raise SdkAgentRunError(409, "External message ID is already in use by an inbound message")

    message = Message(
        id=uuid4(),
        conversation_id=address.conversation_id,
        role=MessageRole.ASSISTANT,
        content=request.content,
    )
    await add_conversation_message(db, message)
    await db.flush()
    receipt = AgentSentReceiptORM(
        id=uuid4(),
        address_key=address.key,
        external_message_id=request.external_message_id,
        fingerprint=fingerprint,
        message_id=message.id,
    )
    db.add(receipt)
    await db.commit()
    return _public_sent_receipt(address, receipt, duplicate=False)


async def revalidate_addressed_run(db: AsyncSession, run: AgentRun, caller: Caller) -> None:
    if run.acting_user_id is None:
        raise SdkAgentRunError(403, "The original actor is no longer available")
    await _verified_scope_user(db, run.acting_user_id, run.org_id)
    author_grant = (run.input or {}).get("intake_author_grant")
    if author_grant and await recheck_run_as(db, author_grant) is not None:
        raise SdkAgentRunError(403, "The original author grant is no longer valid")
    if (run.input or {}).get("agent_id") and run.agent_id is None:
        raise SdkAgentRunError(403, "The original agent is no longer available")
    await _authorize_target(db, caller, run.agent_id, run.org_id)


async def _append_inbound(
    db: AsyncSession, receipt: AgentIntakeReceipt, conversation_id: UUID,
    message_id: UUID, content: str, input_request_id: str | None,
) -> None:
    await add_conversation_message(
        db, Message(
            id=message_id, conversation_id=conversation_id, role=MessageRole.USER,
            content=content, local_id=str(message_id),
            thread_input={
                "author_user_id": str(receipt.author_id),
                "input_request_id": input_request_id,
            },
        ),
    )


async def prepare_addressed_turn(db: AsyncSession, run: AgentRun, caller: Caller) -> bool:
    """Append the admitted message only once the Worker takes its turn."""
    await revalidate_addressed_run(db, run, caller)
    receipt = await db.scalar(select(AgentIntakeReceipt).where(AgentIntakeReceipt.run_id == run.id))
    if receipt is None or run.conversation_id is None or run.input is None:
        raise ValueError("Addressed run lost its admission")
    await _verified_scope_user(db, receipt.author_id, run.org_id)
    message_id = UUID(run.input["user_message_id"])
    await _append_inbound(
        db, receipt, run.conversation_id, message_id, run.input["content"], run.input.get("input_request_id"),
    )
    pending = await db.scalar(
        select(AgentIntakeReceipt.id).where(
            AgentIntakeReceipt.address_key == receipt.address_key,
            AgentIntakeReceipt.question.is_not(None),
            AgentIntakeReceipt.continuation_id.is_(None),
        ).limit(1)
    )
    return pending is None


async def stage_addressed_result(
    db: AsyncSession, run: AgentRun, *, reply: str | None, question: str | None
) -> QueuedDeliveries:
    receipt = await db.scalar(select(AgentIntakeReceipt).where(AgentIntakeReceipt.run_id == run.id))
    if receipt is None:
        raise ValueError("Addressed run lost its receipt")
    if question:
        if receipt.respondent_id is None:
            raise SdkAgentRunError(403, "The designated respondent is no longer available")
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
        data={**_base_body(organization_id=run.org_id), "event_type": topic, "receipt_id": str(receipt.id)},
        organization_id=run.org_id,
        target_workflow_id=receipt.reply_workflow_id,
        dispatch_to_subscribers=receipt.reply_workflow_id is not None,
        require_source=True,
    )
    return await processor.queue_event_deliveries(event_id) if matches else QueuedDeliveries()


async def get_addressed_result(
    db: AsyncSession, principal: UserPrincipal, receipt_id: UUID
) -> AgentAddressedResult:
    caller = await _connector_caller(db, principal)
    assert caller.ctx is not None
    result = (await db.execute(
        select(AgentIntakeReceipt, AgentConversationAddress)
        .join(AgentConversationAddress, AgentConversationAddress.key == AgentIntakeReceipt.address_key)
        .where(AgentIntakeReceipt.id == receipt_id)
    )).one_or_none()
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
    if not (owns_address or configured_reader) or not user_reach(caller).covers(address.organization_id):
        raise SdkAgentRunError(404, "Addressed receipt not found")
    if receipt.reply is None and receipt.question is None:
        raise SdkAgentRunError(409, "There is no committed reply or question")
    result_address = thread_address(address.address)
    if "connection_id" in address.address:
        await _matching_addresses(db, address.owner_id, address.organization_id, result_address)
    return AgentAddressedResult.model_validate({
        "address": result_address,
        "external_message_id": receipt.external_message_id,
        "reply": receipt.reply,
        "question": receipt.question,
        "input_request_id": str(receipt.id) if receipt.question is not None else None,
        "respondent_user_id": str(receipt.respondent_id) if receipt.question and receipt.respondent_id else None,
    })
