"""Index the execution history timeline within each workflow.

Revision ID: 20261224_workflow_timeline
Revises: 20261222_usage_metering

Keep the global timeline index for unfiltered history. If a concurrent build
fails, check pg_index.indisvalid before retrying. Remove an invalid index with
DROP INDEX CONCURRENTLY ix_executions_workflow_timeline.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "20261224_workflow_timeline"
down_revision: str | None = "20261222_usage_metering"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _run_concurrently(statement: str) -> None:
    with op.get_context().autocommit_block():
        try:
            op.execute("SET lock_timeout = '5s'")
            op.execute("SET statement_timeout = '30min'")
            op.execute(statement)
        finally:
            op.execute("RESET statement_timeout")
            op.execute("RESET lock_timeout")


def upgrade() -> None:
    _run_concurrently(
        "CREATE INDEX CONCURRENTLY ix_executions_workflow_timeline "
        "ON executions (workflow_id, "
        "COALESCE(started_at, scheduled_at, completed_at, created_at) DESC, id DESC)"
    )


def downgrade() -> None:
    _run_concurrently("DROP INDEX CONCURRENTLY IF EXISTS ix_executions_workflow_timeline")
