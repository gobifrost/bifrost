"""Persist private Chat spaces and personal work-organization state."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261214_chat_spaces"
down_revision = "20261213_merge_intake_drain"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_spaces",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )
    op.create_index(
        "ix_chat_spaces_owner_updated_at",
        "chat_spaces",
        ["owner_id", "updated_at"],
    )
    op.create_table(
        "user_chat_work_preferences",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("revision", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("state", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column(
        "conversations",
        sa.Column(
            "space_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_spaces.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_conversations_space_id", "conversations", ["space_id"])


def downgrade() -> None:
    op.drop_index("ix_conversations_space_id", table_name="conversations")
    op.drop_column("conversations", "space_id")
    op.drop_table("user_chat_work_preferences")
    op.drop_index("ix_chat_spaces_owner_updated_at", table_name="chat_spaces")
    op.drop_table("chat_spaces")
