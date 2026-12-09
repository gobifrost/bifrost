"""Store the issuer's optional confirmation label with a magic link."""

import sqlalchemy as sa
from alembic import op

revision = "20261217_magic_login_label"
down_revision = "20261216_magic_login_links"


def upgrade() -> None:
    op.add_column("magic_login_links", sa.Column("display_name", sa.String(80), nullable=True))


def downgrade() -> None:
    op.drop_column("magic_login_links", "display_name")
