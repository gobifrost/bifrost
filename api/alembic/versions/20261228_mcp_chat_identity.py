"""Preserve each organization's explicit shared Chat identity on upgrade."""
import sqlalchemy as sa
from alembic import op

revision = "20261228_mcp_chat_identity"
down_revision = "20261227_app_connection_reqs"
branch_labels = None
depends_on = None


# An existing personal grant takes priority. Never use a shared credential
# to recover a user's missing or expired grant on a mixed connection.
PRESERVE_SHARED_CHAT = """
        UPDATE mcp_connections AS c SET use_personal_connections = false
        FROM mcp_servers s JOIN oauth_providers p ON p.id = s.oauth_provider_id
        WHERE s.id = c.server_id AND p.oauth_flow_type = 'authorization_code'
          AND c.available_in_chat AND c.service_oauth_token_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM user_mcp_credentials u WHERE u.connection_id = c.id)
    """


def upgrade() -> None:
    op.add_column("mcp_connections", sa.Column(
        "use_personal_connections", sa.Boolean(), nullable=False, server_default=sa.true(),
    ))
    op.add_column("mcp_connections", sa.Column(
        "token_endpoint_auth_method", sa.String(32), nullable=False, server_default="client_secret_post",
    ))
    op.execute(PRESERVE_SHARED_CHAT)
    op.execute("""
        UPDATE mcp_connections SET token_endpoint_auth_method = 'none'
        WHERE encrypted_client_secret = '' AND assertion_source_id IS NULL
          AND client_id LIKE 'https://%/api/mcp/oauth/client-metadata.json'
    """)


def downgrade() -> None:
    op.drop_column("mcp_connections", "token_endpoint_auth_method")
    op.drop_column("mcp_connections", "use_personal_connections")
