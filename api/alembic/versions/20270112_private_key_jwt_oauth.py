"""Add private_key_jwt client-auth configuration to OAuth providers.

Revision ID: 20270112_private_key_jwt_oauth
Revises: 20270111_agent_knowledge_writes
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "20270112_private_key_jwt_oauth"
down_revision: str | None = "20270111_agent_knowledge_writes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "oauth_providers",
        sa.Column(
            "token_endpoint_auth_method",
            sa.String(length=50),
            nullable=False,
            server_default="client_secret_post",
        ),
    )
    op.add_column(
        "oauth_providers", sa.Column("encrypted_private_key", sa.LargeBinary(), nullable=True)
    )
    op.add_column("oauth_providers", sa.Column("certificate", sa.Text(), nullable=True))
    op.add_column(
        "oauth_providers",
        sa.Column(
            "signing_algorithm", sa.String(length=10), nullable=False, server_default="RS256"
        ),
    )
    op.add_column("oauth_providers", sa.Column("key_id", sa.String(length=255), nullable=True))
    op.add_column(
        "oauth_providers", sa.Column("assertion_audience", sa.String(length=500), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("oauth_providers", "assertion_audience")
    op.drop_column("oauth_providers", "key_id")
    op.drop_column("oauth_providers", "signing_algorithm")
    op.drop_column("oauth_providers", "certificate")
    op.drop_column("oauth_providers", "encrypted_private_key")
    op.drop_column("oauth_providers", "token_endpoint_auth_method")
