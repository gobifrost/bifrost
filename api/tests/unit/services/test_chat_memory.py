"""Memory admission uses durable audience facts and current scope authority."""

from uuid import uuid4

import pytest

from src.models.enums import ADDRESSED_CHANNEL, ADDRESSED_TRIGGER
from src.models.orm import AgentRun, Conversation, Organization, User
from src.models.orm.users import Role, RolePermission, UserRole, UserRoleBoundary
from src.services.authorization.enforce import load_caller
from src.services.authorization.runtime_auth import load_runtime_principal
from src.services.chat_memory import chat_memory_tools, execute_chat_memory_tool
from src.services.memory import MemoryService
from src.services.memory_access import (
    PRIVATE_CHAT_MEMORY,
    MemoryAccessDenied,
    require_memory_organization,
)
from tests.unit.services.test_memory import _FakeEmbedder


@pytest.mark.parametrize(
    "channel,trigger,separate_actor,eligible",
    [
        ("chat", "chat", False, True),
        (ADDRESSED_CHANNEL, ADDRESSED_TRIGGER, False, False),
        (ADDRESSED_CHANNEL, ADDRESSED_TRIGGER, True, False),
        ("specialist", "specialist_thread", False, False),
        ("chat", "chat", True, False),
    ],
)
async def test_only_private_owner_turns_can_read_or_write(
    db_session,
    monkeypatch,
    channel,
    trigger,
    separate_actor,
    eligible,
):
    org = Organization(name="Memory scope", created_by="fixture")
    db_session.add(org)
    await db_session.flush()
    user_id, customer_id = uuid4(), uuid4()
    db_session.add_all(
        [
            User(
                id=user_id,
                organization_id=org.id,
                email="operator@example.test",
                name="Operator",
                hashed_password="fixture",
                is_active=True,
            ),
            User(
                id=customer_id,
                organization_id=org.id,
                email="customer@example.test",
                name="Customer",
                hashed_password="fixture",
                is_active=True,
                is_external=True,
            ),
        ]
    )
    await db_session.flush()
    conversation = Conversation(user_id=user_id, channel=channel)
    db_session.add(conversation)
    await db_session.flush()
    actor_id = customer_id if separate_actor else user_id
    run = AgentRun(
        org_id=org.id,
        conversation_id=conversation.id,
        status="running",
        trigger_type=trigger,
        run_user_id=user_id,
        caller_user_id=str(user_id),
        acting_user_id=actor_id,
        run_as_user_id=actor_id if separate_actor else None,
        input={PRIVATE_CHAT_MEMORY: True},
    )
    db_session.add(run)
    await db_session.flush()
    principal = await load_runtime_principal(
        db_session, {"credential_kind": "agent_run", "sub": str(run.id)}
    )
    assert principal is not None
    caller = await load_caller(db_session, principal)

    async def fake_embedding_client(_session):
        return _FakeEmbedder()

    monkeypatch.setattr(
        "src.services.memory.get_embedding_client", fake_embedding_client
    )
    personal = MemoryService(db_session, user_id=user_id, organization_id=org.id)
    await personal.set_platform_enabled(True, updated_by="fixture")
    entry = await personal.save("Personal Acme preference", {})

    tools = await chat_memory_tools(db_session, caller, conversation.id)
    if eligible:
        assert await chat_memory_tools(db_session, caller, uuid4()) == []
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
            {"query": "Acme"},
        )
        assert result.model_dump()["results"][0]["id"] == entry.id
        other_org = Organization(
            name="Other reachable organization", created_by="fixture"
        )
        writer = Role(
            name=f"Memory editor {uuid4()}",
            description="Scoped test role",
            created_by="fixture",
        )
        db_session.add_all([other_org, writer])
        await db_session.flush()
        db_session.add_all(
            [
                UserRole(user_id=user_id, role_id=writer.id, assigned_by="fixture"),
                RolePermission(role_id=writer.id, permission="memory.readwrite"),
                RolePermission(role_id=writer.id, permission="memory.read"),
            ]
        )
        await db_session.flush()
        db_session.add_all(
            [
                UserRoleBoundary(
                    user_id=user_id,
                    role_id=writer.id,
                    kind="organization",
                    organization_id=target,
                )
                for target in (org.id, other_org.id)
            ]
        )
        await db_session.flush()
        replacement = await load_runtime_principal(
            db_session, {"credential_kind": "agent_run", "sub": str(run.id)}
        )
        assert replacement is not None
        updated_caller = await load_caller(db_session, replacement)
        require_memory_organization(updated_caller, other_org.id, run=None)
        shared_payload = {
            "organization_id": str(other_org.id),
            "subject": "contact:42",
            "content": "Shared",
        }
        with pytest.raises(MemoryAccessDenied, match="active organization"):
            await execute_chat_memory_tool(
                db_session,
                updated_caller,
                conversation.id,
                "save_shared_memory",
                shared_payload,
            )
        shared_payload["organization_id"] = str(org.id)
        shared = await execute_chat_memory_tool(
            db_session,
            updated_caller,
            conversation.id,
            "save_shared_memory",
            shared_payload,
        )
        assert shared.model_dump()["metadata"]["provenance"]["created"] == {
            "surface": "chat",
            "run_id": str(run.id),
            "user_id": str(user_id),
        }
        await personal.set_user_enabled(False)
        assert await chat_memory_tools(db_session, caller, conversation.id) == []
    else:
        assert tools == []
        for name, arguments in [
            ("search_personal_memory", {"query": "Acme"}),
            ("save_personal_memory", {"content": "Replace the preference"}),
            (
                "search_shared_memory",
                {
                    "query": "Acme",
                    "subject": "contact:42",
                    "organization_id": str(org.id),
                },
            ),
            (
                "save_shared_memory",
                {
                    "content": "Shared",
                    "subject": "contact:42",
                    "organization_id": str(org.id),
                },
            ),
        ]:
            with pytest.raises(MemoryAccessDenied, match="private audience"):
                await execute_chat_memory_tool(
                    db_session, caller, conversation.id, name, arguments
                )
    assert [saved.id for saved in await personal.list_entries()] == [entry.id]
