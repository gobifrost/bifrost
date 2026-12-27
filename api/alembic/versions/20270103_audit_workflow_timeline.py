"""Index the audit timeline for a named workflow across all actions.

If an interrupted concurrent build leaves an invalid index, remove it with
DROP INDEX CONCURRENTLY ix_audit_logs_workflow_timeline before retrying.
"""

from alembic import op

revision = "20270103_audit_workflow_timeline"
down_revision = "20270101_routine_triggers"
branch_labels = None
depends_on = None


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
        "CREATE INDEX CONCURRENTLY ix_audit_logs_workflow_timeline "
        "ON audit_logs ((details ->> 'workflow_id'), created_at, id) "
        "WHERE length(details ->> 'workflow_id') = 36"
    )


def downgrade() -> None:
    _run_concurrently("DROP INDEX CONCURRENTLY IF EXISTS ix_audit_logs_workflow_timeline")
