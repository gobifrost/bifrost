"""Persist addressed-thread read grants and operational status.

Revision ID: 20261222_thread_grants
Revises: 20261221_embed_signed_field
"""

import sqlalchemy as sa
from alembic import op


revision = "20261222_thread_grants"
down_revision = "20261221_embed_signed_field"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_conversation_addresses", sa.Column(
        "status", sa.String(length=16), nullable=False, server_default=sa.text("'open'"),
    ))
    op.add_column("agent_conversation_addresses", sa.Column("assignee_user_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_agent_conversation_addresses_assignee_user_id_users", "agent_conversation_addresses", "users", ["assignee_user_id"], ["id"], ondelete="SET NULL")
    op.create_check_constraint("ck_agent_conversation_addresses_status", "agent_conversation_addresses", "status IN ('open', 'waiting', 'done')")
    op.create_index("ix_agent_conversation_addresses_assignee_user_id", "agent_conversation_addresses", ["assignee_user_id"])
    op.create_table(
        "thread_grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("thread_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("role_id", sa.Uuid(), nullable=True),
        sa.Column("granted_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.CheckConstraint("(user_id IS NULL) <> (role_id IS NULL)", name="ck_thread_grants_one_subject"),
        sa.ForeignKeyConstraint(["thread_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["role_id"], ["roles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["granted_by_user_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("thread_id", "user_id", name="uq_thread_grants_user"),
        sa.UniqueConstraint("thread_id", "role_id", name="uq_thread_grants_role"),
    )
    op.create_index("ix_thread_grants_thread_id", "thread_grants", ["thread_id"])
    op.create_index("ix_thread_grants_user_id", "thread_grants", ["user_id"])
    op.create_index("ix_thread_grants_role_id", "thread_grants", ["role_id"])


def downgrade() -> None:
    op.drop_index("ix_thread_grants_role_id", table_name="thread_grants")
    op.drop_index("ix_thread_grants_user_id", table_name="thread_grants")
    op.drop_index("ix_thread_grants_thread_id", table_name="thread_grants")
    op.drop_table("thread_grants")
    op.drop_index("ix_agent_conversation_addresses_assignee_user_id", table_name="agent_conversation_addresses")
    op.drop_constraint("ck_agent_conversation_addresses_status", "agent_conversation_addresses")
    op.drop_constraint("fk_agent_conversation_addresses_assignee_user_id_users", "agent_conversation_addresses", type_="foreignkey")
    op.drop_column("agent_conversation_addresses", "assignee_user_id")
    op.drop_column("agent_conversation_addresses", "status")
