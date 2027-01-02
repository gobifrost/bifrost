"""Rehearse fresh and externally applied spike-history upgrades."""

from __future__ import annotations

import asyncio
from typing import cast
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.e2e.platform.test_r2b_roles_migration_rehearsal import (
    _alembic_config,
    _assert_safe_database_name,
    _create_database,
    _current_revision,
    _direct_database_url,
    _drop_database,
    _run_in_database,
    _temporary_migration_database_url,
    _upgrade,
)

pytestmark = pytest.mark.e2e

CURRENT_MAIN = "20261206_mcp_workload_owner"
PARTIAL_SPIKE = "20261208_chat_work_preferences"
FULL_SPIKE = "20261210_invocation_history"
CHAT_PREFERENCES_TABLE = "user_chat_work_preferences"
LAB_ONLY_TABLES = {
    "conversation_work",
    "conversation_work_items",
    "ticket_work_lab_mappings",
    "ticket_work_lab_items",
    "ticket_work_lab_provider_intakes",
    "workspace_lab",
}
ARCHIVED_LAB_TABLES = LAB_ONLY_TABLES | {CHAT_PREFERENCES_TABLE}


async def _tables(database_url: str, schema: str = "public") -> set[str]:
    async def inspect(connection: AsyncConnection) -> set[str]:
        return set(
            (
                await connection.execute(
                    sa.text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = :schema AND table_type = 'BASE TABLE'"
                    ),
                    {"schema": schema},
                )
            ).scalars()
        )

    return await _run_in_database(database_url, inspect)


async def _seed_active_video_job(database_url: str) -> None:
    async def seed(connection: AsyncConnection) -> None:
        await connection.execute(
            sa.text(
                """
                INSERT INTO platform_jobs (
                    id, job_type, payload_version, payload, requested_by_user_id,
                    requested_by_email, requested_by_name, title, status, progress_current, revision,
                    attempt, max_attempts, timeout_seconds, memory_required_bytes, retry_on_runner_loss
                ) VALUES (
                    gen_random_uuid(), 'chat.video_generation', 1, '{}'::json,
                    'migration-rehearsal', 'migration-rehearsal@example.test',
                    'Migration Rehearsal', 'Drain me', 'running', 0, 1, 0, 2, 1200, 268435456, true
                )
                """
            )
        )

    await _run_in_database(database_url, seed)


async def _finish_video_jobs(database_url: str) -> None:
    async def finish(connection: AsyncConnection) -> None:
        await connection.execute(
            sa.text(
                "UPDATE platform_jobs SET status = 'completed' "
                "WHERE job_type = 'chat.video_generation'"
            )
        )

    await _run_in_database(database_url, finish)


