"""Persist structured workflow failure recovery details.

Revision ID: 20261226_execution_error_details
Revises: 20261225_solution_conn_kind
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261226_execution_error_details"
down_revision = "20261225_solution_conn_kind"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("executions", sa.Column("error_type", sa.String(length=64)))
    op.add_column("executions", sa.Column("error_details", postgresql.JSONB()))


def downgrade() -> None:
    op.drop_column("executions", "error_details")
    op.drop_column("executions", "error_type")
