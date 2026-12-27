"""The verified action follows its executing run through live delegation only."""
from uuid import UUID, uuid4

import pytest

from src.models.enums import ADDRESSED_CHANNEL, ADDRESSED_TRIGGER, MessageRole
from src.models.orm import AgentRun, Conversation, Message
from src.models.orm.agent_intake import AgentConversationAddress, AgentIntakeReceipt
from src.services.agent_intake_address import workflow_thread_trigger
from src.services.authorization.enforce import load_caller
from src.services.authorization.runtime_auth import load_runtime_principal


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_tool_resolves_its_own_activity_among_overlapping_runs(
    db_session, alice_user, bob_user, org1, org2,
):
    db = db_session
    org = UUID(org1["id"])
    conversation = Conversation(id=uuid4(), user_id=alice_user.user_id, channel=ADDRESSED_CHANNEL)
    db.add(conversation)
    await db.flush()
    address = AgentConversationAddress(
        key=uuid4().hex, owner_id=alice_user.user_id, conversation_id=conversation.id,
        organization_id=org, address={"tenant_id": "tenant", "subject": "teams.channel",
                                     "external_conversation_id": "channel", "root_message_id": "root"},
    )
    db.add(address)
    await db.flush()

    async def run(actor, parent=None):
        row = AgentRun(
            id=uuid4(), status="running", trigger_type="delegation" if parent else ADDRESSED_TRIGGER,
            trigger_source=None if parent else "thread.chat",
            acting_user_id=actor, run_user_id=actor, org_id=org, conversation_id=conversation.id,
            parent_run_id=parent.id if parent else None,
        )
        db.add(row)
        await db.flush()
        return row

    async def tool_caller(row):
        principal = await load_runtime_principal(db, {"credential_kind": "agent_run", "sub": str(row.id)})
        assert principal is not None
        return await load_caller(db, principal)

    roots = []
    for sequence, actor in enumerate((alice_user.user_id, bob_user.user_id), start=1):
        root = await run(actor)
        roots.append(root)
        msg = Message(id=uuid4(), role=MessageRole.USER, content="same text", sequence=sequence,
                      conversation_id=conversation.id)
        db.add(msg)
        await db.flush()
        db.add(AgentIntakeReceipt(
            id=uuid4(), address_key=address.key, author_id=actor, sequence=sequence,
            external_message_id=f"activity-{sequence}", fingerprint=uuid4().hex,
            run_id=root.id, message_id=msg.id,
        ))
    await db.flush()

    alice_root, bob_root = roots
    alice_child = await run(alice_user.user_id, alice_root)
    caller = await tool_caller(await run(alice_user.user_id, alice_child))
    trigger = await workflow_thread_trigger(db, caller, org)
    assert trigger is not None and trigger.external_message_id == "activity-1"
    assert trigger.address.root_message_id == "root"
    assert trigger.organization_id == str(org)
    bob_trigger = await workflow_thread_trigger(db, await tool_caller(bob_root), org)
    assert bob_trigger is not None and bob_trigger.external_message_id == "activity-2"

    assert await workflow_thread_trigger(db, caller, UUID(org2["id"])) is None
    wrong_actor = await tool_caller(await run(bob_user.user_id, alice_root))
    assert await workflow_thread_trigger(db, wrong_actor, org) is None
    alice_child.trigger_type = "specialist_thread"
    await db.flush()
    assert await workflow_thread_trigger(db, caller, org) is None
    alice_child.trigger_type = "delegation"
    alice_root.status = "completed"
    await db.flush()
    assert await workflow_thread_trigger(db, caller, org) is None
