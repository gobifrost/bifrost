"""Connector intake through the live Worker and separate reply subscriber."""

from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from src.models.enums import MessageRole
from src.models.orm import AgentRun, Conversation, Event, EventSource, Message
from src.models.orm.ai_models import AIModelAssignment
from tests.e2e.api.test_builtin_events import _wait_for_delivery
from tests.e2e.conftest import write_and_register


pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]

RELAY = '''from bifrost import agents, workflow

# Synthetic verified inbound receipts keyed by Teams account, tenant, conversation and activity.
TEAMS_INGRESS = {
    ("teams-connection-b", "entra-tenant-b", "4488", "42"): "https://initial.teams.fixture.invalid",
    ("teams-connection-b", "entra-tenant-b", "4488", "fast-followup"): "https://followup.teams.fixture.invalid",
    ("teams-connection-b", "entra-tenant-b", "4488", "43"): "https://answer.teams.fixture.invalid",
    ("teams-connection-b-secondary", "entra-tenant-b-secondary", "4488", "42"): "https://secondary.teams.fixture.invalid",
}

@workflow(name="accept_addressed_reply")
async def accept_addressed_reply(_event: dict) -> dict:
    receipt_id = _event["body"]["receipt_id"]
    result = await agents.get_addressed_result(receipt_id)
    destination = None
    if result.address.subject.startswith("teams."):
        destination = TEAMS_INGRESS[
            result.address.connection_id,
            result.address.tenant_id,
            result.address.external_conversation_id,
            result.external_message_id,
        ]
    return {
        "acknowledged": receipt_id,
        "result": result.model_dump(mode="json"),
        "verified_destination": destination,
    }
'''


@pytest_asyncio.fixture
async def addressed_model(e2e_client, platform_admin, db_session):
    headers = platform_admin.headers
    assignments_path = "/api/admin/ai/assignments"
    previous = e2e_client.get(assignments_path, headers=headers)
    assert previous.is_success, previous.text
    previous_id = next(
        (entry["profile_id"] for entry in previous.json() if entry["assignment_key"] == "chat_default"),
        None,
    )
    connection = e2e_client.post("/api/admin/ai/connections", headers=headers, json={
        "name": f"Addressed Chat {uuid4().hex[:8]}",
        "provider": "openai_compatible",
        "api_key": "fixture-key",
        "endpoint": "http://scheduler-fixtures:8080/v1",
    })
    assert connection.status_code == 201, connection.text
    connection_id = connection.json()["id"]
    profile_id = None
    try:
        profile = e2e_client.post("/api/admin/ai/profiles", headers=headers, json={
            "name": f"Addressed Chat {uuid4().hex[:8]}",
            "connection_id": connection_id,
            "model": "fixture-addressed-chat",
            "capabilities": {"source": "manual", "tool_calling": True},
            "enabled_for_chat": True,
        })
        assert profile.status_code == 201, profile.text
        profile_id = profile.json()["id"]
        assigned = e2e_client.put(
            f"{assignments_path}/chat_default", headers=headers, json={"profile_id": profile_id},
        )
        assert assigned.is_success, assigned.text
        yield profile_id
    finally:
        if profile_id is not None:
            if previous_id is not None:
                e2e_client.put(
                    f"{assignments_path}/chat_default", headers=headers, json={"profile_id": previous_id},
                ).raise_for_status()
            # The first configured model also receives the other default assignments.
            await db_session.execute(
                delete(AIModelAssignment).where(AIModelAssignment.profile_id == UUID(profile_id))
            )
            await db_session.commit()
            e2e_client.delete(f"/api/admin/ai/profiles/{profile_id}", headers=headers).raise_for_status()
        e2e_client.delete(f"/api/admin/ai/connections/{connection_id}", headers=headers).raise_for_status()


