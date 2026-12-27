"""Replace embed secret hmac_scheme with signed_field.

``signed_field`` NULL means the signature covers all query fields; a field
name means it covers only that field's value. Secrets that signed only
``agent_id`` keep that field. Every other scheme value becomes All Fields.

Revision ID: 20261221_embed_signed_field
Revises: 20261220_agent_sent_receipts
"""

import sqlalchemy as sa
from alembic import op


revision = "20261221_embed_signed_field"
down_revision = "20261220_agent_sent_receipts"
branch_labels = None
depends_on = None

TABLES = ("app_embed_secrets", "form_embed_secrets")


def _columns(table: str) -> sa.TableClause:
    return sa.table(table, sa.column("hmac_scheme"), sa.column("signed_field"))


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("signed_field", sa.String(255), nullable=True))
        secrets = _columns(table)
        op.execute(
            sa.update(secrets)
            .where(secrets.c.hmac_scheme == "halopsa")
            .values(signed_field="agent_id")
        )
        op.drop_column(table, "hmac_scheme")


def downgrade() -> None:
    for table in TABLES:
        op.add_column(
            table,
            sa.Column(
                "hmac_scheme",
                sa.String(32),
                nullable=False,
                server_default="shopify",
            ),
        )
        secrets = _columns(table)
        op.execute(
            sa.update(secrets)
            .where(secrets.c.signed_field.is_not(None))
            .values(hmac_scheme="halopsa")
        )
        op.drop_column(table, "signed_field")
