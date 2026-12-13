"""Persist daily resource activity and logical storage facts for Reporting.

Revision ID: 20261222_usage_metering
Revises: 20261222_run_payload_archive
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20261222_usage_metering"
down_revision = "20261222_run_payload_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "knowledge_storage_daily",
        sa.Column("logical_document_count", sa.BigInteger(), nullable=True),
    )
    op.create_table(
        "resource_activity_daily",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("resource_type", sa.String(length=32), nullable=False),
        sa.Column("resource_id", sa.String(length=255), nullable=False),
        sa.Column("scope_key", sa.String(length=320), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("solution_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("read_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("write_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("open_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("query_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("matched_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "distinct_actor_count", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("last_read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_write_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_open_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "day",
            "resource_type",
            "resource_id",
            "scope_key",
            name="uq_resource_activity_daily_scope",
        ),
    )
    op.create_index(
        "ix_resource_activity_daily_org_day",
        "resource_activity_daily",
        ["organization_id", "day"],
    )
    op.create_index(
        "ix_resource_activity_daily_type_day",
        "resource_activity_daily",
        ["resource_type", "day"],
    )
    op.create_table(
        "resource_activity_actors_daily",
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("resource_type", sa.String(length=32), nullable=False),
        sa.Column("resource_id", sa.String(length=255), nullable=False),
        sa.Column("scope_key", sa.String(length=320), nullable=False),
        sa.Column("actor_fingerprint", sa.String(length=128), nullable=False),
        sa.PrimaryKeyConstraint(
            "day", "resource_type", "resource_id", "scope_key", "actor_fingerprint"
        ),
    )
    op.create_table(
        "usage_metering_flush_receipts",
        sa.Column("batch_token", sa.String(length=32), nullable=False),
        sa.Column("stage_key", sa.String(length=512), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "applied_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("batch_token"),
    )
    op.create_table(
        "table_storage_daily",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("table_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("solution_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "document_count", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column("logical_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "observed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "snapshot_date", "table_id", name="uq_table_storage_daily_table"
        ),
    )
    op.create_index(
        "ix_table_storage_daily_org_date",
        "table_storage_daily",
        ["organization_id", "snapshot_date"],
    )
    op.create_table(
        "file_storage_daily",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("organization_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("solution_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("location", sa.String(length=255), nullable=False),
        sa.Column("file_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("logical_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "observed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_file_storage_daily_org_date",
        "file_storage_daily",
        ["organization_id", "snapshot_date"],
    )
    op.create_index(
        "uq_file_storage_daily_global",
        "file_storage_daily",
        ["snapshot_date", "location"],
        unique=True,
        postgresql_where=sa.text("organization_id IS NULL AND solution_id IS NULL"),
    )
    op.create_index(
        "uq_file_storage_daily_org",
        "file_storage_daily",
        ["snapshot_date", "organization_id", "location"],
        unique=True,
        postgresql_where=sa.text("organization_id IS NOT NULL AND solution_id IS NULL"),
    )
    op.create_index(
        "uq_file_storage_daily_solution",
        "file_storage_daily",
        ["snapshot_date", "solution_id", "location"],
        unique=True,
        postgresql_where=sa.text("solution_id IS NOT NULL"),
    )

    for name, column in (
        ("min_cpu_seconds", sa.Float()),
        ("max_cpu_seconds", sa.Float()),
        ("min_duration_ms", sa.BigInteger()),
        ("max_duration_ms", sa.BigInteger()),
        ("min_peak_memory_bytes", sa.BigInteger()),
        ("measured_cpu", sa.BigInteger()),
        ("measured_memory", sa.BigInteger()),
        ("measured_duration", sa.BigInteger()),
    ):
        op.add_column("workflow_run_daily", sa.Column(name, column, nullable=True))


def downgrade() -> None:
    op.drop_column("knowledge_storage_daily", "logical_document_count")
    for name in (
        "measured_duration",
        "measured_memory",
        "measured_cpu",
        "min_peak_memory_bytes",
        "max_duration_ms",
        "min_duration_ms",
        "max_cpu_seconds",
        "min_cpu_seconds",
    ):
        op.drop_column("workflow_run_daily", name)
    op.drop_table("file_storage_daily")
    op.drop_table("table_storage_daily")
    op.drop_table("usage_metering_flush_receipts")
    op.drop_table("resource_activity_actors_daily")
    op.drop_table("resource_activity_daily")
