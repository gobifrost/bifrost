"""Separate template tool catalogs and user grants from organization accounts.

Existing credentials keep their exact consent boundary. A global catalog only
appears on explicit template configuration, never from a historical opt-in.
"""

import sqlalchemy as sa
from alembic import op

revision = "20261229_private_catalogs"
down_revision = "20261228_mcp_chat_identity"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("mcp_connections", "organization_id", nullable=True)
    op.create_index(
        "uq_mcp_template_catalog", "mcp_connections", ["server_id"],
        unique=True, postgresql_where=sa.text("organization_id IS NULL"),
    )
    op.create_check_constraint(
        "ck_mcp_template_private_only", "mcp_connections",
        "organization_id IS NOT NULL OR (use_personal_connections AND NOT available_in_chat "
        "AND NOT available_to_autonomous AND service_oauth_token_id IS NULL "
        "AND assertion_source_id IS NULL AND assertion_resource_url IS NULL "
        "AND server_url_override IS NULL AND connection_field_overrides = '{}'::jsonb)",
    )
    op.create_index(
        "uq_oauth_tokens_personal_provider_user", "oauth_tokens", ["provider_id", "user_id"],
        unique=True, postgresql_where=sa.text(
            "personal_destination IS NOT NULL AND user_id IS NOT NULL AND organization_id IS NULL"
        ),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS (SELECT 1 FROM mcp_connections WHERE organization_id IS NULL) "
        "OR EXISTS (SELECT 1 FROM oauth_tokens WHERE personal_destination IS NOT NULL AND organization_id IS NULL)"
    )):
        raise RuntimeError("Remove private template catalogs and unscoped personal grants before downgrading.")
    op.drop_index("uq_oauth_tokens_personal_provider_user", table_name="oauth_tokens")
    op.drop_constraint("ck_mcp_template_private_only", "mcp_connections", type_="check")
    op.drop_index("uq_mcp_template_catalog", table_name="mcp_connections")
    op.alter_column("mcp_connections", "organization_id", nullable=False)
