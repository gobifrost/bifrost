"""Allow forms to opt in to execution details after signed embed submission."""

import sqlalchemy as sa
from alembic import op

revision = "20270108_signed_embed_execution"
down_revision = "20270107_audit_rollup_lock_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "forms",
        sa.Column(
            "show_execution_after_signed_embed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade() -> None:
    op.drop_column("forms", "show_execution_after_signed_embed")
