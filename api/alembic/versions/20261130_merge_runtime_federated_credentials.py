"""Merge execution runtime and federated credential migrations."""

revision = "20261130_runtime_fed_merge"
down_revision = ("20261127_runtime_links_merge", "20261128_federated_credentials")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
