"""Preserve legacy addressed rows while all new turns use threads and message IDs."""

from datetime import datetime, timezone
import hashlib
import json
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from src.models.enums import ADDRESSED_CHANNEL
from src.models.orm import Conversation
from src.models.orm.agent_intake import AgentConversationAddress, AgentIntakeReceipt
from tests.e2e.conftest import poll_until


def legacy_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def append(e2e_client, headers, payload, *, code=201):
    response = e2e_client.post("/api/threads/append", headers=headers, json=payload)
    assert response.status_code == code, response.text
    return response.json()


def enqueue(e2e_client, headers, message_id, *, code=202, **kwargs):
    response = e2e_client.post(
        "/api/agent-runs/enqueue",
        headers=headers,
        json={"message_id": message_id, **kwargs},
    )
    assert response.status_code == code, response.text
    return response.json()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_unbound_legacy_receipts_are_readable_but_never_replayed(
    db_session, e2e_client, platform_admin, alice_user, org1,
):
    """A pre-cutover receipt has no message ID, so replay must fail safely."""
    owner = platform_admin.user_id
    author = alice_user.user_id
    org_id = UUID(org1["id"])
    payload = {
        "address": {
            "subject": "ticket.public",
            "tenant_id": "fixture-instance",
            "external_conversation_id": str(uuid4()),
            "root_message_id": None,
        },
        "organization_id": str(org_id),
        "external_message_id": "first-note",
        "content": "Existing customer note",
        "author": "Halo",
    }
    address = {**payload["address"], "connection_id": "fixture-halo"}
    conversations = []

    async def historical_thread(connection="fixture-halo"):
        stored_address = {**address, "connection_id": connection}
        key = legacy_digest([str(owner), str(uuid4()), str(org_id), stored_address])
        thread = Conversation(id=uuid4(), user_id=owner, channel=ADDRESSED_CHANNEL)
        conversations.append(thread.id)
        db_session.add(thread)
        await db_session.flush()
        db_session.add(AgentConversationAddress(
            key=key,
            owner_id=owner,
            organization_id=org_id,
            address=stored_address,
            conversation_id=thread.id,
        ))
        await db_session.flush()
        return key

    try:
        other = await historical_thread()
        db_session.add(AgentIntakeReceipt(
            id=uuid4(), address_key=other, author_id=author,
            external_message_id="first-note", sequence=1,
            fingerprint=legacy_digest({**payload, "content": "Earlier version"}),
            respondent_id=author,
        ))
        key = await historical_thread()
        receipt_id = uuid4()
        db_session.add(AgentIntakeReceipt(
            id=receipt_id, address_key=key, author_id=author,
            external_message_id="first-note", sequence=1,
            fingerprint=legacy_digest(payload), respondent_id=author,
            reply="Public reply already delivered",
        ))
        await db_session.commit()

        append(e2e_client, platform_admin.headers, payload, code=409)
        append(e2e_client, platform_admin.headers, {**payload, "content": "Different again"}, code=409)

        saved = await db_session.get_one(AgentIntakeReceipt, receipt_id)
        assert saved.address_key == key
        assert saved.message_id is None
        assert saved.reply == "Public reply already delivered"
        result_url = f"/api/agent-runs/receipts/{receipt_id}"
        result = e2e_client.get(result_url, headers=platform_admin.headers)
        assert result.status_code == 200, result.text
        assert result.json()["address"] == payload["address"]

        await historical_thread("different-old-connection")
        await db_session.commit()
        append(e2e_client, platform_admin.headers, {**payload, "external_message_id": "new-note"}, code=409)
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
    """An answer appends once and resumes only the thread named by its receipt."""
    owner = platform_admin.user_id
    org_id = UUID(org1["id"])
    payload = {
        "address": {
            "subject": "ticket.private",
            "tenant_id": "fixture-instance",
            "external_conversation_id": str(uuid4()),
            "root_message_id": None,
        },
        "organization_id": str(org_id),
        "author": "Halo",
    }
    threads = []

    async def old_address(day):
        stored_address = {**payload["address"], "connection_id": "fixture-halo"}
        thread = Conversation(
            id=uuid4(), user_id=owner, channel=ADDRESSED_CHANNEL,
            created_at=datetime(2026, 1, day, tzinfo=timezone.utc),
        )
        threads.append(thread.id)
        db_session.add(thread)
        await db_session.flush()
        db_session.add(AgentConversationAddress(
            key=legacy_digest([str(owner), str(uuid4()), str(org_id), stored_address]),
            owner_id=owner,
            organization_id=org_id,
            address=stored_address,
            conversation_id=thread.id,
        ))
        await db_session.commit()

    def addressed_result(receipt_id):
        def check():
            result = e2e_client.get(f"/api/agent-runs/receipts/{receipt_id}", headers=platform_admin.headers)
            if result.status_code == 409:
                return None
            result.raise_for_status()
            return result.json()
        return poll_until(check, max_wait=30, interval=0.2)

    def completed(run_id):
        def check():
            result = e2e_client.get(f"/api/agent-runs/{run_id}", headers=platform_admin.headers)
            if not result.is_success:
                return None
            body = result.json()
            assert body["status"] not in {"failed", "cancelled"}, body
            return body if body["status"] == "completed" else None
        return poll_until(check, max_wait=30, interval=0.2)

    try:
        await old_address(2)
        first_message = append(e2e_client, platform_admin.headers, {
            **payload,
            "external_message_id": "first",
            "content": "[fixture:ask] Obtain the synthetic confirmation code.",
        })
        assert first_message["thread_id"] == str(threads[0])
        first = enqueue(
            e2e_client,
            platform_admin.headers,
            first_message["message_id"],
            run_as=str(alice_user.user_id),
            respondent_user_id=str(bob_user.user_id),
        )
        question = addressed_result(first["receipt_id"])
        assert question and question["respondent_user_id"] == str(bob_user.user_id)

        await old_address(1)
        fresh_message = append(e2e_client, platform_admin.headers, {
            **payload, "external_message_id": "fresh", "content": "Hello",
        })
        assert fresh_message["thread_id"] == str(threads[1])
        fresh = enqueue(
            e2e_client, platform_admin.headers, fresh_message["message_id"], run_as=str(alice_user.user_id),
        )
        assert completed(fresh["run_id"])

        answer_message = append(e2e_client, bob_user.headers, {
            **payload,
            "external_message_id": "answer",
            "content": "ABC",
            "input_request_id": question["input_request_id"],
        })
        assert answer_message["thread_id"] == str(threads[0])
        original = enqueue(e2e_client, bob_user.headers, answer_message["message_id"])
        replayed_message = append(e2e_client, bob_user.headers, {
            **payload,
            "external_message_id": "answer",
            "content": "ABC",
            "input_request_id": question["input_request_id"],
        })
        assert replayed_message == {**answer_message, "duplicate": True}
        replay = enqueue(e2e_client, bob_user.headers, replayed_message["message_id"])
        assert replay == original
        assert completed(original["run_id"])
    finally:
        await db_session.execute(delete(Conversation).where(Conversation.id.in_(threads)))
        await db_session.commit()
