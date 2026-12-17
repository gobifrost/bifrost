"""Portable fields and local values for Integration and MCP connections."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261224_connection_fields"
down_revision = "20270102_chat_source_styles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("integrations", "mcp_servers"):
        op.add_column(table, sa.Column("connection_fields", JSONB, nullable=False, server_default="[]"))
        op.add_column(table, sa.Column("allow_personal_connections", sa.Boolean, nullable=False, server_default=sa.false()))
    # Existing authorization-code servers already allowed per-user delegation.
    op.execute("""UPDATE mcp_servers SET allow_personal_connections = true
                  WHERE oauth_provider_id IN (SELECT id FROM oauth_providers
                                              WHERE oauth_flow_type = 'authorization_code')""")
    for table in ("integration_mappings", "mcp_connections"):
        op.add_column(table, sa.Column("connection_field_overrides", JSONB, nullable=False, server_default="{}"))
    op.add_column("mcp_servers", sa.Column("logo_thumbnail_data", sa.LargeBinary))
    op.add_column("mcp_servers", sa.Column("logo_thumbnail_content_type", sa.String(50)))
    op.add_column("mcp_servers", sa.Column("logo_thumbnail_version", sa.String(64)))
    op.add_column("mcp_servers", sa.Column("logo_uploaded", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("oauth_tokens", sa.Column("mcp_destination", sa.String(64)))
    op.add_column("oauth_tokens", sa.Column("mcp_field_values", JSONB, nullable=False, server_default="{}"))


def downgrade() -> None:
    for column in ("mcp_field_values", "mcp_destination"):
        op.drop_column("oauth_tokens", column)
    for column in ("logo_uploaded", "logo_thumbnail_version", "logo_thumbnail_content_type", "logo_thumbnail_data"):
        op.drop_column("mcp_servers", column)
    for table in ("integration_mappings", "mcp_connections"):
        op.drop_column(table, "connection_field_overrides")
    for table in ("integrations", "mcp_servers"):
        op.drop_column(table, "allow_personal_connections")
        op.drop_column(table, "connection_fields")
