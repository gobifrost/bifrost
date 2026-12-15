"""Record the deploy authorization for Solution platform subscriptions."""
import sqlalchemy as sa
from alembic import op

revision = "20261225_platform_topic_auth"
down_revision = "20261224_workflow_timeline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "event_subscriptions",
        sa.Column("platform_topic_authorized", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("event_subscriptions", "platform_topic_authorized")
