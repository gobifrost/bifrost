"""Join the addressed agent intake and static Worker drain revisions."""

revision = "20261213_merge_intake_drain"
down_revision = ("20261212_agent_intake", "20261212_worker_drain_ack")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
