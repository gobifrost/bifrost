"""add explicit standalone app connection requirements

Revision ID: 20261227_app_connection_reqs
Revises: 20261226_execution_error_details
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261227_app_connection_reqs"
down_revision = "20261226_execution_error_details"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "applications",
        sa.Column(
            "connection_requirements",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
    )
    op.alter_column("applications", "connection_requirements", server_default=None)


def downgrade() -> None:
    op.drop_column("applications", "connection_requirements")