@pytest_asyncio.fixture
async def addressed_relay(e2e_client, platform_admin, org1, db_session):
    headers = platform_admin.headers
    path = "fixtures/accept_addressed_reply.py"
    registered = write_and_register(
        e2e_client, headers, path, RELAY, "accept_addressed_reply", organization_id=org1["id"],
    )
    sources = {}
    subscriptions = []
    try:
        for topic in ("agents.input_requested", "agents.reply"):
            source_id = await db_session.scalar(select(EventSource.id).where(EventSource.event_type == topic))
            assert source_id is not None
            sources[topic] = {"id": str(source_id), "event_type": topic}
            subscription = e2e_client.post(
                f"/api/events/sources/{source_id}/subscriptions",
                headers=headers,
                json={"workflow_id": registered["id"], "event_type": topic},
            )
            assert subscription.status_code == 201, subscription.text
            subscriptions.append((source_id, subscription.json()["id"]))
        yield registered["id"], sources
    finally:
        for source_id, subscription_id in subscriptions:
            response = e2e_client.delete(
                f"/api/events/sources/{source_id}/subscriptions/{subscription_id}", headers=headers,
            )
            assert response.is_success, response.text
        e2e_client.delete(f"/api/files/editor?path={path}", headers=headers).raise_for_status()


