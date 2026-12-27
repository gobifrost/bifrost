"""Allow personal routines to target a Chat agent and a specific date."""

import sqlalchemy as sa
from alembic import op

revision = "20270101_routine_triggers"
down_revision = "20261231_chat_schedule"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("chat_routines", sa.Column("run_date", sa.Date()))
    op.add_column("chat_routines", sa.Column("ended_at", sa.DateTime(timezone=True)))
    op.add_column(
        "chat_routines",
        sa.Column(
            "agent_id", sa.Uuid(), sa.ForeignKey("agents.id", ondelete="CASCADE")
        ),
    )


def downgrade() -> None:
    # The older scheduler cannot interpret these schedules. Preserve the chats.
    op.execute(
        "DELETE FROM chat_routines WHERE agent_id IS NOT NULL OR cadence IN ('once', 'hourly')"
    )
    for column in ("agent_id", "ended_at", "run_date"):
        op.drop_column("chat_routines", column)
