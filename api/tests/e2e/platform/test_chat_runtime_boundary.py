"""Real dispatch-process coverage for one durable chat completion."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select

from src.jobs.schedulers.chat_routines import stage_due_turn
from src.models.orm.chat_routines import ChatRoutine
from src.models.orm.agent_runs import AgentRun
from src.models.orm.agents import Agent, Conversation
from src.models.orm.ai_models import (
    AIModelAssignment,
    AIModelProfile,
    AIProviderConnection,
)
from src.models.orm.ai_usage import AIUsage
from src.models.orm.work_dispatches import WorkDispatch
from src.models.orm.executions import Execution
from tests.e2e.conftest import poll_until, write_and_register
from tests.e2e.fixtures.personal_integration import create_personal_integration


pytestmark = pytest.mark.e2e


async def _force_chat_completions(async_session_factory, profile_id: UUID) -> None:
    async with async_session_factory() as session:
        profile = await session.get(AIModelProfile, profile_id)
        assert profile is not None
        profile.openai_transport = "chat_completions"
        await session.commit()


async def _chat_usage(async_session_factory, conversation_id: UUID) -> list[AIUsage]:
    async with async_session_factory() as session:
        return list(
            (
                await session.execute(
                    select(AIUsage).where(AIUsage.conversation_id == conversation_id)
                )
            )
            .scalars()
            .all()
        )


async def _cleanup_fixture(
    async_session_factory,
    *,
    connection_id: UUID | None,
    profile_id: UUID | None,
    agent_id: UUID | None,
    conversation_id: UUID | None,
    run_id: UUID | None,
    workflow_id: UUID | None,
) -> None:
    async with async_session_factory() as session:
        if workflow_id is not None:
            await session.execute(delete(Execution).where(Execution.workflow_id == workflow_id))
        if conversation_id is not None:
            await session.execute(
                delete(AIUsage).where(AIUsage.conversation_id == conversation_id)
            )
        if run_id is not None:
            await session.execute(
                delete(WorkDispatch).where(WorkDispatch.subject_id == run_id)
            )
            await session.execute(delete(AgentRun).where(AgentRun.id == run_id))
        if conversation_id is not None:
            await session.execute(
                delete(Conversation).where(Conversation.id == conversation_id)
            )
        if agent_id is not None:
            await session.execute(delete(Agent).where(Agent.id == agent_id))
        if profile_id is not None:
            await session.execute(
                delete(AIModelAssignment).where(
                    AIModelAssignment.profile_id == profile_id
                )
            )
            await session.execute(
                delete(AIModelProfile).where(AIModelProfile.id == profile_id)
            )
        if connection_id is not None:
            await session.execute(
                delete(AIProviderConnection).where(
                    AIProviderConnection.id == connection_id
                )
            )
        await session.commit()


async def _schedule_turn(async_session_factory, key: UUID) -> UUID:
    # Commit a due turn so the actual worker must reclaim the owner's permissions
    # and finish it through the same dispatch path as an interactive Chat run.
    async with async_session_factory() as db:
        routine = await db.get(ChatRoutine, key)
        assert routine is not None
        now = datetime.now(timezone.utc)
        routine.next_run_at = now
        await db.flush()
        staged = await stage_due_turn(db, key, now)
        assert staged is not None
        await db.commit()
        return UUID(staged.run_id)


@pytest.mark.parametrize("scheduled", [False, True], ids=["interactive", "personal-routine"])
def test_durable_chat_completion_persists_replayable_turn_and_usage(
    scheduled,
    e2e_client,
    platform_admin,
    async_session_factory,
) -> None:
    suffix = uuid4().hex[:12]
    workflow_name = f"routine_probe_{suffix}"
    workflow_path = f"fixtures/{workflow_name}.py"
    integration_id = None
    workflow_id = None
    model = "fixture-addressed-chat" if scheduled else "fixture-chat"
    prompt = "[fixture:routine] Check my account." if scheduled else "Reply with exactly ok."
    connection_id: UUID | None = None
    profile_id: UUID | None = None
    agent_id: UUID | None = None
    conversation_id: UUID | None = None
    run_id: UUID | None = None

    try:
        connection = e2e_client.post(
            "/api/admin/ai/connections",
            headers=platform_admin.headers,
            json={
                "name": f"durable-chat-connection-{suffix}",
                "provider": "openai_compatible",
                "api_key": "fixture-key",
                "endpoint": "http://scheduler-fixtures:8080/v1",
            },
        )
        assert connection.status_code == 201, connection.text
        connection_id = UUID(connection.json()["id"])

        profile = e2e_client.post(
            "/api/admin/ai/profiles",
            headers=platform_admin.headers,
            json={
                "name": f"fixture-chat-{suffix}",
                "connection_id": str(connection_id),
                "model": model,
                "enabled_for_chat": True,
            },
        )
        assert profile.status_code == 201, profile.text
        profile_id = UUID(profile.json()["id"])
        asyncio.run(_force_chat_completions(async_session_factory, profile_id))

        if scheduled:
            # The second dispatch proves the owner grant crosses the agent → workflow boundary.
            async def create_grant():
                async with async_session_factory() as session:
                    return await create_personal_integration(
                        e2e_client, platform_admin.headers, session,
                        name=workflow_name, user_id=platform_admin.user_id,
                    )

            integration_id = asyncio.run(create_grant())
            tool = write_and_register(
                e2e_client, platform_admin.headers, workflow_path,
                f"""from bifrost import context, integrations, workflow

