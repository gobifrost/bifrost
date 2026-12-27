"""distinguish solution integration and MCP connection declarations

Revision ID: 20261225_solution_conn_kind
Revises: 20261224_personal_oauth
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20261225_solution_conn_kind"
down_revision = "20261224_personal_oauth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "solution_connection_schema",
        sa.Column(
            "kind",
            sa.String(length=32),
            nullable=False,
            server_default="integration",
        ),
    )
    op.add_column(
        "solution_connection_schema",
        sa.Column(
            "app_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
    )
    op.drop_index(
        "ix_solution_connection_schema_sol_name_unique",
        table_name="solution_connection_schema",
    )
    op.create_index(
        "ix_solution_connection_schema_sol_kind_name_unique",
        "solution_connection_schema",
        ["solution_id", "kind", "integration_name"],
        unique=True,
    )
    op.alter_column("solution_connection_schema", "app_ids", server_default=None)
    op.alter_column("solution_connection_schema", "kind", server_default=None)


def downgrade() -> None:
    op.drop_index(
        "ix_solution_connection_schema_sol_kind_name_unique",
        table_name="solution_connection_schema",
    )
    op.create_index(
        "ix_solution_connection_schema_sol_name_unique",
        "solution_connection_schema",
        ["solution_id", "integration_name"],
        unique=True,
    )
    op.drop_column("solution_connection_schema", "app_ids")
    op.drop_column("solution_connection_schema", "kind")
