"""Keep pending Entra certificate rotations out of exported provider metadata."""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270113_certificate_rotation"
down_revision = "20270112_private_key_jwt_oauth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("oauth_providers", sa.Column("certificate_rotation", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("oauth_providers", "certificate_rotation")
