"""Keep held agent admission identity separate from execution authority.

Revision ID: 20261224_held_agent_provenance
Revises: 20261222_run_payload_archive
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261224_held_agent_provenance"
down_revision = "20261222_run_payload_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("holding_user_id", sa.Uuid(), nullable=True))
    op.add_column("agent_runs", sa.Column("holding_workflow_id", sa.Uuid(), nullable=True))
    op.add_column(
        "agent_runs", sa.Column("held_dispatch_context", postgresql.JSONB(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("agent_runs", "held_dispatch_context")
    op.drop_column("agent_runs", "holding_workflow_id")
    op.drop_column("agent_runs", "holding_user_id")
