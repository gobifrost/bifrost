"""Persist explicitly configured agent knowledge write destinations."""

import sqlalchemy as sa
from alembic import op


revision = "20270111_agent_knowledge_writes"
down_revision = "20270110_solution_sdk_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "agents",
        sa.Column(
            "knowledge_write_destinations",
            sa.ARRAY(sa.String()),
            nullable=False,
            server_default="{}",
        ),
    )
    op.add_column(
        "agents",
        sa.Column(
            "allow_knowledge_namespace_creation",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "agent_conversation_addresses",
        sa.Column("private_memory_user_id", sa.Uuid(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("agent_conversation_addresses", "private_memory_user_id")
    op.drop_column("agents", "allow_knowledge_namespace_creation")
    op.drop_column("agents", "knowledge_write_destinations")
