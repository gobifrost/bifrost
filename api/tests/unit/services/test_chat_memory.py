"""Private Chat memory is available only to an attested interactive person."""

from uuid import uuid4

import pytest

from src.models.enums import ADDRESSED_CHANNEL, ADDRESSED_TRIGGER
from src.models.orm import AgentRun, Conversation, Organization, User
from src.models.orm.agent_intake import AgentConversationAddress, AgentIntakeReceipt
from src.services.authorization.enforce import load_caller
from src.services.authorization.runtime_auth import load_runtime_principal
from src.services.chat_memory import chat_memory_tools, execute_chat_memory_tool
from src.services.memory import MemoryService
from src.services.memory_access import PRIVATE_CHAT_MEMORY, MemoryAccessDenied
from tests.unit.services.test_memory import _FakeEmbedder


async def _person(db_session, organization_id, email: str) -> User:
    person = User(
        id=uuid4(),
        organization_id=organization_id,
        email=email,
        name=email,
        hashed_password="fixture",
        is_active=True,
        is_verified=True,
    )
    db_session.add(person)
    await db_session.flush()
    return person


async def _runtime_caller(db_session, run: AgentRun):
    principal = await load_runtime_principal(
        db_session, {"credential_kind": "agent_run", "sub": str(run.id)}
    )
    assert principal is not None
    return await load_caller(db_session, principal)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "subject,continuation,teams_self,eligible",
    [
        ("teams.dm", False, False, True),
        ("teams.dm", False, True, True),
        ("personal", False, False, True),
        ("teams.channel", False, False, False),
        ("teams.dm", True, False, False),
    ],
)
async def test_teams_memory_requires_one_authoritative_personal_turn(
    db_session,
    monkeypatch,
    subject,
    continuation,
    teams_self,
    eligible,
):
    """A channel or resumed turn never receives private-memory tools."""
    organization = Organization(name=f"Memory {uuid4()}", created_by="fixture")
    db_session.add(organization)
    await db_session.flush()
    owner = await _person(db_session, organization.id, "owner@example.test")
    connector_owner = await _person(db_session, organization.id, "connector@example.test")
    direct_sdk = subject == "personal"
    conversation = Conversation(
        id=uuid4(),
        user_id=owner.id if direct_sdk or teams_self else connector_owner.id,
        channel=ADDRESSED_CHANNEL,
        is_active=True,
    )
    db_session.add(conversation)
    await db_session.flush()
    address = AgentConversationAddress(
        key=uuid4().hex,
        conversation_id=conversation.id,
        owner_id=owner.id if direct_sdk or teams_self else connector_owner.id,
        organization_id=organization.id,
        address={
            "subject": subject,
            "tenant_id": "tenant",
            "external_conversation_id": "conversation",
        },
        private_memory_user_id=owner.id,
    )
    db_session.add(address)
    run = AgentRun(
        id=uuid4(),
        org_id=organization.id,
        conversation_id=conversation.id,
        status="running",
        trigger_type=ADDRESSED_TRIGGER,
        run_user_id=owner.id,
        caller_user_id=str(owner.id if direct_sdk or teams_self else connector_owner.id),
        acting_user_id=owner.id,
        run_as_user_id=None if direct_sdk or teams_self else owner.id,
        trigger_source="thread.chat",
        input={
            PRIVATE_CHAT_MEMORY: True,
            **({"input_request_id": str(uuid4())} if continuation else {}),
        },
    )
    db_session.add(run)
    await db_session.flush()
    receipt = AgentIntakeReceipt(
        id=uuid4(),
        address_key=address.key,
        sequence=1,
        external_message_id="message-1",
        author_id=owner.id,
        respondent_id=owner.id,
        fingerprint=uuid4().hex,
        run_id=run.id,
    )
    db_session.add(receipt)
    await db_session.flush()

    async def fake_embedding_client(_session):
        return _FakeEmbedder()

    monkeypatch.setattr("src.services.memory.get_embedding_client", fake_embedding_client)
    service = MemoryService(db_session, user_id=owner.id, organization_id=organization.id)
    await service.set_platform_enabled(True, updated_by="fixture")
    entry = await service.save("Remember this owner preference", {})
    caller = await _runtime_caller(db_session, run)

    tools = await chat_memory_tools(db_session, caller, conversation.id)
    if eligible:
        assert {tool.name for tool in tools} == {
            "search_personal_memory",
            "save_personal_memory",
            "remove_personal_memory",
        }
        result = await execute_chat_memory_tool(
            db_session,
            caller,
            conversation.id,
            "search_personal_memory",
            {"query": "owner preference"},
        )
        assert result.results[0].id == entry.id
    else:
        assert tools == []
        with pytest.raises(MemoryAccessDenied, match="private audience"):
            await execute_chat_memory_tool(
                db_session,
                caller,
                conversation.id,
                "search_personal_memory",
                {"query": "owner preference"},
            )
