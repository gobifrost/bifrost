"""Connector intake through the live Worker and separate reply subscriber."""

from functools import partial
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, select

from src.models.enums import AgentAccessLevel, MessageRole
from src.models.orm import AgentRun, AgentRunStep, Conversation, Event, EventSource, Message
from src.models.orm.agent_intake import AgentConversationAddress
from src.models.orm.executions import Execution
from src.models.orm.users import Role, RolePermission, User, UserRole, UserRoleBoundary
from src.models.orm.workflows import Workflow
from tests.e2e.api.test_builtin_events import _wait_for_delivery
from tests.e2e.conftest import execute_workflow_sync, poll_until, write_and_register


pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]

RELAY = '''from bifrost import agents, threads, workflow
from bifrost.client import BifrostAPIError
from bifrost.models import AgentConversationAddress

# Synthetic verified inbound receipts keyed by Teams tenant, conversation and activity.
TEAMS_INGRESS = {
    ("entra-tenant-b", "4488", "42"): "https://initial.teams.fixture.invalid",
    ("entra-tenant-b", "4488", "fast-followup"): "https://followup.teams.fixture.invalid",
    ("entra-tenant-b", "4488", "43"): "https://answer.teams.fixture.invalid",
    ("entra-tenant-b-secondary", "4488", "42"): "https://secondary.teams.fixture.invalid",
}

@workflow(name="submit_addressed_thread")
async def submit_addressed_thread(
    address: dict,
    external_message_id: str,
    content: str,
    verified_sender_id: str | None = None,
    agent_name: str | None = None,
    input_request_id: str | None = None,
    reply_workflow_id: str | None = None,
    respondent_user_id: str | None = None,
) -> dict:
    try:
        message = await threads.append(
            AgentConversationAddress.model_validate(address),
            external_message_id=external_message_id,
            content=content,
            author="Halo",
            input_request_id=input_request_id,
        )
        handle = await agents.enqueue(
            agent_name,
            message_id=message.message_id,
            run_as=verified_sender_id,
            respondent_user_id=respondent_user_id,
            reply_workflow_id=reply_workflow_id,
        )
    except BifrostAPIError as exc:
        return {"status_code": exc.response.status_code}
    return {**message.model_dump(mode="json"), **handle.model_dump(mode="json")}

@workflow(name="accept_addressed_reply")
async def accept_addressed_reply(_event: dict) -> dict:
    receipt_id = _event["body"]["receipt_id"]
    result = await agents.get_addressed_result(receipt_id)
    destination = None
    if result.address.subject.startswith("teams."):
        destination = TEAMS_INGRESS[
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
async def addressed_relay(e2e_client, platform_admin, org1, db_session):
    headers = platform_admin.headers
    path = "fixtures/accept_addressed_reply.py"
    registered = write_and_register(
        e2e_client, headers, path, RELAY, "accept_addressed_reply", organization_id=org1["id"],
    )
    intake = write_and_register(
        e2e_client, headers, path, RELAY, "submit_addressed_thread", organization_id=org1["id"],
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
        yield {"reply_workflow_id": registered["id"], "intake_workflow_id": intake["id"], "sources": sources}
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
    reply_workflow_id = addressed_relay["reply_workflow_id"]
    intake_workflow_id = addressed_relay["intake_workflow_id"]
    sources = addressed_relay["sources"]
    conversation_ids = []
    receipt_ids = []
    specialist_id = None
    behavior_url = "/api/admin/ai/behavior"
    behavior = e2e_client.get(behavior_url, headers=headers)
    behavior.raise_for_status()
    previous_mode = behavior.json()["agent_execution_mode"]

    def submit(payload, *, code=202, sender=headers):
        if sender != headers:
            response = e2e_client.post(
                "/api/threads/append",
                headers=sender,
                json={
                    "address": payload["address"],
                    "external_message_id": payload["external_message_id"],
                    "content": payload["content"],
                    "author": "Halo",
                    "organization_id": payload["organization_id"],
                    "input_request_id": payload.get("input_request_id"),
                },
            )
            assert response.status_code == code, response.text
            return response.json()
        execution = execute_workflow_sync(
            e2e_client,
            headers,
            intake_workflow_id,
            org_id=org1["id"],
            input_data={
                "address": payload["address"],
                "external_message_id": payload["external_message_id"],
                "content": payload["content"],
                "verified_sender_id": payload.get("author_user_id"),
                "agent_name": payload.get("agent_name"),
                "input_request_id": payload.get("input_request_id"),
                "reply_workflow_id": payload.get("reply_workflow_id"),
                "respondent_user_id": payload.get("respondent_user_id"),
            },
        )
        assert execution["status"] in {"Success", "Completed"}, execution.get("error")
        result = execution["result"]
        assert result.get("status_code", 202) == code, result
        return result

    def delivery(topic, receipt):
        receipt_id = receipt["receipt_id"]
        delivered = _wait_for_delivery(
            e2e_client, headers, sources[topic], lambda event: event["data"]["receipt_id"] == receipt_id,
        )
        event_body = delivered["event"]["data"]
        assert event_body["event_type"] == topic
        assert set(event_body) == {"schema_version", "occurred_at", "organization", "actor", "event_type", "receipt_id"}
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
        for subject, author, respondent, tenant in [
            ("ticket.public", alice_user, bob_user, "halo-company-a"),
            ("teams.channel", bob_user, alice_user, "entra-tenant-b"),
        ]:
            # Exercise the production Automatic agentless path. The fixture
            # model requests input using the actual advertised native tool.
            mode = "automatic" if subject == "ticket.public" else previous_mode
            e2e_client.put(behavior_url, headers=headers, json={"agent_execution_mode": mode}).raise_for_status()
            address = {
                "subject": subject, "tenant_id": tenant,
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
            conversation_ids.append(UUID(opened["thread_id"]))
            receipt_ids.append(opened["receipt_id"])
            original_run = await db_session.get_one(AgentRun, UUID(opened["run_id"]))
            assert original_run.acting_user_id == author.user_id
            assert original_run.run_user_id == author.user_id
            assert original_run.caller_user_id == str(platform_admin.user_id)
            assert original_run.permission_workflow_id is None
            assert submit(inbound) == {**opened, "duplicate": True}
            followup_payload = {**inbound, "external_message_id": "fast-followup", "content": "One extra detail."}
            followup = submit(followup_payload)
            assert followup["thread_id"] == opened["thread_id"]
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
            submit(answer, code=403, sender=org2_user.headers)
            alternate = {"ticket.public": "ticket.private", "teams.channel": "teams.dm"}[subject]
            mismatched = {k: v for k, v in address.items() if k != "root_message_id"}
            submit({**answer, "address": {**mismatched, "subject": alternate}}, code=404)
            submit({**answer, "address": {**address, "tenant_id": "different-tenant"}}, code=404)
            if subject == "teams.channel":
                submit({**answer, "address": {**address, "root_message_id": "another-root"}}, code=404)
            continued = submit(answer)
            receipt_ids.append(continued["receipt_id"])
            assert continued["thread_id"] == opened["thread_id"]
            assert continued["run_id"] != opened["run_id"]
            assert submit(answer) == {**continued, "duplicate": True}
            submit({**answer, "external_message_id": "late-answer"}, code=409)
            outcome, answer_destination = delivery("agents.reply", continued)
            assert outcome["external_message_id"] == "43"
            if subject == "teams.channel":
                assert answer_destination == "https://answer.teams.fixture.invalid"
            assert outcome["reply"] == "ok"
            assert outcome["question"] is None
            assert outcome["address"]["external_conversation_id"] == address["external_conversation_id"]
            status = e2e_client.get(f"/api/agent-runs/receipts/{continued['receipt_id']}", headers=respondent.headers)
            assert status.status_code == 404
            chat = e2e_client.get(f"/api/chat/conversations/{opened['thread_id']}", headers=headers)
            assert chat.status_code == 404
            continuation = await db_session.get_one(AgentRun, UUID(continued["run_id"]))
            assert continuation.acting_user_id == author.user_id
            assert continuation.run_user_id == original_run.run_user_id
            assert continuation.caller_user_id == original_run.caller_user_id
            assert continuation.permission_workflow_id is None
            rerun = e2e_client.post(f"/api/agent-runs/{continued['run_id']}/rerun", headers=headers)
            assert rerun.status_code == 409
            assert continuation.agent_id == (UUID(specialist_id) if subject == "teams.channel" else None)
            messages = await db_session.scalars(
                select(Message).where(
                    Message.conversation_id == UUID(opened["thread_id"]),
                    Message.role == MessageRole.USER,
                ).order_by(Message.sequence)
            )
            assert [message.content for message in messages] == [
                inbound["content"], followup_payload["content"], answer["content"],
            ]

            other_account_address = {
                **mismatched, "subject": alternate,
                "tenant_id": f"{tenant}-secondary",
            }
            other = submit({
                **inbound, "address": other_account_address, "content": "A separate account's message.",
            })
            conversation_ids.append(UUID(other["thread_id"]))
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
        e2e_client.put(behavior_url, headers=headers, json={"agent_execution_mode": previous_mode}).raise_for_status()
        await db_session.execute(delete(Event).where(Event.data["receipt_id"].as_string().in_(receipt_ids)))
        await db_session.execute(delete(Conversation).where(Conversation.id.in_(conversation_ids)))
        await db_session.commit()
        if specialist_id is not None:
            e2e_client.delete(f"/api/agents/{specialist_id}", headers=headers).raise_for_status()


async def test_workflow_intake_uses_verified_author_permissions_and_retains_them_in_worker(
    e2e_client, platform_admin, org1, db_session, addressed_model,
):
    """A connector workflow has no authority over the verified message author."""
    suffix = uuid4().hex[:8]
    allowed_role_id, denied_role_id = uuid4(), uuid4()
    allowed_author_id, denied_author_id = uuid4(), uuid4()
    path = f"fixtures/verified_author_intake_{suffix}.py"
    conversation_id = None
    agent_id = None

    try:
        org_id = UUID(org1["id"])
        db_session.add_all([
            Role(id=allowed_role_id, name=f"Can receive {suffix}", created_by="test"),
            Role(id=denied_role_id, name=f"Cannot receive {suffix}", created_by="test"),
            RolePermission(role_id=allowed_role_id, permission="agents.execute"),
            RolePermission(role_id=allowed_role_id, permission="agents.readbasic"),
            RolePermission(role_id=denied_role_id, permission="agents.readbasic"),
            User(
                id=allowed_author_id, email=f"receive-allowed-{suffix}@example.test",
                name="Permitted Author", organization_id=org_id, base_role_id=allowed_role_id,
                is_active=True, is_verified=True,
            ),
            User(
                id=denied_author_id, email=f"receive-denied-{suffix}@example.test",
                name="Denied Author", organization_id=org_id, base_role_id=denied_role_id,
                is_active=True, is_verified=True,
            ),
        ])
        await db_session.flush()
        db_session.add(UserRole(user_id=allowed_author_id, role_id=allowed_role_id, assigned_by="test"))
        await db_session.flush()
        db_session.add(
            UserRoleBoundary(
                user_id=allowed_author_id, role_id=allowed_role_id,
                kind="organization", organization_id=org_id,
            ),
        )
        await db_session.commit()
        name = f"verified_author_intake_{suffix}"
        agent_name = f"Verified author specialist {suffix}"
        agent = e2e_client.post(
            "/api/agents",
            headers=platform_admin.headers,
            json={
                "name": agent_name,
                "description": "Restricts connector receipt admission to the verified author.",
                "system_prompt": "Reply concisely.",
                "access_level": AgentAccessLevel.ROLE_BASED.value,
                "role_ids": [str(allowed_role_id)],
                "organization_id": org1["id"],
                "llm_profile_id": addressed_model,
            },
        )
        assert agent.status_code == 201, agent.text
        agent_id = agent.json()["id"]
        registered = write_and_register(
            e2e_client,
            platform_admin.headers,
            path,
            f'''from bifrost import agents, threads, workflow
