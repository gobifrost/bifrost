"""Persist addressed agent turns and their input and reply receipts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261212_agent_intake"
down_revision = "20261211_agent_history_cutover"
branch_labels = None
depends_on = None


_TOPICS = (
    ("8ae97e51-7b07-4b3c-b4ab-3c104ec1139d", "agents.reply"),
    ("0238f928-ceb5-4f30-b55c-eac098205f00", "agents.input_requested"),
)


def upgrade() -> None:
    for source_id, topic in _TOPICS:
        op.get_bind().execute(
            sa.text("""
                INSERT INTO event_sources (id, name, source_type, event_type, is_active, created_by)
                SELECT CAST(:id AS uuid), CAST(:topic AS varchar), 'topic', CAST(:topic AS varchar), true, 'system'
                WHERE NOT EXISTS (
                    SELECT 1 FROM event_sources WHERE source_type = 'topic'
                        AND event_type = CAST(:topic AS varchar) AND solution_id IS NULL
                )
            """),
            {"id": source_id, "topic": topic},
        )
    op.create_table(
        "agent_conversation_addresses",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("conversation_id", sa.Uuid, sa.ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("address", JSONB, nullable=False),
        sa.Column("owner_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_workflow_id", sa.Uuid, sa.ForeignKey("workflows.id", ondelete="SET NULL")),
        sa.Column("organization_id", sa.Uuid, sa.ForeignKey("organizations.id", ondelete="CASCADE")),
    )
    op.create_table(
        "agent_intake_receipts",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("address_key", sa.String(64), sa.ForeignKey("agent_conversation_addresses.key", ondelete="CASCADE"), nullable=False),
        sa.Column("sequence", sa.Integer, nullable=False),
        sa.Column("external_message_id", sa.String(512), nullable=False),
        sa.Column("author_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("respondent_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("run_id", sa.Uuid, sa.ForeignKey("agent_runs.id", ondelete="SET NULL"), unique=True),
        sa.Column("reply_workflow_id", sa.Uuid, sa.ForeignKey("workflows.id", ondelete="SET NULL")),
        sa.Column("reply", sa.Text),
        sa.Column("question", sa.Text),
        sa.Column("continuation_id", sa.Uuid, sa.ForeignKey("agent_intake_receipts.id", ondelete="SET NULL"), unique=True),
        sa.UniqueConstraint("address_key", "external_message_id"),
        sa.UniqueConstraint("address_key", "sequence"),
    )


def downgrade() -> None:
    for source_id, _ in _TOPICS:
        op.get_bind().execute(
            sa.text("DELETE FROM event_sources WHERE id = CAST(:id AS uuid)"), {"id": source_id}
        )
    op.drop_table("agent_intake_receipts")
    op.drop_table("agent_conversation_addresses")
