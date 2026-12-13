"""Bind addressed turns to already recorded messages without rewriting history."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261223_thread_binding"
down_revision = "20261222_thread_grants"
branch_labels = None
depends_on = None


def _author_reference(ondelete: str) -> None:
    name = "agent_intake_receipts_author_id_fkey"
    op.drop_constraint(name, "agent_intake_receipts", type_="foreignkey")
    op.create_foreign_key(
        name, "agent_intake_receipts", "users", ["author_id"], ["id"], ondelete=ondelete
    )


def upgrade() -> None:
    # Keep the replay barrier after a verified sender's account is deleted.
    _author_reference("SET NULL")
    # Preserve the reference even after retention removes a question. An
    # expired answer must never become a new, independent agent invocation.
    op.add_column("agent_sent_receipts", sa.Column("input_request_id", sa.Uuid()))
    op.alter_column("agent_intake_receipts", "author_id", nullable=True)
    op.add_column("agent_intake_receipts", sa.Column("author_grant", JSONB()))
    op.add_column(
        "agent_intake_receipts",
        sa.Column(
            "message_id",
            sa.Uuid,
            sa.ForeignKey("messages.id", ondelete="SET NULL"),
        ),
    )
    op.create_unique_constraint(
        "uq_intake_message", "agent_intake_receipts", ["message_id"]
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM agent_intake_receipts WHERE message_id IS NOT NULL "
            "OR author_grant IS NOT NULL OR author_id IS NULL) "
            "OR EXISTS (SELECT 1 FROM agent_sent_receipts WHERE input_request_id IS NOT NULL)"
        )
    ):
        raise RuntimeError(
            "Restore the pre-cutover backup to preserve message bindings"
        )
    _author_reference("CASCADE")
    op.drop_column("agent_sent_receipts", "input_request_id")
    op.drop_constraint("uq_intake_message", "agent_intake_receipts", type_="unique")
    op.drop_column("agent_intake_receipts", "message_id")
    op.drop_column("agent_intake_receipts", "author_grant")
    op.alter_column("agent_intake_receipts", "author_id", nullable=False)