from bifrost.client import BifrostAPIError
from bifrost.models import AgentConversationAddress

@workflow(name="{name}")
async def {name}(allowed_author_id: str, denied_author_id: str) -> dict:
    address = AgentConversationAddress(
        subject="ticket.public", tenant_id="fixture-{suffix}", external_conversation_id="authority",
    )
    try:
        denied = await threads.append(
            address,
            external_message_id="denied",
            content="Denied author message",
            author="Halo",
            organization_id="{org1['id']}",
        )
        await agents.enqueue(
            "{agent_name}", message_id=denied.message_id, run_as=denied_author_id,
        )
    except BifrostAPIError as exc:
        denied_status = exc.response.status_code
    else:
        denied_status = None
    message = await threads.append(
        address,
        external_message_id="accepted",
        content="Permitted author message",
        author="Halo",
        organization_id="{org1['id']}",
    )
    accepted = await agents.enqueue(
        "{agent_name}", message_id=message.message_id, run_as=allowed_author_id,
    )
    return {{
        "denied_status": denied_status,
        "accepted": {{**message.model_dump(mode="json"), **accepted.model_dump(mode="json")}},
    }}
''',
            name,
            organization_id=org1["id"],
        )
        workflow = await db_session.get_one(Workflow, UUID(registered["id"]))
        workflow.permission_mode = "restricted"
        await db_session.commit()

        execution = execute_workflow_sync(
            e2e_client,
            platform_admin.headers,
            registered["id"],
            org_id=org1["id"],
            input_data={
                "allowed_author_id": str(allowed_author_id),
                "denied_author_id": str(denied_author_id),
            },
        )
        assert execution["status"] in {"Success", "Completed"}, execution.get("error")
        result = execution["result"]
        assert result["denied_status"] == 404
        receipt = result["accepted"]
        conversation_id = UUID(receipt["thread_id"])
        run_id = UUID(receipt["run_id"])

        def completed() -> dict | None:
            response = e2e_client.get(f"/api/agent-runs/{run_id}", headers=platform_admin.headers)
            if not response.is_success:
                return None
            run = response.json()
            assert run["status"] not in {"failed", "cancelled"}, run
            return run if run["status"] == "completed" else None

        completed_run = poll_until(completed, max_wait=30, interval=0.2)
        assert completed_run is not None
        accepted_run = await db_session.get_one(AgentRun, run_id, populate_existing=True)
        address = await db_session.scalar(
            select(AgentConversationAddress).where(
                AgentConversationAddress.conversation_id == conversation_id
            )
        )
        assert address is not None
        assert address.owner_id == platform_admin.user_id
        assert accepted_run.acting_user_id == allowed_author_id
        assert accepted_run.run_user_id == allowed_author_id
        assert accepted_run.caller_user_id == str(platform_admin.user_id)
        assert accepted_run.permission_workflow_id is None
    finally:
        if agent_id is not None:
            e2e_client.delete(f"/api/agents/{agent_id}", headers=platform_admin.headers).raise_for_status()
        if conversation_id is not None:
            await db_session.execute(delete(Conversation).where(Conversation.id == conversation_id))
        await db_session.execute(delete(User).where(User.id.in_([allowed_author_id, denied_author_id])))
        await db_session.execute(delete(Role).where(Role.id.in_([allowed_role_id, denied_role_id])))
        await db_session.commit()
        e2e_client.delete(f"/api/files/editor?path={path}", headers=platform_admin.headers).raise_for_status()


async def test_addressed_delegated_tool_receives_thread_trigger(
    e2e_client,
    platform_admin,
    bob_user,
    org1,
    addressed_model,
    addressed_relay,
    db_session,
):
    """A delegated Teams tool receives only the verified trigger and sender authority."""
    headers = platform_admin.headers
    suffix = uuid4().hex[:8]
    workflow_name = f"thread_trigger_tool_{suffix}"
    workflow_path = f"fixtures/{workflow_name}.py"
    request_text = "Please confirm this Teams channel message is attached to the right ticket."
    address = {
        "subject": "teams.channel",
        "tenant_id": "entra-thread-trigger",
        "external_conversation_id": f"channel-{suffix}",
        "root_message_id": "root-thread-trigger",
    }
    root = None
    child = None
    conversation_id = None
    execution_id = None
    behavior_url = "/api/admin/ai/behavior"
    previous_mode = e2e_client.get(behavior_url, headers=headers).json()["agent_execution_mode"]

    try:
        tool = write_and_register(
            e2e_client,
            headers,
            workflow_path,
            f'''from bifrost import context, workflow

