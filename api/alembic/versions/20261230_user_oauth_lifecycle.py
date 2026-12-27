"""Delete user grants with their owner instead of making them unowned."""
from alembic import op

revision = "20261230_user_oauth_lifecycle"
down_revision = "20261229_private_catalogs"
branch_labels = None
depends_on = None


def _change_owner_action(action: str) -> None:
    name = "oauth_tokens_user_id_fkey"
    op.drop_constraint(name, "oauth_tokens", type_="foreignkey")
    op.create_foreign_key(name, "oauth_tokens", "users", ["user_id"], ["id"], ondelete=action)


def upgrade() -> None:
    _change_owner_action("CASCADE")


def downgrade() -> None:
    _change_owner_action("SET NULL")
