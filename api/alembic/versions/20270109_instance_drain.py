"""Record each API replica's acknowledgement of the current drain."""
import sqlalchemy as sa
from alembic import op

revision = "20270109_instance_drain"
down_revision = "20270108_signed_embed_execution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("scheduler_replicas", sa.Column("drain_ack", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("scheduler_replicas", "drain_ack")