@workflow(name={workflow_name!r}, description="Read the addressed Teams trigger", is_tool=True)
async def {workflow_name}() -> dict:
    trigger = context.thread_trigger
    assert trigger is not None
    assert str(context.user_id) == {str(bob_user.user_id)!r}
    assert trigger.external_message_id == "thread-trigger-message"
    assert trigger.organization_id == {org1["id"]!r}
    assert trigger.address.model_dump(mode="json") == {address!r}
    return {{"verified": True}}
''',
            workflow_name,
            organization_id=org1["id"],
        )
        child_response = e2e_client.post(
            "/api/agents",
            headers=headers,
            json={
                "name": f"Teams Trigger Specialist {suffix}",
                "description": "Checks one Teams channel message.",
                "system_prompt": "Use the approved workflow tool for the request.",
                "channels": ["chat"],
                "access_level": "authenticated",
                "organization_id": org1["id"],
                "llm_profile_id": addressed_model,
                "tool_ids": [tool["id"]],
            },
        )
        assert child_response.status_code == 201, child_response.text
        child = child_response.json()
        root_response = e2e_client.post(
            "/api/agents",
            headers=headers,
            json={
                "name": f"Teams Trigger Coordinator {suffix}",
                "description": "Delegates verified Teams channel work.",
                "system_prompt": "Delegate the request to the approved specialist.",
                "channels": ["chat"],
                "access_level": "authenticated",
                "organization_id": org1["id"],
                "llm_profile_id": addressed_model,
                "delegated_agent_ids": [child["id"]],
            },
        )
        assert root_response.status_code == 201, root_response.text
        root = root_response.json()

        # Delegated mode presents the parent delegate and the child's exact
        # workflow tool directly to the local provider fixture.
        e2e_client.put(
            behavior_url, headers=headers, json={"agent_execution_mode": "delegated"},
        ).raise_for_status()
        submitted = execute_workflow_sync(
            e2e_client,
            headers,
            addressed_relay["intake_workflow_id"],
            org_id=org1["id"],
            input_data={
                "address": address,
                "external_message_id": "thread-trigger-message",
                "content": request_text,
                "verified_sender_id": str(bob_user.user_id),
                "agent_name": root["name"],
            },
        )
        assert submitted["status"] in {"Success", "Completed"}, submitted.get("error")
        receipt = submitted["result"]
        conversation_id = UUID(receipt["thread_id"])
        run_id = receipt["run_id"]

        def completed() -> dict | None:
            response = e2e_client.get(f"/api/agent-runs/{run_id}", headers=headers)
            assert response.is_success, response.text
            result = response.json()
            assert result["status"] not in {"failed", "cancelled", "timeout"}, result
            return result if result["status"] == "completed" else None

        assert poll_until(completed, max_wait=30, interval=0.2) is not None
        executions = list(await db_session.scalars(
            select(Execution)
            .where(Execution.workflow_id == UUID(tool["id"]))
            .order_by(Execution.created_at.desc())
        ))
        assert len(executions) == 1
        execution = executions[0]
        execution_id = execution.id
        assert execution.executed_by == bob_user.user_id
        assert execution.organization_id == UUID(org1["id"])
        assert execution.result == {"verified": True}
        delegated_run = await db_session.scalar(
            select(AgentRun).where(AgentRun.parent_run_id == UUID(run_id))
        )
        assert delegated_run is not None
        tool_steps = list(await db_session.scalars(
            select(AgentRunStep)
            .where(AgentRunStep.run_id == delegated_run.id, AgentRunStep.type == "tool_call")
            .order_by(AgentRunStep.step_number)
        ))
        assert [step.projected_content["tool_name"] for step in tool_steps] == [f"wf_{workflow_name}"]

        messages = list(await db_session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.sequence)
        ))
        assert [message.content for message in messages if message.role == MessageRole.USER] == [request_text]
        assert all(
            secret not in (message.content or "")
            for message in messages
            for secret in (
                "thread-trigger-message",
                org1["id"],
                address["tenant_id"],
                address["external_conversation_id"],
                address["root_message_id"],
            )
        )
    finally:
        e2e_client.put(
            behavior_url, headers=headers, json={"agent_execution_mode": previous_mode},
        ).raise_for_status()
        if execution_id is not None:
            await db_session.execute(delete(Execution).where(Execution.id == execution_id))
        if conversation_id is not None:
            await db_session.execute(delete(Conversation).where(Conversation.id == conversation_id))
        await db_session.commit()
        for agent in (root, child):
            if agent is not None:
                e2e_client.delete(f"/api/agents/{agent['id']}", headers=headers).raise_for_status()
        e2e_client.delete(f"/api/files/editor?path={workflow_path}", headers=headers).raise_for_status()


async def test_external_thread_continues_when_intake_workflow_changes(
    e2e_client, platform_admin, alice_user, org1, addressed_model, addressed_relay, db_session,
):
    """Authorized intake workflows share one verified external conversation."""
    from tests.e2e.conftest import execute_workflow_sync, poll_until

    headers = platform_admin.headers
    reply_workflow_id = addressed_relay["reply_workflow_id"]
    sources = addressed_relay["sources"]
    paths = []
    receipts = []

    def is_settled(run_id):
        result = e2e_client.get(f"/api/agent-runs/{run_id}", headers=headers)
        return result.is_success and result.json()["status"] in {"completed", "failed", "cancelled"}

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
            code = f"""from bifrost import agents, threads, workflow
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
    address = AgentConversationAddress(tenant_id="fixture-tenant",
        subject=subject, external_conversation_id="17")
    if action == "lookup":
        return (await agents.get_addressed_result(receipt_id)).model_dump(mode="json")
    message = await threads.append(
        address,
        external_message_id=message_id,
        content=content,
        author="Halo",
        organization_id="{org1['id']}",
        input_request_id=input_request_id,
    )
    receipt = await agents.enqueue(
        message_id=message.message_id,
        run_as="{alice_user.user_id}",
        reply_workflow_id=reply_workflow_id,
    )
    return {{**message.model_dump(mode="json"), **receipt.model_dump(mode="json")}}
"""
            path = f"fixtures/{name}.py"
            registered = write_and_register(e2e_client, headers, path, code, name, organization_id=org1["id"])
            paths.append(path)
            ids.append(registered["id"])
        first = run(ids[0], "1")
        assert run(ids[0], "1") == {**first, "duplicate": True}
        assert run(ids[0], "2")["thread_id"] == first["thread_id"]
        second = run(ids[1], "1")
        assert second == {**first, "duplicate": True}
        assert run(ids[1], "3")["thread_id"] == first["thread_id"]
        private = run(ids[0], "1", "staff")
        assert private["thread_id"] not in {first["thread_id"], second["thread_id"]}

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
        assert continued["thread_id"] == asked["thread_id"]
        for viewer in (alice_user, platform_admin):
            opened = e2e_client.get(f"/api/chat/conversations/{first['thread_id']}", headers=viewer.headers)
            assert opened.status_code == 404
    finally:
        # Finish queued runs before discarding the installed fixtures.
        for run_id in {entry["run_id"] for entry in receipts if entry.get("run_id")}:
            assert poll_until(partial(is_settled, run_id), max_wait=30, interval=0.2)
        for path in paths:
            e2e_client.delete(f"/api/files/editor?path={path}", headers=headers).raise_for_status()


@pytest_asyncio.fixture
async def interactive_memory(e2e_client, platform_admin, addressed_model):
    headers = platform_admin.headers
    settings_path = "/api/admin/memory/settings"
    embeddings_path = "/api/admin/llm/embedding-config"
    profiles = e2e_client.get("/api/admin/ai/profiles", headers=headers)
    profiles.raise_for_status()
    profile = next(item for item in profiles.json() if item["id"] == addressed_model)
    e2e_client.post(embeddings_path, headers=headers, json={
        "connection_id": profile["connection_id"], "model": "fixture-embedding",
    }).raise_for_status()
    e2e_client.put(settings_path, headers=headers, json={"enabled": True}).raise_for_status()
    try:
        yield
    finally:
        e2e_client.delete(embeddings_path, headers=headers).raise_for_status()
        e2e_client.put(settings_path, headers=headers, json={"enabled": False}).raise_for_status()


async def test_owner_chat_can_save_personal_memory(
    e2e_client, platform_admin, alice_user, db_session, interactive_memory,
):
    """The real Chat Worker uses its durable owner audience to save via a native tool."""
    headers = platform_admin.headers
    user_headers = alice_user.headers
    conversation_id = None
    memory_id = None

    try:
        conversation = e2e_client.post("/api/chat/conversations", headers=user_headers, json={"channel": "chat"})
        conversation.raise_for_status()
        conversation_id = conversation.json()["id"]
        result = e2e_client.post(
            f"/api/chat/conversations/{conversation_id}/messages", headers=user_headers,
            json={"message": "[fixture:remember] Remember my personal briefing preference."},
        )
        result.raise_for_status()
        entries = e2e_client.get("/api/memory", headers=user_headers).json()["entries"]
        saved = next(entry for entry in entries if entry["content"] == "My briefing starts with open appointments.")
        memory_id = saved["id"]
        assert e2e_client.get(f"/api/chat/conversations/{conversation_id}/messages", headers=headers).status_code == 404
    finally:
        if memory_id is not None:
            e2e_client.delete(f"/api/memory/{memory_id}", headers=user_headers).raise_for_status()
        if conversation_id is not None:
            await db_session.execute(delete(Conversation).where(Conversation.id == UUID(conversation_id)))
            await db_session.commit()


async def test_private_teams_memory_uses_verified_sender(
    e2e_client, platform_admin, alice_user, bob_user, org1, db_session, interactive_memory, addressed_relay,
):
    """The same connector and author can save in a DM but never in a channel."""
    headers = platform_admin.headers
    threads = []
    memory_ids = []

    def submit(subject, user, external_id):
        job = execute_workflow_sync(
            e2e_client, headers, addressed_relay["intake_workflow_id"], org_id=org1["id"],
            input_data={
                "address": {
                    "subject": subject, "tenant_id": "entra-tenant-b", "external_conversation_id": "4488",
                    **({"root_message_id": "root-1"} if subject == "teams.channel" else {}),
                },
                "external_message_id": external_id,
                "verified_sender_id": str(user.user_id),
                "content": "[fixture:remember] Remember my personal briefing preference.",
                "reply_workflow_id": addressed_relay["reply_workflow_id"],
            },
        )
        assert job["status"] in {"Success", "Completed"}, job.get("error")
        return job["result"]

    try:
        for subject in ("teams.channel", "teams.dm"):
            receipt = submit(subject, alice_user, "42")
            threads.append(UUID(receipt["thread_id"]))
            _wait_for_delivery(
                e2e_client, headers, addressed_relay["sources"]["agents.reply"],
                lambda event: event["data"]["receipt_id"] == receipt["receipt_id"],
            )
            entries = e2e_client.get("/api/memory", headers=alice_user.headers).json()["entries"]
            memory_ids.extend(item["id"] for item in entries if item["content"] == "My briefing starts with open appointments.")
            assert len(memory_ids) == int(subject == "teams.dm")
        run_path = f"/api/agent-runs/{receipt['run_id']}"
        assert e2e_client.get(run_path, headers=headers).status_code == 404
        assert e2e_client.get(run_path, headers=bob_user.headers).status_code == 404
        assert submit("teams.dm", bob_user, "43")["status_code"] == 409
    finally:
        for memory_id in memory_ids:
            e2e_client.delete(f"/api/memory/{memory_id}", headers=alice_user.headers).raise_for_status()
        await db_session.execute(delete(Conversation).where(Conversation.id.in_(threads)))
        await db_session.commit()


async def test_private_sdk_thread_stays_private_after_opt_out(
    e2e_client, alice_user, bob_user, org1, db_session, interactive_memory,
):
    headers = alice_user.headers
    message = e2e_client.post("/api/threads/append", headers=headers, json={
        "address": {"subject": "personal", "tenant_id": "fixture", "external_conversation_id": str(uuid4())},
        "organization_id": org1["id"], "external_message_id": "1",
        "content": "[fixture:remember] Remember my personal briefing preference.",
    })
    message.raise_for_status()
    thread_id = message.json()["thread_id"]
    try:
        response = e2e_client.post("/api/agent-runs/enqueue", headers=headers, json={
            "message_id": message.json()["message_id"],
        })
        response.raise_for_status()
        run_id = response.json()["run_id"]

        def completed():
            run = e2e_client.get(f"/api/agent-runs/{run_id}", headers=headers)
            run.raise_for_status()
            return run.json()["status"] == "completed"

        assert poll_until(completed, max_wait=30, interval=0.2)
        entries = e2e_client.get("/api/memory", headers=headers).json()["entries"]
        saved = next(entry for entry in entries if entry["content"] == "My briefing starts with open appointments.")
        e2e_client.delete(f"/api/memory/{saved['id']}", headers=headers).raise_for_status()
        e2e_client.put("/api/memory/settings", headers=headers, json={"enabled": False}).raise_for_status()
        shared = e2e_client.post(
            f"/api/threads/{thread_id}/share", headers=headers, json={"user_ids": [str(bob_user.user_id)]},
        )
        assert shared.status_code == 409, shared.text
        assert e2e_client.get(f"/api/threads/{thread_id}", headers=bob_user.headers).status_code == 404
    finally:
        e2e_client.put("/api/memory/settings", headers=headers, json={"enabled": True}).raise_for_status()
        await db_session.execute(delete(Conversation).where(Conversation.id == UUID(thread_id)))
        await db_session.commit()


async def test_agent_creates_knowledge_in_selected_destination(
    e2e_client, platform_admin, db_session, interactive_memory,
):
    """Exercise the real agent tool bridge and organization-scoped document store."""
    from src.models.orm.knowledge import KnowledgeStore

    headers = platform_admin.headers
    namespace = "fixture-ticketing-standards"
    agent = e2e_client.post("/api/agents", headers=headers, json={
        "name": f"Knowledge writer {uuid4().hex[:8]}",
        "description": "Test a scoped ticketing knowledge destination",
        "system_prompt": "Document verified fixes.",
        "access_level": "authenticated",
        "system_tools": ["create_knowledge"],
        "knowledge_sources": ["fixture-company-standards"],
        "knowledge_write_destinations": [namespace],
        "allow_knowledge_namespace_creation": True,
    })
    agent.raise_for_status()
    agent_id = agent.json()["id"]
    conversation_id = None
    try:
        assert agent.json()["knowledge_write_destinations"] == [namespace]
        conversation = e2e_client.post("/api/chat/conversations", headers=headers, json={
            "channel": "chat", "agent_id": agent_id,
        })
        conversation.raise_for_status()
        conversation_id = conversation.json()["id"]
        response = e2e_client.post(
            f"/api/chat/conversations/{conversation_id}/messages", headers=headers,
            json={"message": "[fixture:knowledge] Document the verified fix."},
        )
        response.raise_for_status()
        doc = await db_session.scalar(select(KnowledgeStore).where(KnowledgeStore.namespace == namespace))
        assert doc is not None, response.text
        assert doc.key == "disk-replacement"
        assert doc.doc_metadata["source"] == "fixture-ticket-42"
        assert doc.created_by == platform_admin.user_id
    finally:
        await db_session.execute(delete(KnowledgeStore).where(KnowledgeStore.namespace == namespace))
        if conversation_id is not None:
            await db_session.execute(delete(Conversation).where(Conversation.id == UUID(conversation_id)))
        await db_session.commit()
        e2e_client.delete(f"/api/agents/{agent_id}", headers=headers).raise_for_status()
