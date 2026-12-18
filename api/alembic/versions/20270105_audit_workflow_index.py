"""Serve access-check workflow reads from the audit workflow timeline.

ix_audit_logs_workflow_timeline (20270103) and ix_audit_logs_access_check_workflow
(20261007) index almost the same entries: nearly every audit entry that names a
workflow is an access check, so every access check was written to both. The
access-check readers now state the timeline's length predicate, which their
equality already implies, so the timeline serves them and the older index is
dropped. A small partial index keeps access-check aggregates over checks that
name no workflow indexed.

If an interrupted concurrent build leaves an invalid index, remove it with
DROP INDEX CONCURRENTLY before retrying.
"""

from alembic import op

revision = "20270105_audit_workflow_index"
down_revision = "20270104_audit_access_rollups"
branch_labels = None
depends_on = None

_CREATE_UNNAMED = (
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_audit_logs_access_check_unnamed "
    "ON audit_logs (created_at, id) "
    "WHERE action = 'access.check' AND (details ->> 'workflow_id') IS NULL"
)
_CREATE_ACCESS_CHECK_WORKFLOW = (
    "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_audit_logs_access_check_workflow "
    "ON audit_logs ((details ->> 'workflow_id'), created_at) WHERE action = 'access.check'"
)


def _run_concurrently(*statements: str) -> None:
    with op.get_context().autocommit_block():
        try:
            op.execute("SET lock_timeout = '5s'")
            op.execute("SET statement_timeout = '30min'")
            for statement in statements:
                op.execute(statement)
        finally:
            op.execute("RESET statement_timeout")
            op.execute("RESET lock_timeout")


def _require_valid_index(index_name: str) -> str:
    # A previous run may have committed the build without recording the revision.
    # IF NOT EXISTS also accepts an invalid build, which cannot replace the old index.
    return f"""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT FROM pg_index
                WHERE indexrelid = to_regclass('{index_name}')
                  AND indrelid = 'audit_logs'::regclass
                  AND indisvalid
            ) THEN
                RAISE EXCEPTION 'Invalid audit index {index_name}'
                    USING HINT = 'Drop the invalid index concurrently before retrying the migration.';
            END IF;
        END;
        $$;
    """


def upgrade() -> None:
    # Build the replacement before dropping, so no read loses its index.
    _run_concurrently(_CREATE_UNNAMED, _require_valid_index("ix_audit_logs_access_check_unnamed"))
    _run_concurrently("DROP INDEX CONCURRENTLY IF EXISTS ix_audit_logs_access_check_workflow")


def downgrade() -> None:
    _run_concurrently(_CREATE_ACCESS_CHECK_WORKFLOW, _require_valid_index("ix_audit_logs_access_check_workflow"))
    _run_concurrently("DROP INDEX CONCURRENTLY IF EXISTS ix_audit_logs_access_check_unnamed")
