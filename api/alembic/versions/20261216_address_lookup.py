"""Index scoped external-address lookups while retaining existing receipt references."""

from alembic import op

revision = "20261216_address_lookup"
down_revision = "20261215_chat_space_appearance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_agent_addresses_value", "agent_conversation_addresses", ["address"], postgresql_using="hash")


def downgrade() -> None:
    op.drop_index("ix_agent_addresses_value", table_name="agent_conversation_addresses")
