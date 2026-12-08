"""Normalize spike history into durable agent history without installing labs.

The 2026-12 conversation spike briefly published a sequence of lab migrations.
Their revision identities remain in this tree so an externally upgraded database
can advance, but clean installations must never create those queue, work, or
preference tables.  This forward-only migration creates the production history
schema and archives any pre-existing lab tables without making their records an
active transcript or authorization source.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20261211_agent_history_cutover"
down_revision: str = "20261210_invocation_history"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ACTIVE_VIDEO_JOB_STATUSES = ("queued", "running", "waiting", "cancel_requested")
_LAB_TABLES = (
    "conversation_work_items",
    "conversation_work",
    "ticket_work_lab_provider_intakes",
    "ticket_work_lab_items",
    "ticket_work_lab_mappings",
    "workspace_lab",
    "user_chat_work_preferences",
)


def _columns(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {column["name"] for column in inspector.get_columns(table_name)}


def _archive_spike_labs(inspector: sa.Inspector) -> None:
    """Preserve inactive spike data outside the active application schema."""
    present = [table for table in _LAB_TABLES if inspector.has_table(table)]
    if not present:
        return
    op.execute("CREATE SCHEMA IF NOT EXISTS agent_history_spike")
    for table in present:
        op.execute(sa.text(f'ALTER TABLE public."{table}" SET SCHEMA agent_history_spike'))
    # The archive is evidence only.  Leaving its old CASCADE links to active
    # runs would silently erase the very historical records this cutover keeps.
    bind = op.get_bind()
    for table in present:
        constraints = bind.execute(
            sa.text(
                """
                SELECT tc.constraint_name
                FROM information_schema.table_constraints AS tc
                JOIN information_schema.referential_constraints AS rc
                  ON rc.constraint_name = tc.constraint_name
                 AND rc.constraint_schema = tc.table_schema
                WHERE tc.table_schema = 'agent_history_spike'
                  AND tc.table_name = :table_name
                  AND tc.constraint_type = 'FOREIGN KEY'
                  AND rc.unique_constraint_schema = 'public'
                """
            ),
            {"table_name": table},
        ).scalars()
        for constraint in constraints:
            escaped = constraint.replace('"', '""')
            op.execute(f'ALTER TABLE agent_history_spike."{table}" DROP CONSTRAINT "{escaped}"')


def _guard_drained_video_jobs(inspector: sa.Inspector) -> None:
    """Order the drain check with queue writes before altering shared history."""
    if not inspector.has_table("platform_jobs"):
        return
    op.execute("LOCK TABLE platform_jobs IN SHARE MODE")
    active = op.get_bind().execute(
        sa.text(
            """
            SELECT 1
            FROM platform_jobs
            WHERE job_type = 'chat.video_generation'
              AND status IN ('queued', 'running', 'waiting', 'cancel_requested')
            LIMIT 1
            """
        )
    ).scalar()
    if active:
        raise RuntimeError(
            "Drain chat.video_generation platform jobs before agent-history cutover."
        )


def _create_invocation_table() -> None:
    op.create_table(
        "conversation_tool_invocations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_runs.id", ondelete="SET NULL")),
        sa.Column("call_id", sa.Text(), nullable=True),
        sa.Column("occurrence", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("message_id", sa.Uuid(), sa.ForeignKey("messages.id", ondelete="CASCADE"), unique=True),
        sa.Column("model_message_id", sa.Uuid(), sa.ForeignKey("messages.id", ondelete="SET NULL"), unique=True),
        sa.Column("parent_id", sa.Uuid(), sa.ForeignKey("conversation_tool_invocations.id", ondelete="SET NULL")),
        sa.Column("audit", JSONB(), nullable=False),
        sa.Column("viewer", JSONB()),
        sa.UniqueConstraint("run_id", "call_id", "occurrence", name="uq_invocation_run_call_occurrence"),
    )


def _normalize_existing_invocations(inspector: sa.Inspector) -> None:
    columns = _columns(inspector, "conversation_tool_invocations")
    for name, column in (
        ("message_id", sa.Column("message_id", sa.Uuid(), sa.ForeignKey("messages.id", ondelete="CASCADE"), unique=True)),
        ("model_message_id", sa.Column("model_message_id", sa.Uuid(), sa.ForeignKey("messages.id", ondelete="SET NULL"), unique=True)),
        ("parent_id", sa.Column("parent_id", sa.Uuid(), sa.ForeignKey("conversation_tool_invocations.id", ondelete="SET NULL"))),
        ("occurrence", sa.Column("occurrence", sa.Integer(), nullable=False, server_default="0")),
        ("viewer", sa.Column("viewer", JSONB())),
    ):
        if name not in columns:
            op.add_column("conversation_tool_invocations", column)
    for foreign_key in inspector.get_foreign_keys("conversation_tool_invocations"):
        if foreign_key["constrained_columns"] == ["id"] and foreign_key["name"]:
            op.drop_constraint(foreign_key["name"], "conversation_tool_invocations", type_="foreignkey")
        if foreign_key["constrained_columns"] == ["run_id"] and foreign_key["name"]:
            op.drop_constraint(foreign_key["name"], "conversation_tool_invocations", type_="foreignkey")
    op.execute(
        """
        UPDATE conversation_tool_invocations AS invocation
        SET message_id = invocation.id
        WHERE invocation.message_id IS NULL
          AND EXISTS (SELECT 1 FROM messages WHERE messages.id = invocation.id)
        """
    )
    op.alter_column("conversation_tool_invocations", "call_id", existing_type=sa.Text(), nullable=True)
    op.alter_column("conversation_tool_invocations", "run_id", existing_type=sa.Uuid(), nullable=True)
    op.create_foreign_key(
        "fk_conversation_tool_invocations_run_id",
        "conversation_tool_invocations",
        "agent_runs",
        ["run_id"],
        ["id"],
        ondelete="SET NULL",
    )
    for constraint in inspector.get_unique_constraints("conversation_tool_invocations"):
        if constraint["column_names"] == ["run_id", "call_id"] and constraint["name"]:
            op.drop_constraint(constraint["name"], "conversation_tool_invocations", type_="unique")
    if not any(
        constraint["name"] == "uq_invocation_run_call_occurrence"
        for constraint in inspector.get_unique_constraints("conversation_tool_invocations")
    ):
        op.create_unique_constraint(
            "uq_invocation_run_call_occurrence",
            "conversation_tool_invocations",
            ["run_id", "call_id", "occurrence"],
        )


def _ensure_agent_run_step_link(inspector: sa.Inspector) -> None:
    if "invocation_id" not in _columns(inspector, "agent_run_steps"):
        op.add_column(
            "agent_run_steps",
            sa.Column("invocation_id", sa.Uuid(), sa.ForeignKey("conversation_tool_invocations.id", ondelete="CASCADE")),
        )
        op.create_index("ix_agent_run_steps_invocation_id", "agent_run_steps", ["invocation_id"])


def _backfill_invocation_history() -> None:
    """Import verifiable old calls while keeping original message and step identities."""
    op.execute("""
        UPDATE conversation_tool_invocations inv
        SET message_id = m.id,
            audit = inv.audit || jsonb_build_object('tool_name', m.tool_name),
            viewer = jsonb_build_object('input', m.tool_input, 'result', m.tool_result,
                                        'state', m.tool_state, 'duration_ms', m.duration_ms,
                                        'legacy', true)
        FROM messages m
        WHERE inv.id = m.id AND m.role = 'tool_call'
          AND (inv.message_id IS NULL OR inv.viewer IS NULL)
    """)
    # An input message anchored by admission and the run's execution window
    # identify the attempt only when exactly one run could own the call.
    # A viewer ID can be rewritten by the old executor, so retain it as
    # historical evidence and leave the unknown native identity empty.
    op.execute("""
        WITH candidates AS (
            SELECT call.id AS message_id, run.id AS run_id,
                   count(*) OVER (PARTITION BY call.id) AS matches
            FROM messages call
            JOIN agent_runs run ON run.conversation_id = call.conversation_id
                AND run.trigger_type = 'chat'
                AND call.created_at >= run.started_at
                AND call.created_at <= run.completed_at
            JOIN messages input ON input.id::text = run.input->>'user_message_id'
                AND input.conversation_id = call.conversation_id
                AND input.role = 'user' AND input.sequence < call.sequence
            WHERE call.role = 'tool_call'
                AND NOT EXISTS (SELECT 1 FROM conversation_tool_invocations inv WHERE inv.message_id = call.id)
                AND NOT EXISTS (
                    SELECT 1 FROM agent_runs live
                    WHERE live.conversation_id = call.conversation_id AND live.trigger_type = 'chat'
                        AND live.completed_at IS NULL AND live.started_at <= call.created_at
                )
        )
        INSERT INTO conversation_tool_invocations (id, message_id, run_id, call_id, audit, viewer)
        SELECT call.id, call.id, c.run_id, NULL,
               jsonb_build_object('historical_display_id', call.tool_call_id, 'tool_name', call.tool_name),
               jsonb_build_object('input', call.tool_input, 'result', call.tool_result,
                                  'state', call.tool_state, 'duration_ms', call.duration_ms)
        FROM candidates c JOIN messages call ON call.id = c.message_id
        WHERE c.matches = 1
        ON CONFLICT DO NOTHING
    """)
    op.execute("""
        WITH matches AS (
            SELECT inv.id, result.id AS result_id,
                count(*) OVER (PARTITION BY inv.id) AS results,
                count(*) OVER (PARTITION BY result.id) AS calls
            FROM conversation_tool_invocations inv
            JOIN messages call ON call.id = inv.message_id
            JOIN messages result ON result.conversation_id = call.conversation_id
                AND result.role = 'tool' AND result.sequence > call.sequence
                AND result.execution_id = call.execution_id
                AND result.tool_call_id = call.tool_call_id AND result.tool_name = call.tool_name
            WHERE NOT EXISTS (
                SELECT 1 FROM messages other
                WHERE other.role = 'tool_call' AND other.conversation_id = call.conversation_id
                    AND other.id <> call.id AND other.execution_id = call.execution_id
                    AND other.tool_call_id = call.tool_call_id AND other.tool_name = call.tool_name
            )
        ), bounded AS (
            SELECT matches.*
            FROM matches JOIN messages result ON result.id = matches.result_id
            JOIN conversation_tool_invocations inv ON inv.id = matches.id
            JOIN agent_runs run ON run.id = inv.run_id AND result.created_at <= run.completed_at
            WHERE inv.call_id IS NULL
        )
        UPDATE conversation_tool_invocations inv SET model_message_id = bounded.result_id
        FROM bounded WHERE inv.id = bounded.id AND bounded.results = 1 AND bounded.calls = 1
    """)
    op.execute("""
        WITH matches AS (
            SELECT nested.id, outer_call.id AS parent_id,
                count(*) OVER (PARTITION BY nested.id) AS parents
            FROM conversation_tool_invocations nested
            JOIN messages child ON child.id = nested.message_id
            JOIN conversation_tool_invocations outer_call ON outer_call.run_id = nested.run_id
            JOIN messages parent ON parent.id = outer_call.message_id
                AND parent.conversation_id = child.conversation_id AND parent.sequence < child.sequence
                AND parent.tool_name = 'run_code'
                AND (parent.tool_result->'__bifrost_code_mode_audit__'->'nested_tool_call_ids') ? child.tool_call_id
            WHERE nested.call_id IS NULL
        )
        UPDATE conversation_tool_invocations nested SET parent_id = matches.parent_id
        FROM matches WHERE nested.id = matches.id AND matches.parents = 1
    """)

    # The old Worker emitted one call step before dispatch and at most one
    # outcome for each dispatch. Identical names within a model response
    # can overlap, and are never joined by order or presumed seriality.
    op.execute("""
        WITH legacy_steps AS (
            SELECT step.*,
                max(CASE WHEN step.type = 'llm_response' THEN step.step_number END)
                    OVER (PARTITION BY step.run_id ORDER BY step.step_number) AS model_response
            FROM agent_run_steps step JOIN agent_runs run ON run.id = step.run_id
            WHERE run.completed_at IS NOT NULL
        ), candidates AS (
            SELECT id, run_id, type, content, step_number, model_response,
                count(*) OVER (PARTITION BY run_id, model_response, content->>'tool_name',
                    (type = 'tool_call')) AS matching_steps
            FROM legacy_steps
            WHERE type IN ('tool_call', 'tool_result', 'tool_error')
        ), matched AS (
            SELECT call.id AS call_step_id, result.id AS result_step_id,
                   call.run_id, call.content AS call_content, result.content AS result_content
            FROM candidates call
            LEFT JOIN candidates result ON result.run_id = call.run_id
                AND result.model_response = call.model_response AND result.step_number > call.step_number
                AND result.content->>'tool_name' = call.content->>'tool_name'
                AND call.matching_steps = 1 AND result.matching_steps = 1 AND result.type <> 'tool_call'
            JOIN agent_run_steps original ON original.id = call.id AND original.invocation_id IS NULL
            WHERE call.type = 'tool_call'
        ), imported AS (
            INSERT INTO conversation_tool_invocations (id, run_id, call_id, audit)
            SELECT call_step_id, run_id, NULL,
                   jsonb_build_object('historical_call_step', call_content, 'result_step', result_content)
            FROM matched
            ON CONFLICT DO NOTHING
            RETURNING id
        )
        UPDATE agent_run_steps step SET invocation_id = imported.id
        FROM imported JOIN matched ON imported.id = matched.call_step_id
        WHERE step.id IN (matched.call_step_id, matched.result_step_id)
          AND step.invocation_id IS NULL
    """)


def _backfill_specialist_threads(inspector: sa.Inspector) -> None:
    """Promote only specialist evidence, never generic lab work or its ACLs."""
    if not inspector.has_table("conversation_work_items"):
        return
    columns = _columns(inspector, "conversation_work_items")
    if not {"specialist", "specialist_run_id"} <= columns:
        return
    thread_id = "coalesce(item.specialist_thread_id, item.id)" if "specialist_thread_id" in columns else "item.id"
    op.execute(
        sa.text(
            f"""
            INSERT INTO conversations (id, agent_id, user_id, channel, title, extra_data, is_active, created_at, updated_at)
            SELECT {thread_id}, child.agent_id, owner.id, 'specialist', 'Review ' || item.source_ref,
                   '{{}}'::jsonb, true, child.created_at,
                   coalesce(child.completed_at, child.started_at, child.created_at)
            FROM conversation_work_items item
            JOIN agent_runs child ON child.id = item.specialist_run_id
            JOIN users owner ON owner.id = (item.specialist->>'owner_id')::uuid
            WHERE item.specialist IS NOT NULL
            ON CONFLICT (id) DO NOTHING
            """
        )
    )
    op.execute(
        sa.text(
            f"""
            UPDATE agent_runs child SET conversation_id = {thread_id}
            FROM conversation_work_items item
            WHERE child.id = item.specialist_run_id AND item.specialist IS NOT NULL
            """
        )
    )
    op.execute(
        sa.text(
            f"""
            INSERT INTO messages (id, conversation_id, role, content, sequence)
            SELECT gen_random_uuid(), {thread_id}, 'assistant', item.specialist->'question'->>'text', 1
            FROM conversation_work_items item
            WHERE item.specialist IS NOT NULL AND item.specialist->'question'->>'text' IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = {thread_id} AND m.sequence = 1)
            """
        )
    )
    op.execute(
        sa.text(
            f"""
            INSERT INTO messages (id, conversation_id, role, content, thread_input, sequence)
            SELECT (entry->>'id')::uuid, {thread_id}, 'user', entry->>'text',
                   entry - 'id' - 'text', ordinality + 1
            FROM conversation_work_items item
            CROSS JOIN LATERAL jsonb_array_elements(coalesce(item.specialist->'messages', '[]'::jsonb))
                WITH ORDINALITY AS messages(entry, ordinality)
            WHERE item.specialist IS NOT NULL
              AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.id = (entry->>'id')::uuid)
            """
        )
    )
    op.execute(
        sa.text(
            f"""
            INSERT INTO messages (id, conversation_id, role, content, sequence)
            SELECT gen_random_uuid(), {thread_id}, 'assistant', item.specialist->>'finding',
                   2 + jsonb_array_length(coalesce(item.specialist->'messages', '[]'::jsonb))
            FROM conversation_work_items item
            WHERE item.specialist IS NOT NULL AND item.specialist->>'finding' IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM messages m WHERE m.conversation_id = {thread_id}
                    AND m.content = item.specialist->>'finding'
              )
            """
        )
    )
    op.execute(
        sa.text(
            f"""
            INSERT INTO specialist_threads (
                conversation_id, parent_conversation_id, parent_run_id, author_user_id, resume_user_id,
                status, handoff, authority, checkpoint, pending_tool_call_id, pending_question,
                pending_question_message_id, finding_message_id, receipt_message_id, created_at, updated_at
            )
            SELECT {thread_id}, work.conversation_id, child.parent_run_id, thread.user_id,
                   nullif(item.specialist->>'technician_id', '')::uuid,
                   CASE WHEN item.closed THEN 'closed'
                        WHEN pending.call_id IS NOT NULL THEN 'awaiting_input'
                        WHEN item.specialist ?| array['finding_id','finding'] THEN 'completed'
                        ELSE 'pending' END,
                   child.input,
                   jsonb_strip_nulls(jsonb_build_object(
                       'agent_id', child.agent_id::text, 'org_id', child.org_id::text,
                       'parent_run_id', child.parent_run_id::text, 'audience_org_id', item.organization_id::text,
                       'caller_user_id', child.caller_user_id, 'caller_email', child.caller_email,
                       'caller_name', child.caller_name, 'run_user_id', child.run_user_id::text,
                       'run_as_user_id', child.run_as_user_id::text, 'acting_user_id', child.acting_user_id::text,
                       'permission_workflow_id', child.permission_workflow_id::text,
                       'trigger_source', child.trigger_source
                   )),
                   item.specialist->'checkpoint',
                   pending.call_id,
                   CASE WHEN pending.call_id IS NOT NULL THEN item.specialist->'question' END,
                   coalesce(
                       nullif(item.specialist->'question'->>'message_id', '')::uuid,
                       question.id
                   ),
                   coalesce(
                       nullif(item.specialist->>'finding_id', '')::uuid,
                       finding.id
                   ),
                   nullif(item.specialist->>'result_message_id', '')::uuid,
                   child.created_at,
                   coalesce(child.completed_at, child.started_at, child.created_at)
            FROM conversation_work_items item
            JOIN conversation_work work ON work.id = item.work_id
            JOIN agent_runs child ON child.id = item.specialist_run_id
            JOIN conversations thread ON thread.id = {thread_id}
            LEFT JOIN LATERAL (
                SELECT inv.call_id FROM conversation_tool_invocations inv
                JOIN messages anchor ON anchor.id = inv.message_id AND anchor.conversation_id = thread.id
                WHERE NOT item.closed AND item.specialist->'question'->>'status' = 'open'
                  AND inv.call_id = item.specialist->'question'->>'id'
                  AND inv.run_id::text = item.specialist->'question'->>'run_id'
                  AND EXISTS (
                      SELECT 1 FROM jsonb_array_elements(
                          item.specialist->'checkpoint'->'deferred_tool_requests'->'calls'
                      ) AS native
                      WHERE native->>'tool_call_id' = inv.call_id AND native->>'tool_name' = 'ask_user_question'
                  )
                LIMIT 1
            ) pending ON true
            LEFT JOIN LATERAL (
                SELECT id FROM messages WHERE conversation_id = {thread_id} AND sequence = 1 LIMIT 1
            ) question ON true
            LEFT JOIN LATERAL (
                SELECT id FROM messages WHERE conversation_id = {thread_id}
                  AND content = item.specialist->>'finding' ORDER BY sequence DESC LIMIT 1
            ) finding ON true
            WHERE item.specialist IS NOT NULL
            ON CONFLICT (conversation_id) DO NOTHING
            """
        )
    )

    # Native specialist submissions already had durable author and question IDs.
    # Normalize the receipt keys so replay is checked against the original turn.
    op.execute("""
        UPDATE messages m
        SET thread_input = (m.thread_input - 'actor_id' - 'question_id' - 'status') ||
            jsonb_strip_nulls(jsonb_build_object(
                'author_user_id', m.thread_input->'actor_id',
                'pending_tool_call_id', m.thread_input->'question_id',
                'delivery_status', m.thread_input->'status'
            ))
        FROM specialist_threads t
        WHERE m.conversation_id = t.conversation_id AND m.thread_input ? 'actor_id'
    """)


def _create_specialist_threads(inspector: sa.Inspector) -> None:
    if inspector.has_table("specialist_threads"):
        return
    op.create_table(
        "specialist_threads",
        sa.Column("conversation_id", sa.Uuid(), sa.ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("parent_conversation_id", sa.Uuid(), sa.ForeignKey("conversations.id", ondelete="SET NULL")),
        sa.Column("parent_run_id", sa.Uuid(), sa.ForeignKey("agent_runs.id", ondelete="SET NULL")),
        sa.Column("author_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("resume_user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending"),
        sa.Column("handoff", JSONB()),
        sa.Column("authority", JSONB()),
        sa.Column("checkpoint", JSONB()),
        sa.Column("pending_tool_call_id", sa.Text()),
        sa.Column("pending_question", JSONB()),
        sa.Column("pending_question_message_id", sa.Uuid(), sa.ForeignKey("messages.id", ondelete="SET NULL")),
        sa.Column("finding_message_id", sa.Uuid(), sa.ForeignKey("messages.id", ondelete="SET NULL")),
        sa.Column("receipt_message_id", sa.Uuid(), sa.ForeignKey("messages.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    )
    op.create_index("ix_specialist_threads_parent_conversation_id", "specialist_threads", ["parent_conversation_id"])
    op.create_index("ix_specialist_threads_author_user_id", "specialist_threads", ["author_user_id"])
    op.create_index("ix_specialist_threads_resume_user_id", "specialist_threads", ["resume_user_id"])
    op.create_index("ix_specialist_threads_status", "specialist_threads", ["status"])
    op.create_index(
        "ix_specialist_threads_pending_tool_call_id",
        "specialist_threads",
        ["pending_tool_call_id"],
        postgresql_where=sa.text("pending_tool_call_id IS NOT NULL"),
    )


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    _guard_drained_video_jobs(inspector)
    if "thread_input" not in _columns(inspector, "messages"):
        op.add_column("messages", sa.Column("thread_input", JSONB()))
    if inspector.has_table("conversation_tool_invocations"):
        _normalize_existing_invocations(inspector)
    else:
        _create_invocation_table()
    _ensure_agent_run_step_link(sa.inspect(op.get_bind()))
    _create_specialist_threads(sa.inspect(op.get_bind()))
    _backfill_invocation_history()
    _backfill_specialist_threads(sa.inspect(op.get_bind()))
    _archive_spike_labs(sa.inspect(op.get_bind()))


def downgrade() -> None:
    raise RuntimeError("Restore the pre-cutover snapshot to roll back agent history.")
