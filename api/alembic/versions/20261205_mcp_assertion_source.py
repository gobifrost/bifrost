"""Bind MCP connections to deployment-owned OAuth assertion sources."""

import sqlalchemy as sa
from alembic import op

revision = "20261205_mcp_assertion_source"
down_revision = "20261203_role_inclusions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mcp_connections", sa.Column("assertion_source_id", sa.String(100), nullable=True))
    op.add_column("mcp_connections", sa.Column("assertion_resource_url", sa.String(2048), nullable=True))


def downgrade() -> None:
    from sqlalchemy import text

    if op.get_bind().execute(text(
        "SELECT EXISTS (SELECT 1 FROM mcp_connections WHERE assertion_source_id IS NOT NULL)"
    )).scalar():
        raise RuntimeError("Switch MCP connections back to client secrets before removing assertion support.")
    op.drop_column("mcp_connections", "assertion_resource_url")
    op.drop_column("mcp_connections", "assertion_source_id")