@workflow(name={workflow_name!r}, description="Read my account", is_tool=True)
async def {workflow_name}() -> dict:
    integration = await integrations.get({workflow_name!r}, personal=True)
    return {{"owner": str(context.user_id), "personal": integration.oauth.personal}}
""", workflow_name,
            )
            workflow_id = UUID(tool["id"])
        agent = e2e_client.post(
            "/api/agents",
            headers=platform_admin.headers,
            json={
                "name": f"durable-chat-agent-{suffix}",
                "description": "Durable chat fixture agent",
                "system_prompt": "Reply with exactly ok.",
                "access_level": "authenticated",
                "llm_profile_id": str(profile_id),
                "tool_ids": [str(workflow_id)] if workflow_id else [],
            },
        )
        assert agent.status_code == 201, agent.text
        agent_id = UUID(agent.json()["id"])

        if scheduled:
            created = e2e_client.post(
                "/api/chat/routines",
                headers=platform_admin.headers,
                json={
                    "name": "Durable scheduled turn",
                    "instructions": prompt,
                    "agent_id": str(agent_id),
                    "cadence": "daily",
                    "local_time": "08:00",
                    "timezone": "UTC",
                },
            )
            assert created.status_code == 201, created.text
            conversation_id = UUID(created.json()["conversation_id"])
            run_id = asyncio.run(_schedule_turn(async_session_factory, UUID(created.json()["id"])))
        else:
            conversation = e2e_client.post(
                "/api/chat/conversations",
                headers=platform_admin.headers,
                json={
                    "agent_id": str(agent_id),
                    "channel": "chat",
                    "title": "Durable chat fixture",
                },
            )
            assert conversation.status_code == 201, conversation.text
            conversation_id = UUID(conversation.json()["id"])

            submitted = e2e_client.post(
                "/api/chat/runs",
                headers=platform_admin.headers,
                json={
                    "conversation_id": str(conversation_id),
                    "client_run_id": str(uuid4()),
                    "user_message_id": str(uuid4()),
                    "content": "Reply with exactly ok.",
                },
            )
            assert submitted.status_code == 201, submitted.text
            run_id = UUID(submitted.json()["run_id"])

        def completed_state() -> dict | None:
            response = e2e_client.get(
                f"/api/chat/conversations/{conversation_id}/state",
                headers=platform_admin.headers,
            )
            if response.status_code != 200:
                return None
            state = response.json()
            run = state["active_run"]
            assert run is not None
            assert run["status"] not in {
                "failed",
                "cancelled",
                "timeout",
                "budget_exceeded",
            }, state
            return state if run["status"] == "completed" else None

        state = poll_until(completed_state, max_wait=45, interval=0.2)
        assert state is not None, "durable chat run did not complete"
        assert state["active_run"]["id"] == str(run_id)
        assert bool(state["messages"][0]["scheduled_at"]) == scheduled
        assert state["active_run"]["started_at"] is not None
        assert state["active_run"]["completed_at"] is not None
        assert state["messages"][0]["content"] == prompt
        assert state["messages"][-1]["content"] == "ok"
        if scheduled:
            async def check_tool():
                async with async_session_factory() as session:
                    execution = (await session.scalars(
                        select(Execution).where(Execution.workflow_id == workflow_id)
                    )).one()
                    owner = str(platform_admin.user_id)
                    # Completion replaces internal launch metadata with the public context.
                    assert "interactive_tool_user_id" not in (execution.execution_context or {})
                    assert execution.result == {"owner": owner, "personal": True}, execution.error_message

            asyncio.run(check_tool())
        else:
            assert [message["role"] for message in state["messages"]] == ["user", "assistant"]

        usage = asyncio.run(_chat_usage(async_session_factory, conversation_id))
        assert len(usage) == 1
        assert usage[0].model == model
        assert usage[0].user_id == platform_admin.user_id
        tokens = 2 if scheduled else 1
        assert (usage[0].input_tokens, usage[0].output_tokens) == (tokens, tokens)
    finally:
        asyncio.run(
            _cleanup_fixture(
                async_session_factory,
                connection_id=connection_id,
                profile_id=profile_id,
                agent_id=agent_id,
                conversation_id=conversation_id,
                run_id=run_id,
                workflow_id=workflow_id,
            )
        )
        if workflow_id is not None:
            e2e_client.delete(f"/api/files/editor?path={workflow_path}", headers=platform_admin.headers).raise_for_status()
        if integration_id is not None:
            e2e_client.delete(f"/api/integrations/{integration_id}", headers=platform_admin.headers).raise_for_status()