async def test_addressed_conversations_publish_input_and_reply_once(
    e2e_client, platform_admin, alice_user, bob_user, org2_user, org1, db_session, addressed_model, addressed_relay,
):
    headers = platform_admin.headers
    reply_workflow_id, sources = addressed_relay
    conversation_ids = []
    receipt_ids = []
    specialist_id = None

    def submit(payload, *, code=202, sender=headers):
        response = e2e_client.post("/api/agent-runs/receive", headers=sender, json=payload)
        assert response.status_code == code, response.text
        return response.json()

    def delivery(topic, receipt):
        receipt_id = receipt["receipt_id"]
        delivered = _wait_for_delivery(
            e2e_client, headers, sources[topic], lambda event: event["data"]["receipt_id"] == receipt_id,
        )
        event_body = delivered["event"]["data"]
        assert set(event_body) == {"schema_version", "occurred_at", "organization", "actor", "receipt_id"}
        execution_id = delivered["delivery"]["execution_id"]
        result = e2e_client.get(f"/api/executions/{execution_id}/result", headers=headers)
        assert result.is_success, result.text
        acknowledgement = result.json()["result"]
        assert acknowledgement["acknowledged"] == receipt_id
        return acknowledgement["result"], acknowledgement["verified_destination"]

    try:
        specialist_name = f"Teams Specialist {uuid4().hex[:8]}"
        specialist = e2e_client.post("/api/agents", headers=headers, json={
            "name": specialist_name, "description": "Synthetic Teams specialist",
            "system_prompt": "Help the verified Teams sender.",
            "access_level": "authenticated", "organization_id": org1["id"],
        })
        assert specialist.status_code == 201, specialist.text
        specialist_id = specialist.json()["id"]
        for subject, author, respondent, connection, tenant in [
            ("ticket.public", alice_user, bob_user, "halo-connection-a", "halo-company-a"),
            ("teams.channel", bob_user, alice_user, "teams-connection-b", "entra-tenant-b"),
        ]:
            address = {
                "subject": subject, "connection_id": connection, "tenant_id": tenant,
                "external_conversation_id": "4488",
                **({"root_message_id": "root-1"} if subject == "teams.channel" else {}),
            }
            inbound = {
                "address": address, "external_message_id": "42",
                "author_user_id": str(author.user_id),
                "content": "[fixture:ask] Please continue after you get the code.",
                "reply_workflow_id": reply_workflow_id,
                "organization_id": org1["id"],
                "respondent_user_id": str(respondent.user_id),
                **({"agent_name": specialist_name} if subject == "teams.channel" else {}),
            }
            opened = submit(inbound)
            conversation_ids.append(UUID(opened["conversation_id"]))
            receipt_ids.append(opened["receipt_id"])
            assert submit(inbound) == {**opened, "duplicate": True}
            followup_payload = {**inbound, "external_message_id": "fast-followup", "content": "One extra detail."}
            followup = submit(followup_payload)
            assert followup["conversation_id"] == opened["conversation_id"]
            receipt_ids.append(followup["receipt_id"])
            waiting, initial_destination = delivery("agents.input_requested", opened)
            extra, followup_destination = delivery("agents.reply", followup)
            assert waiting["external_message_id"] == "42"
            assert extra["external_message_id"] == "fast-followup"
            assert extra["reply"] == "ok"
            if subject == "teams.channel":
                assert initial_destination == "https://initial.teams.fixture.invalid"
                assert followup_destination == "https://followup.teams.fixture.invalid"
            assert waiting["question"] == "What is the synthetic confirmation code?"
            assert waiting["reply"] is None
            assert waiting["respondent_user_id"] == str(respondent.user_id)
            answer = {
                "address": address, "external_message_id": "43", "content": "Synthetic confirmation is ABC.",
                "organization_id": org1["id"], "input_request_id": waiting["input_request_id"],
                "author_user_id": str(respondent.user_id),
            }
            submit({**answer, "author_user_id": str(author.user_id)}, code=404)
            submit(answer, code=403, sender=org2_user.headers)
            alternate = {"ticket.public": "ticket.private", "teams.channel": "teams.dm"}[subject]
            mismatched = {k: v for k, v in address.items() if k != "root_message_id"}
            submit({**answer, "address": {**mismatched, "subject": alternate}}, code=404)
            submit({**answer, "address": {**address, "tenant_id": "different-tenant"}}, code=404)
            submit({**answer, "address": {**address, "connection_id": "different-connection"}}, code=404)
            if subject == "teams.channel":
                submit({**answer, "address": {**address, "root_message_id": "another-root"}}, code=404)
            continued = submit(answer, sender=respondent.headers)
            receipt_ids.append(continued["receipt_id"])
            assert continued["conversation_id"] == opened["conversation_id"]
            assert continued["run_id"] != opened["run_id"]
            assert submit(answer, sender=respondent.headers) == {**continued, "duplicate": True}
            submit({**answer, "external_message_id": "44"}, code=404)
            outcome, answer_destination = delivery("agents.reply", continued)
            assert outcome["external_message_id"] == "43"
            if subject == "teams.channel":
                assert answer_destination == "https://answer.teams.fixture.invalid"
            assert outcome["reply"] == "ok"
            assert outcome["question"] is None
            assert outcome["address"]["external_conversation_id"] == address["external_conversation_id"]
            status = e2e_client.get(f"/api/agent-runs/receipts/{continued['receipt_id']}", headers=respondent.headers)
            assert status.status_code == 404
            chat = e2e_client.get(f"/api/chat/conversations/{opened['conversation_id']}", headers=headers)
            assert chat.status_code == 404
            continuation = await db_session.get_one(AgentRun, UUID(continued["run_id"]))
            assert continuation.acting_user_id == author.user_id
            assert continuation.run_user_id == platform_admin.user_id
            rerun = e2e_client.post(f"/api/agent-runs/{continued['run_id']}/rerun", headers=headers)
            assert rerun.status_code == 409
            assert continuation.agent_id == (UUID(specialist_id) if subject == "teams.channel" else None)
            messages = await db_session.scalars(
                select(Message).where(
                    Message.conversation_id == UUID(opened["conversation_id"]),
                    Message.role == MessageRole.USER,
                ).order_by(Message.sequence)
            )
            assert [message.content for message in messages] == [
                inbound["content"], followup_payload["content"], answer["content"],
            ]

            other_account_address = {
                **mismatched, "subject": alternate,
                "connection_id": f"{connection}-secondary", "tenant_id": f"{tenant}-secondary",
            }
            other = submit({
                **inbound, "address": other_account_address, "content": "A separate account's message.",
            })
            conversation_ids.append(UUID(other["conversation_id"]))
            receipt_ids.append(other["receipt_id"])
            other_result, secondary_destination = delivery("agents.reply", other)
            assert other_result["external_message_id"] == "42"
            if alternate == "teams.dm":
                assert secondary_destination == "https://secondary.teams.fixture.invalid"
            assert other_result["address"] == {
                **other_account_address, "root_message_id": None,
            }

        assert len(set(conversation_ids)) == 4
        emitted = await db_session.scalars(
            select(Event.data["receipt_id"].as_string()).where(Event.data["receipt_id"].as_string().in_(receipt_ids))
        )
        assert sorted(emitted) == sorted(receipt_ids)
    finally:
        await db_session.execute(delete(Event).where(Event.data["receipt_id"].as_string().in_(receipt_ids)))
        await db_session.execute(delete(Conversation).where(Conversation.id.in_(conversation_ids)))
        await db_session.commit()
        if specialist_id is not None:
            e2e_client.delete(f"/api/agents/{specialist_id}", headers=headers).raise_for_status()


