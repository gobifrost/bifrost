"""Persist connector-sent addressed conversation messages."""

import sqlalchemy as sa
from alembic import op


revision = "20261220_agent_sent_receipts"
down_revision = "20261219_address_thread"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_sent_receipts",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column(
            "address_key",
            sa.String(64),
            sa.ForeignKey("agent_conversation_addresses.key", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("external_message_id", sa.String(512), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column(
            "message_id",
            sa.Uuid,
            sa.ForeignKey("messages.id", ondelete="SET NULL"),
            unique=True,
        ),
        sa.UniqueConstraint("address_key", "external_message_id"),
    )


def downgrade() -> None:
    op.drop_table("agent_sent_receipts")
