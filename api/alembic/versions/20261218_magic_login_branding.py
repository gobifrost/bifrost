"""Bind app branding to a magic login link and join the address lookup migration."""

import sqlalchemy as sa
from alembic import op

revision = "20261218_magic_login_branding"
down_revision = ("20261217_magic_login_label", "20261216_address_lookup")


def upgrade() -> None:
    op.add_column(
        "magic_login_links",
        sa.Column("branding_app_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_magic_login_links_branding_app_id",
        "magic_login_links", "applications", ["branding_app_id"], ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_magic_login_links_branding_app_id", "magic_login_links", ["branding_app_id"])


def downgrade() -> None:
    op.drop_index("ix_magic_login_links_branding_app_id", table_name="magic_login_links")
    op.drop_constraint("fk_magic_login_links_branding_app_id", "magic_login_links", type_="foreignkey")
    op.drop_column("magic_login_links", "branding_app_id")
