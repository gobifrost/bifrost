"""Index the external thread address while retaining historical receipt fingerprints."""

from alembic import op
import sqlalchemy as sa

revision = "20261219_address_thread"
down_revision = "20261218_magic_login_branding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_agent_addresses_thread", "agent_conversation_addresses",
                    [sa.text("(address - 'connection_id'::text)")], postgresql_using="hash")
    op.drop_index("ix_agent_addresses_value", table_name="agent_conversation_addresses")


def downgrade() -> None:
    op.create_index("ix_agent_addresses_value", "agent_conversation_addresses", ["address"], postgresql_using="hash")
    op.drop_index("ix_agent_addresses_thread", table_name="agent_conversation_addresses")
