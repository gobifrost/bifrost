"""Persist the static worker's drain acknowledgement."""

import sqlalchemy as sa
from alembic import op

revision = "20261212_worker_drain_ack"
down_revision = "20261211_agent_history_cutover"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "execution_workers",
        sa.Column("drain_acknowledged_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("execution_workers", "drain_acknowledged_at")
