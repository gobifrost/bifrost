"""Keep existing Solution refs unchanged and require explicit auto-deploy opt-in."""

from alembic import op
import sqlalchemy as sa

revision = "20261225_solution_delivery"
down_revision = "20261224_workflow_timeline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("solutions", sa.Column("git_tracking", sa.String(24), nullable=False, server_default="ref"))
    op.add_column("solutions", sa.Column("git_auto_deploy", sa.String(16), nullable=False, server_default="off"))
    op.add_column("solutions", sa.Column("git_auto_deploy_user_id", sa.Uuid(), nullable=True))
    op.add_column("solutions", sa.Column("git_last_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("solutions", sa.Column("git_deployed_sha", sa.String(64), nullable=True))


def downgrade() -> None:
    for name in ("git_deployed_sha", "git_last_checked_at", "git_auto_deploy_user_id", "git_auto_deploy", "git_tracking"):
        op.drop_column("solutions", name)
