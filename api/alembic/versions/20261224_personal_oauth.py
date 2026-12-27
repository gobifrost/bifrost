"""Persist isolated personal integration OAuth credentials."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "20261224_personal_oauth"
down_revision = "20261224_connection_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("oauth_tokens", sa.Column("personal_destination", sa.String(64)))
    op.add_column(
        "oauth_tokens",
        sa.Column("personal_field_values", JSONB, nullable=False, server_default="{}"),
    )
    op.create_index(
        "uq_oauth_tokens_personal_provider_org_user",
        "oauth_tokens",
        ["provider_id", "organization_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("personal_destination IS NOT NULL AND user_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_oauth_tokens_personal_provider_org_user", table_name="oauth_tokens")
    op.drop_column("oauth_tokens", "personal_field_values")
    op.drop_column("oauth_tokens", "personal_destination")
