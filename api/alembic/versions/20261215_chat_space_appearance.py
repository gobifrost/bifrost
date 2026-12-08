"""Persist the visual appearance selected for private Chat spaces."""

import sqlalchemy as sa
from alembic import op


revision = "20261215_chat_space_appearance"
down_revision = "20261214_chat_spaces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "chat_spaces",
        sa.Column(
            "appearance",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'folder'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("chat_spaces", "appearance")
