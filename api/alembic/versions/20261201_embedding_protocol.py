"""Store the API format selected for embeddings."""

import sqlalchemy as sa
from alembic import op

revision = "20261201_embedding_protocol"
down_revision = "20261130_knowledge_images"
branch_labels = None
depends_on = None

_CONSTRAINT = "ck_ai_embedding_configs_protocol"


def upgrade() -> None:
    op.add_column(
        "ai_embedding_configs",
        sa.Column("protocol", sa.String(30), server_default="openai", nullable=False),
    )
    op.create_check_constraint(
        _CONSTRAINT,
        "ai_embedding_configs",
        "protocol IN ('openai', 'openai_input_type', 'cohere')",
    )


def downgrade() -> None:
    op.drop_constraint(_CONSTRAINT, "ai_embedding_configs", type_="check")
    op.drop_column("ai_embedding_configs", "protocol")
