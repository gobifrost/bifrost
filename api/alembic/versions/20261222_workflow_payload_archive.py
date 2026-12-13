"""Add verified workflow payload archive catalog and execution locator.

Revision ID: 20261222_run_payload_archive
Revises: 20261221_embed_signed_field

Archive policy is intentionally not seeded: payload moves stay disabled until
an administrator explicitly enables ``payload_days``.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261222_run_payload_archive"
down_revision = "20261221_embed_signed_field"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "payload_archive_segments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("object_key", sa.String(512), nullable=False),
        sa.Column("schema_version", sa.SmallInteger(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("first_completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("last_execution_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), server_default=sa.text("NOW()"), nullable=False),
        sa.Column("platform_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.UniqueConstraint("object_key"),
    )
    op.create_index(
        "ix_payload_archive_segments_org_day",
        "payload_archive_segments",
        ["organization_id", "day"],
    )
    op.create_index(
        "ix_payload_archive_segments_last_completed",
        "payload_archive_segments",
        ["last_completed_at"],
    )
    op.alter_column("executions", "parameters", existing_type=postgresql.JSONB(), nullable=True)
    op.add_column("executions", sa.Column("payload_archive_id", postgresql.UUID(as_uuid=True), nullable=True))
    # The old NOT NULL column already enforces this for existing rows.
    # Avoid scanning historical payloads under the schema lock on upgrade.
    op.create_check_constraint(
        "ck_execution_payload_location", "executions",
        "(payload_archive_id IS NULL AND parameters IS NOT NULL) OR "
        "(payload_archive_id IS NOT NULL AND parameters IS NULL AND result IS NULL "
        "AND variables IS NULL AND execution_context IS NULL)",
        postgresql_not_valid=True,
    )
    op.create_index(
        "ix_executions_payload_archive",
        "executions",
        ["payload_archive_id"],
        postgresql_where=sa.text("payload_archive_id IS NOT NULL"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM payload_archive_segments)")):
        raise RuntimeError("Cannot remove payload archives while retained segments still exist.")
    op.drop_constraint("ck_execution_payload_location", "executions", type_="check")
    op.drop_index("ix_executions_payload_archive", table_name="executions")
    op.drop_column("executions", "payload_archive_id")
    op.alter_column("executions", "parameters", existing_type=postgresql.JSONB(), nullable=False)
    op.drop_table("payload_archive_segments")