async def test_external_thread_continues_when_intake_workflow_changes(
    e2e_client, platform_admin, alice_user, org1, addressed_model, addressed_relay, db_session,
):
    """Authorized intake workflows share one verified external conversation."""
    from tests.e2e.conftest import execute_workflow_sync

    headers = platform_admin.headers
    reply_workflow_id, sources = addressed_relay
    paths = []
    receipts = []

    def run(workflow_id, message_id, subject="teams.dm", **input_data):
        job = execute_workflow_sync(
            e2e_client, headers, workflow_id, org_id=org1["id"],
            input_data={"message_id": message_id, "subject": subject, **input_data},
        )
        assert job["status"] in ("Success", "Completed"), job.get("error")
        receipts.append(job["result"])
        return job["result"]

    try:
        ids = []
        for name in ("primary_dm_intake", "replacement_dm_intake"):
            code = f"""from bifrost import agents, workflow
from bifrost.models import AgentConversationAddress

@workflow(name="{name}")
async def {name}(
    message_id: str,
    subject: str,
    action: str = "receive",
    content: str = "Fixture message",
    receipt_id: str | None = None,
    input_request_id: str | None = None,
    reply_workflow_id: str | None = None,
) -> dict:
    address = AgentConversationAddress(connection_id="fixture-install", tenant_id="fixture-tenant",
        subject=subject, external_conversation_id="17")
    if action == "lookup":
        return (await agents.get_addressed_result(receipt_id)).model_dump(mode="json")
    receipt = await agents.receive(
        address, message_id, "{alice_user.user_id}", content,
        organization_id="{org1['id']}", input_request_id=input_request_id,
        reply_workflow_id=reply_workflow_id,
    )
    return receipt.model_dump(mode="json")
"""
            path = f"fixtures/{name}.py"
            registered = write_and_register(e2e_client, headers, path, code, name, organization_id=org1["id"])
            paths.append(path)
            ids.append(registered["id"])
        first = run(ids[0], "1")
        assert run(ids[0], "1") == {**first, "duplicate": True}
        assert run(ids[0], "2")["conversation_id"] == first["conversation_id"]
        second = run(ids[1], "1")
        assert second == {**first, "duplicate": True}
        assert run(ids[1], "3")["conversation_id"] == first["conversation_id"]
        private = run(ids[0], "1", "staff")
        assert private["conversation_id"] not in {first["conversation_id"], second["conversation_id"]}

        asked = run(
            ids[0], "question", subject="ticket.public",
            content="[fixture:ask] Ask for the confirmation code.",
            reply_workflow_id=reply_workflow_id,
        )
        _wait_for_delivery(
            e2e_client, headers, sources["agents.input_requested"],
            lambda event: event["data"]["receipt_id"] == asked["receipt_id"],
        )
        question = run(ids[1], "unused", action="lookup", receipt_id=asked["receipt_id"])
        assert question["input_request_id"] == asked["receipt_id"]
        assert question["question"] == "What is the synthetic confirmation code?"
        continued = run(
            ids[1], "answer", subject="ticket.public", action="receive",
            input_request_id=question["input_request_id"],
            content="The synthetic confirmation is ABC.", reply_workflow_id=reply_workflow_id,
        )
        assert continued["conversation_id"] == asked["conversation_id"]
        for viewer in (alice_user, platform_admin):
            opened = e2e_client.get(f"/api/chat/conversations/{first['conversation_id']}", headers=viewer.headers)
            assert opened.status_code == 404
    finally:
        # Finish queued runs before discarding the installed fixtures.
        from tests.e2e.conftest import poll_until
        for run_id in {entry["run_id"] for entry in receipts if entry.get("run_id")}:
            def settled():
                result = e2e_client.get(f"/api/agent-runs/{run_id}", headers=headers)
                return result.is_success and result.json()["status"] in {"completed","failed","cancelled"}
            assert poll_until(settled, max_wait=30, interval=0.2)
        for path in paths:
            e2e_client.delete(f"/api/files/editor?path={path}", headers=headers).raise_for_status()
