"""Persist deploy-derived Solution Python SDK metadata."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision = "20270110_solution_sdk_metadata"
down_revision = "20270109_instance_drain"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("solutions", sa.Column("module_name", sa.String(length=255), nullable=True))
    op.add_column(
        "solutions",
        sa.Column("sdk_exports", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.add_column(
        "solutions",
        sa.Column(
            "sdk_source_hashes", JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
    )
    op.add_column(
        "solutions",
        sa.Column("allow_sdk_access", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_index(
        "ix_solutions_module_name_org_unique",
        "solutions",
        ["module_name", "organization_id"],
        unique=True,
        postgresql_where=sa.text("organization_id IS NOT NULL AND module_name IS NOT NULL"),
    )
    op.create_index(
        "ix_solutions_module_name_global_unique",
        "solutions",
        ["module_name"],
        unique=True,
        postgresql_where=sa.text("organization_id IS NULL AND module_name IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_solutions_module_name_global_unique", table_name="solutions")
    op.drop_index("ix_solutions_module_name_org_unique", table_name="solutions")
    op.drop_column("solutions", "allow_sdk_access")
    op.drop_column("solutions", "sdk_source_hashes")
    op.drop_column("solutions", "sdk_exports")
    op.drop_column("solutions", "module_name")
