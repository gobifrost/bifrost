"""Private schedules exercised through the Chat API and the real dispatch transaction."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from sqlalchemy import func, select

from src.jobs.schedulers.chat_routines import stage_due_turn
from src.models.orm import AgentRun, ChatRoutine, Message
from src.models.orm.work_dispatches import WorkDispatch
from src.services.chat_routines import authorize_scheduled_turn, pause

PATH = "/api/chat/routines"
DATA = dict(
    name="Briefing",
    instructions="Give me a writing exercise",
    cadence="daily",
    local_time="08:00",
    timezone="America/New_York",
)


@pytest.mark.asyncio
async def test_personal_routine_stages_one_owned_turn(
    e2e_client, db_session, org1_user, org2_user
):
    headers = org1_user.headers
    created = e2e_client.post(PATH, headers=headers, json=DATA)
    assert created.status_code == 201, created.text
    item = created.json()
    key = UUID(item["id"])
    chat = UUID(item["conversation_id"])
    try:
        denied = e2e_client.post(f"{PATH}/{key}/pause", headers=org2_user.headers)
        assert denied.status_code == 404
        assert not e2e_client.get(PATH, headers=org2_user.headers).json()["routines"]
        row = await db_session.get(ChatRoutine, key)
        now = datetime.now(timezone.utc)
        row.next_run_at = now - timedelta(seconds=10)
        await db_session.flush()
        staged = await stage_due_turn(db_session, key, now)
        assert staged is not None
        await db_session.flush()
        duplicate = await stage_due_turn(db_session, key, now)
        assert duplicate is None
        run = await db_session.get(AgentRun, UUID(staged.run_id))
        assert run.run_user_id == run.acting_user_id == org1_user.user_id
        assert run.conversation_id == chat
        assert (
            await db_session.scalar(
                select(WorkDispatch.handler_version).where(
                    WorkDispatch.subject_id == run.id
                )
            )
            == 3
        )
        assert (
            await db_session.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.conversation_id == chat)
            )
            == 1
        )
        await authorize_scheduled_turn(db_session, run)
        pause(row)
        row.next_run_at = now + timedelta(days=1)
        await db_session.flush()
        with pytest.raises(ValueError, match="no longer active"):
            await authorize_scheduled_turn(db_session, run)
    finally:
        # Keep the staged work private to the test, with no live model call.
        await db_session.rollback()
        e2e_client.delete(f"/api/chat/conversations/{chat}", headers=headers)
    assert not e2e_client.get(PATH, headers=headers).json()["routines"]


def test_org_control_pauses_recurring_work_without_disabling_chat(
    e2e_client, org1_user, org1, platform_admin
):
    headers = org1_user.headers
    item = e2e_client.post(PATH, headers=headers, json=DATA).json()
    policy = f"/api/organizations/{org1['id']}"
    try:
        disabled = e2e_client.patch(
            policy,
            headers=platform_admin.headers,
            json={"personal_routines_enabled": False},
        )
        assert disabled.status_code == 200, disabled.text
        assert (
            e2e_client.get("/api/chat/conversations", headers=headers).status_code
            == 200
        )
        denied = e2e_client.post(PATH, headers=headers, json=DATA)
        assert denied.status_code == 403
        listing = e2e_client.get(PATH, headers=headers).json()
        assert not listing["can_schedule"]
        assert listing["routines"][0]["next_run_at"] is None
    finally:
        restored = e2e_client.patch(
            policy,
            headers=platform_admin.headers,
            json={"personal_routines_enabled": True},
        )
        assert restored.status_code == 200
    try:
        listing = e2e_client.get(PATH, headers=headers).json()
        assert listing["can_schedule"]
        assert listing["routines"][0]["next_run_at"] is None
        resumed = e2e_client.post(f"{PATH}/{item['id']}/resume", headers=headers)
        assert resumed.json()["next_run_at"] is not None
    finally:
        e2e_client.delete(
            f"/api/chat/conversations/{item['conversation_id']}", headers=headers
        )


def test_private_schedule_edits_and_deletion_keep_the_chat(
    e2e_client, alice_user, bob_user
):
    headers = alice_user.headers
    created = e2e_client.post(PATH, headers=headers, json=DATA)
    assert created.status_code == 201, created.text
    item = created.json()
    url = f"{PATH}/{item['id']}"
    chat = f"/api/chat/conversations/{item['conversation_id']}"
    try:
        denied = e2e_client.put(url, headers=bob_user.headers, json=DATA)
        assert denied.status_code == 404
        paused = e2e_client.post(f"{url}/pause", headers=headers)
        assert paused.json()["next_run_at"] is None
        changed = e2e_client.put(
            url, headers=headers, json={**DATA, "name": "New name", "cadence": "friday"}
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["next_run_at"] is None
        deleted = e2e_client.delete(url, headers=headers)
        assert deleted.status_code == 204
        assert e2e_client.get(chat, headers=headers).json()["title"] == "New name"
        resumed = e2e_client.post(f"{url}/resume", headers=headers)
        assert resumed.status_code == 404
    finally:
        e2e_client.delete(chat, headers=headers)


@pytest.mark.parametrize("missed", [False, True])
async def test_once_consumes_one_slot_only_until_dispatched_or_missed(
    e2e_client, org1_user, db_session, missed
):
    now = datetime.now(timezone.utc)
    data = {
        **DATA,
        "cadence": "once",
        "run_date": (now.date() + timedelta(days=1)).isoformat(),
    }
    headers = org1_user.headers
    past = e2e_client.post(
        PATH, headers=headers, json={**data, "run_date": "2000-01-01"}
    )
    assert past.status_code == 422
    denied = e2e_client.post(
        PATH,
        headers=headers,
        json={**data, "agent_id": "00000000-0000-0000-0000-000000000000"},
    )
    assert denied.status_code == 403
    response = e2e_client.post(PATH, headers=headers, json=data)
    assert response.status_code == 201, response.text
    item = response.json()
    key = UUID(item["id"])
    try:
        row = await db_session.get(ChatRoutine, key)
        row.next_run_at = now - timedelta(minutes=11 if missed else 1)
        await db_session.flush()
        staged = await stage_due_turn(db_session, key, now)
        await db_session.flush()
        assert row.next_run_at is None and row.ended_at == now
        duplicate = await stage_due_turn(db_session, key, now)
        assert duplicate is None
        if missed:
            assert staged is None and row.last_run_id is None
        else:
            assert staged is not None
            run = await db_session.get(AgentRun, row.last_run_id)
            await authorize_scheduled_turn(db_session, run)
            row.revision += 1
            await db_session.flush()
            with pytest.raises(ValueError, match="no longer active"):
                await authorize_scheduled_turn(db_session, run)
    finally:
        await db_session.rollback()
        e2e_client.delete(
            f"/api/chat/conversations/{item['conversation_id']}", headers=headers
        )


async def test_inline_schedule_is_atomic_with_its_message_and_cannot_recurse(
    db_session, org1_user
):
    """One real owner and message, with retries in the same uncommitted transaction."""
    from uuid import uuid4

    from src.models.enums import MessageRole
    from src.models.orm import Conversation
    from src.services.authorization.callers import load_human_caller
    from src.services.authorization.enforce import load_caller
    from src.services.authorization.runtime_auth import load_runtime_principal
    from src.services.chat_routines import create_from_chat, routine_timezone_for_chat
    from src.services.conversation_messages import add_conversation_message

    owner = org1_user.user_id
    human = await load_human_caller(db_session, owner)
    chat = Conversation(user_id=owner, channel="chat")
    db_session.add(chat)
    await db_session.flush()
    message = Message(
        conversation_id=chat.id, role=MessageRole.USER, content="Every weekday at 8"
    )
    await add_conversation_message(db_session, message)
    await db_session.flush()
    zone = await routine_timezone_for_chat(db_session, human, chat, "America/New_York")
    assert zone == "America/New_York"
    key = uuid4()
    run = AgentRun(
        id=key,
        status="running",
        conversation_id=chat.id,
        trigger_type="chat",
        trigger_source=str(key),
        run_user_id=owner,
        acting_user_id=owner,
        org_id=human.ctx.home_organization_id,
        input={"user_message_id": str(message.id), "routine_timezone": zone},
    )
    db_session.add(run)
    await db_session.flush()
    principal = await load_runtime_principal(
        db_session, {"credential_kind": "agent_run", "sub": str(key)}
    )
    caller = await load_caller(db_session, principal)
    assert await routine_timezone_for_chat(db_session, caller, chat, zone) is None
    arguments = {key: value for key, value in DATA.items() if key != "timezone"}

    async def schedule():
        return await create_from_chat(
            db_session, caller, chat.id, message.id, None, arguments
        )

    first = await schedule()
    await db_session.flush()
    repeated = await schedule()
    assert repeated == first
    assert first["timezone"] == zone
    assert message.thread_input == {"created_routine_id": first["routine_id"]}
    saved = await db_session.get(ChatRoutine, UUID(first["routine_id"]))
    assert saved.owner_id == owner and saved.conversation_id != chat.id
    arguments["name"] = "Another one"
    with pytest.raises(ValueError, match="already scheduled"):
        await schedule()
    run.trigger_source = "chat.routine"
    with pytest.raises(ValueError, match="cannot schedule"):
        await schedule()
    await db_session.rollback()
