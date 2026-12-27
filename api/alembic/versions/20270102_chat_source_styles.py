"""Persist the presentation of each connector's subject independently of routing."""

import sqlalchemy as sa
from alembic import op

revision = "20270102_chat_source_styles"
down_revision = "20261225_platform_topic_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chat_source_styles",
        sa.Column("organization_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("subject", sa.String(256), primary_key=True),
        sa.Column("label", sa.String(60)),
        sa.Column("icon", sa.String(24)),
        sa.Column("color", sa.String(24)),
    )


def downgrade() -> None:
    op.drop_table("chat_source_styles")
