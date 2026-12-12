"""Exercise unmodified historical conversation and receipt rows on the real receive route."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
from threading import Barrier
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from bifrost.models import AgentReceiveRequest
from src.models.enums import ADDRESSED_CHANNEL
from src.models.orm import Conversation
from src.models.orm.agent_intake import AgentConversationAddress, AgentIntakeReceipt


def legacy_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_existing_workflow_scoped_rows_replay_across_forks(
    db_session, e2e_client, platform_admin, alice_user, org1,
):
    owner = platform_admin.user_id
    author = alice_user.user_id
    org_id = UUID(org1["id"])
    request = AgentReceiveRequest.model_validate({
        "address": {"subject": "ticket.public",
                    "tenant_id": "fixture-instance", "external_conversation_id": str(uuid4())},
        "organization_id": str(org_id), "external_message_id": "first-note",
        "author_user_id": str(author), "content": "Existing customer note",
    })
    # The stored receipt predates start_run, even on clients now defaulting it to true.
    payload = request.model_dump(mode="json", exclude={"start_run"})
    address = {**payload["address"], "connection_id": "fixture-halo"}
    conversations = []

    async def historical_thread(connection="fixture-halo"):
        # A deleted intake workflow leaves a null FK and its original digest.
        stored_address = {**address, "connection_id": connection}
        key = legacy_digest([str(owner), str(uuid4()), str(org_id), stored_address])
        thread = Conversation(id=uuid4(), user_id=owner, channel=ADDRESSED_CHANNEL)
        conversations.append(thread.id)
        db_session.add(thread)
        await db_session.flush()
        db_session.add(AgentConversationAddress(key=key, owner_id=owner, organization_id=org_id,
                                              address=stored_address, conversation_id=thread.id))
        await db_session.flush()
        return key

    try:
        other = await historical_thread()
        db_session.add(AgentIntakeReceipt(id=uuid4(), address_key=other, author_id=author,
                                         external_message_id="first-note", sequence=1,
                                         fingerprint=legacy_digest({**payload, "content": "Earlier version"}),
                                         respondent_id=author))
        key = await historical_thread()
        receipt_id = uuid4()
        db_session.add(AgentIntakeReceipt(id=receipt_id, address_key=key, author_id=author,
                                         external_message_id="first-note", sequence=1,
                                         fingerprint=legacy_digest({**payload, "address": address}), respondent_id=author,
                                         reply="Public reply already delivered"))
        await db_session.commit()
        replay = e2e_client.post("/api/agent-runs/receive", headers=platform_admin.headers, json=payload)
        assert replay.status_code == 202, replay.text
        assert replay.json() == {"receipt_id": str(receipt_id), "conversation_id": str(conversations[1]),
                                 "duplicate": True, "run_id": None}
        changed = e2e_client.post("/api/agent-runs/receive", headers=platform_admin.headers,
                                  json={**payload, "content": "Different again"})
        assert changed.status_code == 409, changed.text
        saved = await db_session.get_one(AgentIntakeReceipt, receipt_id)
        assert saved.address_key == key
        assert saved.reply == "Public reply already delivered"
        result_url = f"/api/agent-runs/receipts/{receipt_id}"
        result = e2e_client.get(result_url, headers=platform_admin.headers)
        assert result.status_code == 200, result.text
        assert result.json()["address"] == payload["address"]
        await historical_thread("different-old-connection")
        await db_session.commit()
        ambiguous = e2e_client.post("/api/agent-runs/receive", headers=platform_admin.headers,
                                    json={**payload, "external_message_id": "new-note"})
        assert ambiguous.status_code == 409, ambiguous.text
        ambiguous_result = e2e_client.get(result_url, headers=platform_admin.headers)
        assert ambiguous_result.status_code == 409, ambiguous_result.text
    finally:
        await db_session.execute(delete(Conversation).where(Conversation.id.in_(conversations)))
        await db_session.commit()


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.usefixtures("addressed_model")
async def test_pending_question_keeps_its_original_thread_despite_historical_fork(
    db_session, e2e_client, platform_admin, alice_user, bob_user, org1,
):
    """A captured request ID still selects its original history during reconciliation."""
    from tests.e2e.conftest import poll_until

    owner = platform_admin.user_id
    org_id = UUID(org1["id"])
    request = AgentReceiveRequest.model_validate({
        "address": {"subject": "ticket.private",
                    "tenant_id": "fixture-instance", "external_conversation_id": str(uuid4())},
        "organization_id": str(org_id), "external_message_id": "first",
        "author_user_id": str(alice_user.user_id), "respondent_user_id": str(bob_user.user_id),
        "content": "[fixture:ask] Obtain the synthetic confirmation code.",
    })
    payload = request.model_dump(mode="json")
    threads = []

    async def old_address(day):
        stored_address = {**payload["address"], "connection_id": "fixture-halo"}
        thread = Conversation(id=uuid4(), user_id=owner, channel=ADDRESSED_CHANNEL,
                              created_at=datetime(2026, 1, day, tzinfo=timezone.utc))
        threads.append(thread.id)
        db_session.add(thread)
        await db_session.flush()
        db_session.add(AgentConversationAddress(
            key=legacy_digest([str(owner), str(uuid4()), str(org_id), stored_address]),
            owner_id=owner, organization_id=org_id, address=stored_address, conversation_id=thread.id,
        ))
        await db_session.commit()

    def committed(receipt_id):
        def check():
            result = e2e_client.get(f"/api/agent-runs/receipts/{receipt_id}", headers=platform_admin.headers)
            if result.status_code == 409:
                return None
            result.raise_for_status()
            return result.json()
        return poll_until(check, max_wait=30, interval=0.2)

    try:
        await old_address(2)
        first = e2e_client.post("/api/agent-runs/receive", headers=platform_admin.headers, json=payload)
        assert first.status_code == 202, first.text
        assert first.json()["conversation_id"] == str(threads[0])
        question = committed(first.json()["receipt_id"])
        assert question and question["respondent_user_id"] == str(bob_user.user_id)
        await old_address(1)
        fresh = e2e_client.post("/api/agent-runs/receive", headers=platform_admin.headers,
                                json={**payload, "external_message_id": "fresh", "content": "Hello"})
        assert fresh.status_code == 202, fresh.text
        assert fresh.json()["conversation_id"] == str(threads[1])
        assert committed(fresh.json()["receipt_id"])["reply"] == "ok"
        answer = {**payload, "external_message_id": "answer", "author_user_id": str(bob_user.user_id),
                  "respondent_user_id": None, "content": "ABC", "input_request_id": question["input_request_id"]}
        ready = Barrier(2)

        def submit(headers):
            ready.wait(timeout=5)
            response = e2e_client.post("/api/agent-runs/receive", headers=headers, json=answer)
            assert response.status_code == 202, response.text
            return response.json()

        with ThreadPoolExecutor(max_workers=2) as senders:
            results = list(senders.map(submit, (bob_user.headers, platform_admin.headers)))
        original, replay = sorted(results, key=lambda entry: entry["duplicate"])
        assert original["duplicate"] is False
        assert replay == {**original, "duplicate": True}
        assert original["conversation_id"] == str(threads[0])
        assert committed(original["receipt_id"])["reply"] == "ok"
    finally:
        await db_session.execute(delete(Conversation).where(Conversation.id.in_(threads)))
        await db_session.commit()