async def _seed_spike_residue(database_url: str, *, full: bool) -> tuple[str, str]:
    """Install representative externally-applied tables and rows after stamping.

    The rows are intentionally outside active product tables: their only valid
    forward disposition is archival, except canonical invocation evidence.
    """

    conversation_id, message_id, run_id, parent_run_id, agent_id, question_id, finding_id, result_id = (
        str(uuid4()) for _ in range(8)
    )
    call_step_id, result_step_id = str(uuid4()), str(uuid4())
    work_id, item_id = (str(uuid4()) for _ in range(2))

    async def seed(connection: AsyncConnection) -> None:
        raw = await connection.get_raw_connection()
        driver = raw.driver_connection
        assert driver is not None
        await driver.execute(
            """
                CREATE TABLE conversation_work (
                    id uuid PRIMARY KEY, conversation_id uuid NOT NULL,
                    original_run_id uuid NOT NULL, revision integer NOT NULL,
                    directive varchar NOT NULL, attempts jsonb NOT NULL
                );
                CREATE TABLE conversation_work_items (
                    id uuid PRIMARY KEY, work_id uuid NOT NULL, organization_id uuid NOT NULL,
                    source_ref varchar NOT NULL, closed boolean NOT NULL, mock_hold boolean NOT NULL,
                    effect jsonb, question jsonb, specialist_run_id uuid, specialist jsonb,
                    specialist_thread_id uuid
                );
                CREATE TABLE ticket_work_lab_mappings (id uuid PRIMARY KEY, rule jsonb NOT NULL);
                CREATE TABLE ticket_work_lab_items (id uuid PRIMARY KEY, payload jsonb NOT NULL);
                CREATE TABLE ticket_work_lab_provider_intakes (subscription_id uuid PRIMARY KEY, rules jsonb NOT NULL);
                CREATE TABLE workspace_lab (id varchar(32) PRIMARY KEY, state jsonb NOT NULL);
                CREATE TABLE user_chat_work_preferences (user_id uuid PRIMARY KEY, revision integer NOT NULL, state jsonb NOT NULL);
            """
        )
        await connection.execute(
            sa.text(
                """
                INSERT INTO conversation_work VALUES
                  (CAST(:work_id AS uuid), CAST(:conversation_id AS uuid), CAST(:run_id AS uuid), 3, 'historical', '{"attempt": 1}'::jsonb)
                """
            ),
            {"work_id": work_id, "item_id": item_id, "conversation_id": conversation_id, "run_id": run_id},
        )
        await connection.execute(
            sa.text(
                """
                INSERT INTO conversation_work_items VALUES
                  (CAST(:item_id AS uuid), CAST(:work_id AS uuid), gen_random_uuid(), 'T-1', false, true,
                   '{"receipt": "kept"}'::jsonb, '{"question": "kept"}'::jsonb, NULL, '{"legacy": true}'::jsonb, NULL)
                """
            ),
            {"work_id": work_id, "item_id": item_id},
        )
        for statement in (
            "INSERT INTO ticket_work_lab_mappings VALUES (gen_random_uuid(), '{\"mapping\": \"kept\"}'::jsonb)",
            "INSERT INTO ticket_work_lab_items VALUES (gen_random_uuid(), '{\"item\": \"kept\"}'::jsonb)",
            "INSERT INTO ticket_work_lab_provider_intakes VALUES (gen_random_uuid(), '{\"rules\": \"kept\"}'::jsonb)",
            "INSERT INTO workspace_lab VALUES ('spike', '{\"state\": \"kept\"}'::jsonb)",
            "INSERT INTO user_chat_work_preferences VALUES (gen_random_uuid(), 2, '{\"preference\": \"kept\"}'::jsonb)",
        ):
            await connection.execute(sa.text(statement))
        if full:
            await driver.execute(
                """
                    CREATE TABLE conversation_tool_invocations (
                        id uuid PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
                        run_id uuid NOT NULL REFERENCES agent_runs(id) ON DELETE CASCADE,
                        call_id text NOT NULL, audit jsonb NOT NULL,
                        UNIQUE (run_id, call_id)
                    )
                """
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO users (id, email, name, hashed_password, is_active, is_superuser,
                                       is_verified, is_registered, is_system, mfa_enabled, base_role_id, organization_id)
                    VALUES (gen_random_uuid(), 'history-cutover@example.test', 'History Cutover', 'x', true, false,
                            true, true, false, false, '00000000-0000-0000-0000-000000000006',
                            '00000000-0000-0000-0000-000000000002')
                    """
                )
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO conversations (id, user_id, channel, is_active)
                    SELECT CAST(:conversation_id AS uuid), id, 'chat', true FROM users
                    WHERE email = 'history-cutover@example.test'
                    """
                ),
                {"conversation_id": conversation_id},
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO agents (id, name, system_prompt, channels, created_by)
                    VALUES (CAST(:agent_id AS uuid), 'History Cutover Agent', 'history', '["chat"]'::jsonb, 'migration-rehearsal')
                    """
                ),
                {"agent_id": agent_id},
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO agent_runs (id, agent_id, trigger_type, conversation_id, status, caller_email,
                                            run_user_id, acting_user_id, started_at, completed_at)
                    SELECT CAST(:parent_run_id AS uuid), CAST(:agent_id AS uuid), 'chat', CAST(:conversation_id AS uuid),
                           'completed', 'history-cutover@example.test', id, id, NOW(), NOW()
                    FROM users WHERE email = 'history-cutover@example.test'
                    """
                ),
                {"conversation_id": conversation_id, "parent_run_id": parent_run_id, "agent_id": agent_id},
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO agent_runs (id, agent_id, trigger_type, conversation_id, status, caller_email,
                                            run_user_id, acting_user_id, parent_run_id, started_at, completed_at)
                    SELECT CAST(:run_id AS uuid), CAST(:agent_id AS uuid), 'specialist_thread', CAST(:conversation_id AS uuid),
                           'completed', 'history-cutover@example.test', id, id, CAST(:parent_run_id AS uuid), NOW(), NOW()
                    FROM users WHERE email = 'history-cutover@example.test'
                    """
                ),
                {"conversation_id": conversation_id, "run_id": run_id, "parent_run_id": parent_run_id, "agent_id": agent_id},
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO conversations (id, user_id, channel, is_active)
                    SELECT CAST(:thread_id AS uuid), id, 'specialist', true FROM users
                    WHERE email = 'history-cutover@example.test'
                    """
                ),
                {"thread_id": item_id},
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO messages (id, conversation_id, role, content, sequence) VALUES
                      (CAST(:question_id AS uuid), CAST(:thread_id AS uuid), 'assistant', 'Which mailbox?', 1),
                      (CAST(:finding_id AS uuid), CAST(:thread_id AS uuid), 'assistant', 'Mailbox confirmed', 2),
                      (CAST(:result_id AS uuid), CAST(:thread_id AS uuid), 'assistant', 'Delivered', 3)
                    """
                ),
                {"thread_id": item_id, "question_id": question_id, "finding_id": finding_id, "result_id": result_id},
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO messages (id, conversation_id, role, tool_name, sequence)
                    VALUES (CAST(:message_id AS uuid), CAST(:thread_id AS uuid), 'tool_call', 'ask_user_question', 4)
                    """
                ),
                {"thread_id": item_id, "message_id": message_id},
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO conversation_tool_invocations (id, run_id, call_id, audit)
                    VALUES (CAST(:message_id AS uuid), CAST(:run_id AS uuid), 'ask-1',
                            '{"tool_name": "ask_user_question", "arguments": {"retained": true}}'::jsonb)
                    """
                ),
                {"conversation_id": conversation_id, "message_id": message_id, "run_id": run_id},
            )
            await connection.execute(
                sa.text(
                    """
                    INSERT INTO agent_run_steps (id, run_id, step_number, type, content)
                    VALUES
                      (gen_random_uuid(), CAST(:run_id AS uuid), 0, 'llm_response', '{}'::jsonb),
                      (CAST(:call_step_id AS uuid), CAST(:run_id AS uuid), 1, 'tool_call',
                       '{"tool_name": "historical_step"}'::jsonb),
                      (CAST(:result_step_id AS uuid), CAST(:run_id AS uuid), 2, 'tool_result',
                       '{"tool_name": "historical_step", "result": "kept"}'::jsonb)
                    """
                ),
                {"call_step_id": call_step_id, "result_step_id": result_step_id, "run_id": run_id},
            )
            await connection.execute(
                sa.text(
                    """
                    UPDATE conversation_work
                    SET conversation_id = CAST(:conversation_id AS uuid), original_run_id = CAST(:parent_run_id AS uuid)
                    WHERE id = CAST(:work_id AS uuid)
                    """
                ),
                {"conversation_id": conversation_id, "parent_run_id": parent_run_id, "work_id": work_id},
            )
            await connection.execute(
                sa.text(
                    """
                    UPDATE conversation_work_items
                    SET specialist_run_id = CAST(:run_id AS uuid), specialist_thread_id = id,
                        specialist = jsonb_build_object(
                            'owner_id', (SELECT id::text FROM users WHERE email = 'history-cutover@example.test'),
                            'technician_id', NULL,
                            'question', jsonb_build_object('message_id', CAST(:question_id AS text), 'status', 'open', 'id', 'ask-1', 'run_id', CAST(:run_id AS text)),
                            'checkpoint', '{"deferred_tool_requests": {"calls": [{"tool_call_id": "ask-1", "tool_name": "ask_user_question"}]}}'::jsonb,
                            'finding_id', CAST(:finding_id AS text),
                            'profile_id', 'historic-profile',
                            'result_message_id', CAST(:result_id AS text)
                        )
                    WHERE id = CAST(:item_id AS uuid)
                    """
                ),
                {"run_id": run_id, "item_id": item_id, "question_id": question_id,
                 "finding_id": finding_id, "result_id": result_id},
            )

    await _run_in_database(database_url, seed)
    return message_id, work_id


async def _state(database_url: str, *, message_id: str | None = None) -> dict[str, object]:
    async def inspect(connection: AsyncConnection) -> dict[str, object]:
        tables = await _tables_from_connection(connection, "public")
        archived = await _tables_from_connection(connection, "agent_history_spike")
        result: dict[str, object] = {"tables": tables, "archived": archived}
        if message_id is not None:
            row = (
                await connection.execute(
                    sa.text(
                        "SELECT message_id::text, audit FROM conversation_tool_invocations WHERE id = CAST(:id AS uuid)"
                    ),
                    {"id": message_id},
                )
            ).one()
            result["invocation"] = row
        if CHAT_PREFERENCES_TABLE in tables:
            result["active_preferences"] = await connection.scalar(
                sa.text("SELECT count(*) FROM public.user_chat_work_preferences")
            )
        result["archived_preference"] = (
            await connection.execute(
                sa.text("SELECT revision, state FROM agent_history_spike.user_chat_work_preferences")
            )
        ).one()
        result["archived_work"] = await connection.scalar(
            sa.text("SELECT count(*) FROM agent_history_spike.conversation_work")
        )
        result["archived_active_foreign_keys"] = await connection.scalar(
            sa.text(
                """
                SELECT count(*)
                FROM information_schema.table_constraints AS tc
                JOIN information_schema.referential_constraints AS rc
                  ON rc.constraint_name = tc.constraint_name
                 AND rc.constraint_schema = tc.table_schema
                WHERE tc.table_schema = 'agent_history_spike'
                  AND tc.constraint_type = 'FOREIGN KEY'
                  AND rc.unique_constraint_schema = 'public'
                """
            )
        )
        result["active_threads"] = await connection.scalar(sa.text("SELECT count(*) FROM specialist_threads"))
        result["thread"] = (
            await connection.execute(
                sa.text(
                    """
                    SELECT status, authority->>'caller_email', pending_question->>'run_id',
                           pending_question_message_id IS NOT NULL, finding_message_id IS NOT NULL,
                           receipt_message_id IS NOT NULL, checkpoint #>> '{deferred_tool_requests,calls,0,tool_call_id}' = 'ask-1',
                           parent_run_id IS NOT NULL
                    FROM specialist_threads LIMIT 1
                    """
                )
            )
        ).one_or_none()
        result["mapped_steps"] = await connection.scalar(
            sa.text("SELECT count(*) FROM agent_run_steps WHERE invocation_id IS NOT NULL")
        )
        return result

    return await _run_in_database(database_url, inspect)


async def _tables_from_connection(connection: AsyncConnection, schema: str) -> set[str]:
    return set(
        (
            await connection.execute(
                sa.text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = :schema AND table_type = 'BASE TABLE'"
                ),
                {"schema": schema},
            )
        ).scalars()
    )


def _rehearse(start: str, *, full: bool) -> tuple[dict[str, object], str, str]:
    database_name = f"bifrost_r2b_rehearsal_{uuid4().hex[:12]}"
    _assert_safe_database_name(database_name)
    database_url = _direct_database_url(database_name)
    try:
        asyncio.run(_create_database(database_name))
        _upgrade(database_url, start)
        message_id, work_id = asyncio.run(_seed_spike_residue(database_url, full=full))
        _upgrade(database_url, "head")
        return asyncio.run(_state(database_url, message_id=message_id if full else None)), message_id, work_id
    finally:
        asyncio.run(_drop_database(database_name))


def test_fresh_head_has_production_history_without_withdrawn_labs() -> None:
    database_name = f"bifrost_r2b_rehearsal_{uuid4().hex[:12]}"
    _assert_safe_database_name(database_name)
    database_url = _direct_database_url(database_name)
    try:
        asyncio.run(_create_database(database_name))
        _upgrade(database_url, "head")
        tables = cast(set[str], asyncio.run(_tables(database_url)))
        assert not LAB_ONLY_TABLES & tables
        assert {"conversation_tool_invocations", "specialist_threads", CHAT_PREFERENCES_TABLE} <= tables
    finally:
        asyncio.run(_drop_database(database_name))


@pytest.mark.parametrize("start", [CURRENT_MAIN, PARTIAL_SPIKE], ids=["main", "partial-spike"])
def test_upgrade_archives_spike_labs_without_reactivating_them(start: str) -> None:
    state, _, _ = _rehearse(start, full=False)

    assert not LAB_ONLY_TABLES & cast(set[str], state["tables"])
    assert ARCHIVED_LAB_TABLES <= cast(set[str], state["archived"])
    assert state["active_preferences"] == 0
    assert state["archived_preference"] == (2, {"preference": "kept"})
    assert state["archived_work"] == 1
    assert state["archived_active_foreign_keys"] == 0
    assert state["active_threads"] == 0


def test_full_spike_history_upgrade_retains_canonical_invocation_identity() -> None:
    state, message_id, _ = _rehearse(FULL_SPIKE, full=True)

    assert not LAB_ONLY_TABLES & cast(set[str], state["tables"])
    assert ARCHIVED_LAB_TABLES <= cast(set[str], state["archived"])
    assert state["active_preferences"] == 0
    assert state["archived_preference"] == (2, {"preference": "kept"})
    assert state["archived_work"] == 1
    assert state["archived_active_foreign_keys"] == 0
    status, caller_email, pending_run_id, has_question, has_finding, has_receipt, has_checkpoint, has_parent = cast(
        tuple[str, str, str, bool, bool, bool, bool, bool], state["thread"]
    )
    assert status == "awaiting_input"
    assert caller_email == "history-cutover@example.test"
    assert pending_run_id is not None
    assert (has_question, has_finding, has_receipt, has_checkpoint, has_parent) == (True, True, True, True, True)
    assert state["mapped_steps"] == 2
    message, audit = cast(tuple[str, dict[str, object]], state["invocation"])
    assert message == message_id
    assert audit == {"tool_name": "ask_user_question", "arguments": {"retained": True}}


def test_active_video_generation_job_blocks_cutover_until_the_drain_completes() -> None:
    database_name = f"bifrost_r2b_rehearsal_{uuid4().hex[:12]}"
    _assert_safe_database_name(database_name)
    database_url = _direct_database_url(database_name)
    try:
        asyncio.run(_create_database(database_name))
        _upgrade(database_url, FULL_SPIKE)
        asyncio.run(_seed_active_video_job(database_url))

        with pytest.raises(RuntimeError, match="Drain chat.video_generation"):
            _upgrade(database_url, "head")

        asyncio.run(_finish_video_jobs(database_url))
        _upgrade(database_url, "head")
        assert {"conversation_tool_invocations", "specialist_threads"} <= asyncio.run(_tables(database_url))
    finally:
        asyncio.run(_drop_database(database_name))


def test_cutover_refuses_sql_downgrade_and_preserves_populated_history() -> None:
    database_name = f"bifrost_r2b_rehearsal_{uuid4().hex[:12]}"
    database_url = _direct_database_url(database_name)
    try:
        asyncio.run(_create_database(database_name))
        _upgrade(database_url, FULL_SPIKE)
        message_id, _ = asyncio.run(_seed_spike_residue(database_url, full=True))
        _upgrade(database_url, "20261211_agent_history_cutover")
        before = asyncio.run(_state(database_url, message_id=message_id))
        with _temporary_migration_database_url(database_url):
            with pytest.raises(RuntimeError, match="Restore the pre-cutover snapshot"):
                command.downgrade(_alembic_config(), FULL_SPIKE)
        assert _current_revision(database_url) == "20261211_agent_history_cutover"
        assert asyncio.run(_state(database_url, message_id=message_id)) == before
    finally:
        asyncio.run(_drop_database(database_name))
