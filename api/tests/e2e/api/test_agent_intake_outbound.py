"""Outbound addressed turns retain one DM history without launching agent runs."""

from functools import partial
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, func, select

from src.models.enums import MessageRole
from src.models.orm import AgentRun, Conversation, Event, Message
from tests.e2e.conftest import execute_workflow_sync, poll_until, write_and_register


pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


async def test_record_sent_is_idempotent_and_replays_outbound_dm_history(
    e2e_client,
    platform_admin,
    alice_user,
    org1,
    org2_user,
    addressed_model,
    db_session,
):
    """Only inbound turns run the model; sent connector messages are its history."""
    headers = platform_admin.headers
    workflow_paths: list[str] = []
    conversation_ids: set[UUID] = set()
    conversation_id: UUID | None = None
    receipt_ids: list[str] = []
    agent_id: UUID | None = None
    suffix = uuid4().hex[:8]
    reminder = "Reminder: please reply to ticket INC-42 before the customer callback."
    unrelated_question = "Unrelated question: where is the nearest coffee shop?"
    ticket_notification = "Ticket INC-42: the customer confirmed Thursday at 10 AM."
    separate_ticket_notification = "Private ticket INC-42 note: do not send this to the DM."
    reply = "Thanks, I will follow up with the customer now."

    address = {
        "subject": "teams.dm",
        "tenant_id": f"fixture-tenant-{suffix}",
        "external_conversation_id": f"dm-{suffix}",
    }

    def execute(workflow_id: str, **input_data: str | bool) -> dict:
        result = execute_workflow_sync(
            e2e_client,
            headers,
            workflow_id,
            org_id=org1["id"],
            input_data=input_data,
        )
        assert result["status"] in {"Success", "Completed"}, result.get("error")
        assert isinstance(result["result"], dict)
        return result["result"]

    def completed(run_id: str) -> dict | None:
        result = e2e_client.get(f"/api/agent-runs/{run_id}", headers=headers)
        if not result.is_success:
            return None
        body = result.json()
        if body["status"] in {"failed", "cancelled"}:
            pytest.fail(str(body))
        return body if body["status"] == "completed" else None

    try:
        agent_name = f"Outbound History Agent {suffix}"
        agent = e2e_client.post(
            "/api/agents",
            headers=headers,
            json={
                "name": agent_name,
                "description": "Exercises durable outbound connector history.",
                "system_prompt": "Reply concisely.",
                "access_level": "authenticated",
                "organization_id": org1["id"],
                "llm_profile_id": addressed_model,
            },
        )
        assert agent.status_code == 201, agent.text
        agent_id = UUID(agent.json()["id"])

        outbound_name = f"record_outbound_dm_{suffix}"
        outbound_path = f"fixtures/{outbound_name}.py"
        outbound = write_and_register(
            e2e_client,
            headers,
            outbound_path,
            f'''from bifrost import agents, workflow
from bifrost.client import BifrostAPIError
from bifrost.models import AgentConversationAddress

@workflow(name="{outbound_name}")
async def {outbound_name}(
    message_id: str,
    content: str,
    subject: str = "teams.dm",
    external_conversation_id: str = "{address['external_conversation_id']}",
    expect_conflict: bool = False,
    check_inbound_echo: bool = False,
) -> dict:
    address = AgentConversationAddress(
        subject=subject,
        tenant_id="{address['tenant_id']}",
        external_conversation_id=external_conversation_id,
    )
    try:
        receipt = await agents.record_sent(
            address, message_id, content, organization_id="{org1['id']}",
        )
    except BifrostAPIError as exc:
        if expect_conflict:
            return {{"status_code": exc.response.status_code}}
        raise
    result = receipt.model_dump(mode="json")
    if check_inbound_echo:
        try:
            await agents.receive(
                address, message_id, "{alice_user.user_id}", "Provider echo",
                agent_name="{agent_name}", organization_id="{org1['id']}",
            )
        except BifrostAPIError as exc:
            result["inbound_echo_status"] = exc.response.status_code
    return result
''',
            outbound_name,
            organization_id=org1["id"],
        )
        workflow_paths.append(outbound_path)

        inbound_name = f"receive_outbound_dm_{suffix}"
        inbound_path = f"fixtures/{inbound_name}.py"
        inbound = write_and_register(
            e2e_client,
            headers,
            inbound_path,
            f'''from bifrost import agents, workflow
from bifrost.client import BifrostAPIError
from bifrost.models import AgentConversationAddress

@workflow(name="{inbound_name}")
async def {inbound_name}(message_id: str, content: str, check_outbound_echo: bool = False, start_run: bool = True) -> dict:
    address = AgentConversationAddress(
        subject="teams.dm",
        tenant_id="{address['tenant_id']}",
        external_conversation_id="{address['external_conversation_id']}",
    )
    receipt = await agents.receive(
        address, message_id, "{alice_user.user_id}", content,
        agent_name="{agent_name}" if start_run else None, organization_id="{org1['id']}",
        start_run=start_run,
    )
    result = receipt.model_dump(mode="json")
    if check_outbound_echo:
        try:
            await agents.record_sent(
                address, message_id, "Provider echo", organization_id="{org1['id']}",
            )
        except BifrostAPIError as exc:
            result["outbound_echo_status"] = exc.response.status_code
    return result
''',
            inbound_name,
            organization_id=org1["id"],
        )
        workflow_paths.append(inbound_path)

        sent = execute(outbound["id"], message_id="sent-reminder", content=reminder)
        conversation_id = UUID(sent["conversation_id"])
        conversation_ids.add(conversation_id)
        receipt_ids.append(sent["receipt_id"])
        assert sent["duplicate"] is False
        assert await db_session.scalar(
            select(func.count()).select_from(AgentRun).where(AgentRun.conversation_id == conversation_id)
        ) == 0

        same_text_new_provider_message = execute(
            outbound["id"], message_id="sent-reminder-copy", content=reminder,
        )
        receipt_ids.append(same_text_new_provider_message["receipt_id"])
        assert same_text_new_provider_message["duplicate"] is False
        assert same_text_new_provider_message["receipt_id"] != sent["receipt_id"]
        assert same_text_new_provider_message["conversation_id"] == sent["conversation_id"]

        separate_ticket_thread = execute(
            outbound["id"],
            message_id="ticket-thread-notification",
            content=separate_ticket_notification,
            subject="ticket.private",
        )
        separate_ticket_conversation_id = UUID(separate_ticket_thread["conversation_id"])
        conversation_ids.add(separate_ticket_conversation_id)
        receipt_ids.append(separate_ticket_thread["receipt_id"])
        assert separate_ticket_thread["conversation_id"] != sent["conversation_id"]
        separate_ticket_message = await db_session.scalar(
            select(Message).where(Message.conversation_id == separate_ticket_conversation_id)
        )
        assert separate_ticket_message is not None
        assert (separate_ticket_message.role, separate_ticket_message.content) == (
            MessageRole.ASSISTANT,
            separate_ticket_notification,
        )
        assert await db_session.scalar(
            select(func.count())
            .select_from(AgentRun)
            .where(AgentRun.conversation_id.in_(conversation_ids))
        ) == 0

        retry = execute(outbound["id"], message_id="sent-reminder", content=reminder)
        assert retry == {**sent, "duplicate": True}
        assert await db_session.scalar(
            select(func.count()).select_from(AgentRun).where(AgentRun.conversation_id == conversation_id)
        ) == 0

        changed_retry = execute(
            outbound["id"],
            message_id="sent-reminder",
            content="Changed reminder content must not overwrite the provider receipt.",
            expect_conflict=True,
        )
        assert changed_retry == {"status_code": 409}

        outbound_echo = execute(
            outbound["id"],
            message_id="outbound-direction-collision",
            content="This provider-sent message must not be admitted again as inbound.",
            external_conversation_id=f"collision-{suffix}",
            check_inbound_echo=True,
        )
        conversation_ids.add(UUID(outbound_echo["conversation_id"]))
        assert outbound_echo["inbound_echo_status"] == 409

        denied = e2e_client.post(
            "/api/agent-runs/record-sent",
            headers=org2_user.headers,
            json={
                "address": address,
                "external_message_id": "other-org-sent",
                "content": "This organization cannot write to the first organization's DM.",
                "organization_id": org1["id"],
            },
        )
        assert denied.status_code == 403, denied.text

        context_text = "The ticket is about a monitor at the reception desk."
        history = execute(inbound["id"], message_id="context", content=context_text, start_run=False)
        assert history["conversation_id"] == sent["conversation_id"]
        assert history["run_id"] is None and not history["duplicate"]
        recorded = await db_session.scalar(select(Message).where(
            Message.conversation_id == conversation_id, Message.content == context_text,
        ))
        assert recorded is not None and recorded.thread_input is not None
        assert recorded.thread_input["author_user_id"] == str(alice_user.user_id)
        assert await db_session.scalar(
            select(func.count()).select_from(AgentRun).where(AgentRun.conversation_id == conversation_id)
        ) == 0
        duplicate = execute(inbound["id"], message_id="context", content=context_text, start_run=False)
        assert duplicate == {**history, "duplicate": True}
        passive = {
            "address": address, "external_message_id": "context", "author_user_id": str(alice_user.user_id),
            "content": context_text, "organization_id": org1["id"], "start_run": False,
        }
        for changes, code in [
            ({"start_run": True, "agent_name": agent_name}, 409),
            ({"content": "different"}, 409),
            ({"reply_workflow_id": str(uuid4())}, 422),
            ({"input_request_id": str(uuid4())}, 422),
            ({"agent_name": agent_name}, 422),
            ({"respondent_user_id": str(alice_user.user_id)}, 422),
            ({"author_user_id": str(org2_user.user_id)}, 403),
        ]:
            response = e2e_client.post("/api/agent-runs/receive", headers=headers, json={**passive, **changes})
            assert response.status_code == code, response.text

        first_inbound = execute(
            inbound["id"],
            message_id="incoming-unrelated",
            content=unrelated_question,
            check_outbound_echo=True,
        )
        receipt_ids.append(first_inbound["receipt_id"])
        assert first_inbound["conversation_id"] == sent["conversation_id"]
        assert first_inbound["outbound_echo_status"] == 409
        first_run = poll_until(
            partial(completed, first_inbound["run_id"]), max_wait=30, interval=0.2,
        )
        assert first_run is not None
        assert first_run["output"]["text"] == "ok"

        notification = execute(
            outbound["id"], message_id="sent-ticket-notification", content=ticket_notification,
        )
        receipt_ids.append(notification["receipt_id"])
        assert notification["conversation_id"] == sent["conversation_id"]
        assert await db_session.scalar(
            select(func.count()).select_from(AgentRun).where(AgentRun.conversation_id == conversation_id)
        ) == 1

        received_reply = execute(
            inbound["id"],
            message_id="incoming-reply",
            content=f"{reply} [fixture:verify-addressed-history]",
        )
        receipt_ids.append(received_reply["receipt_id"])
        assert received_reply["conversation_id"] == sent["conversation_id"]
        reply_run = poll_until(
            partial(completed, received_reply["run_id"]), max_wait=30, interval=0.2,
        )
        assert reply_run is not None
        assert reply_run["output"]["text"] == "Fixture outbound history verified."
        assert await db_session.scalar(
            select(func.count()).select_from(AgentRun).where(AgentRun.conversation_id == conversation_id)
        ) == 2

        sent_receipts = [
            history["receipt_id"], sent["receipt_id"], same_text_new_provider_message["receipt_id"],
            separate_ticket_thread["receipt_id"], notification["receipt_id"],
        ]
        event_count = await db_session.scalar(
            select(func.count()).select_from(Event).where(Event.data["receipt_id"].as_string().in_(sent_receipts))
        )
        assert event_count == 0

        # Provider input was checked on the second inbound turn. Verify durable roles and order too.
        messages = await db_session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.sequence)
        )
        assert [(message.role, message.content) for message in messages] == [
            (MessageRole.ASSISTANT, reminder),
            (MessageRole.ASSISTANT, reminder),
            (MessageRole.USER, context_text),
            (MessageRole.USER, unrelated_question),
            (MessageRole.ASSISTANT, "ok"),
            (MessageRole.ASSISTANT, ticket_notification),
            (MessageRole.USER, f"{reply} [fixture:verify-addressed-history]"),
            (MessageRole.ASSISTANT, "Fixture outbound history verified."),
        ]
    finally:
        if receipt_ids:
            await db_session.execute(
                delete(Event).where(Event.data["receipt_id"].as_string().in_(receipt_ids))
            )
        if conversation_ids:
            await db_session.execute(delete(Conversation).where(Conversation.id.in_(conversation_ids)))
        await db_session.commit()
        if agent_id is not None:
            e2e_client.delete(f"/api/agents/{agent_id}", headers=headers).raise_for_status()
        for path in workflow_paths:
            e2e_client.delete(f"/api/files/editor?path={path}", headers=headers).raise_for_status()
