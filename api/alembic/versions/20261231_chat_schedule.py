"""Personal Chat routines and the User role's scheduling permission."""

import sqlalchemy as sa
from alembic import op

revision = "20261231_chat_schedule"
down_revision = "20261230_user_oauth_lifecycle"
branch_labels = None
depends_on = None

USER_ROLE_ID = "00000000-0000-0000-0000-000000000006"
ADDED_USER_PERMISSIONS = frozenset({"chat.schedule"})


def upgrade() -> None:
    op.add_column(
        "organizations",
        sa.Column(
            "personal_routines_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.create_table(
        "chat_routines",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("cadence", sa.String(16), nullable=False),
        sa.Column("local_time", sa.String(5), nullable=False),
        sa.Column("timezone", sa.String(100), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True)),
        sa.Column(
            "last_run_id",
            sa.Uuid(),
            sa.ForeignKey("agent_runs.id", ondelete="SET NULL"),
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
    )
    op.create_index(
        "ix_chat_routines_owner", "chat_routines", ["owner_id", "organization_id"]
    )
    op.create_index("ix_chat_routines_due", "chat_routines", ["next_run_at"])
    for permission in ADDED_USER_PERMISSIONS:
        op.get_bind().execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission) VALUES (:role, :permission) ON CONFLICT DO NOTHING"
            ),
            {"role": USER_ROLE_ID, "permission": permission},
        )


def downgrade() -> None:
    op.get_bind().execute(
        sa.text("DELETE FROM role_permissions WHERE permission = 'chat.schedule'")
    )
    op.drop_table("chat_routines")
    op.drop_column("organizations", "personal_routines_enabled")
