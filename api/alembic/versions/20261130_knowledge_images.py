"""Store knowledge attachment references and keep generated text out of source reads."""

import sqlalchemy as sa
from alembic import op

revision = "20261130_knowledge_images"
down_revision = "20261128_federated_credentials"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("knowledge_store", sa.Column("source_content_length", sa.Integer()))
    op.create_table(
        "knowledge_images",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "document_id", sa.Uuid(),
            sa.ForeignKey("knowledge_store.id", ondelete="SET NULL"),
        ),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("filename", sa.String(200), nullable=False),
        sa.Column("content_type", sa.String(32), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_knowledge_images_document_id", "knowledge_images", ["document_id"])


def downgrade() -> None:
    op.drop_table("knowledge_images")
    op.drop_column("knowledge_store", "source_content_length")
