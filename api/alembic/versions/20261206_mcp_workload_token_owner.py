"""Bind workload-issued MCP access tokens to their owning connections."""

import sqlalchemy as sa
from alembic import op

revision = "20261206_mcp_workload_owner"
down_revision = "20261205_mcp_assertion_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("oauth_tokens", sa.Column("mcp_workload_owner_id", sa.Uuid(), nullable=True))
    op.execute("""
        UPDATE oauth_tokens AS token
        SET mcp_workload_owner_id = owner.id
        FROM (
            SELECT DISTINCT ON (service_oauth_token_id) id, service_oauth_token_id
            FROM mcp_connections
            WHERE assertion_source_id IS NOT NULL AND service_oauth_token_id IS NOT NULL
            ORDER BY service_oauth_token_id, id
        ) AS owner
        WHERE token.id = owner.service_oauth_token_id
    """)
    op.create_index("ix_oauth_tokens_mcp_workload_owner_id", "oauth_tokens", ["mcp_workload_owner_id"])
    op.create_foreign_key(
        "fk_oauth_token_mcp_workload_owner", "oauth_tokens", "mcp_connections",
        ["mcp_workload_owner_id"], ["id"], ondelete="CASCADE",
    )


def downgrade() -> None:
    if op.get_bind().execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM oauth_tokens WHERE mcp_workload_owner_id IS NOT NULL)"
    )).scalar():
        raise RuntimeError("Disconnect workload identities before downgrading.")
    op.drop_constraint("fk_oauth_token_mcp_workload_owner", "oauth_tokens", type_="foreignkey")
    op.drop_index("ix_oauth_tokens_mcp_workload_owner_id", table_name="oauth_tokens")
    op.drop_column("oauth_tokens", "mcp_workload_owner_id")
