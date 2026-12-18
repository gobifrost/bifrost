"""Invalidate Recommended Access summaries once per deleted hour, not per row.

20270104 invalidates a summarized hour from a row trigger, so an archival
batch ran the invalidation function once for every deleted audit entry. A
statement trigger reads the deleted entries from a transition table and
invalidates each distinct hour once, at the same point in the transaction:
after the statement, holding the same shared lock until commit. Inserts and
updates keep the row trigger: the audit writer inserts one entry per statement.
"""

from alembic import op

revision = "20270106_audit_rollup_deletes"
down_revision = "20270105_audit_workflow_index"
branch_labels = None
depends_on = None

_TRIGGER_COLUMNS = "created_at, action, resource_type, execution_id, details"


def _row_function(old_operations: str) -> str:
    return f"""
        CREATE OR REPLACE FUNCTION invalidate_changed_audit_access_rollups() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP IN ({old_operations}) THEN
                IF OLD.action = 'access.check' AND length(OLD.details ->> 'workflow_id') = 36 THEN
                    PERFORM invalidate_audit_access_rollup(OLD.created_at);
                END IF;
            END IF;
            IF TG_OP IN ('INSERT', 'UPDATE') THEN
                IF NEW.action = 'access.check' AND length(NEW.details ->> 'workflow_id') = 36 THEN
                    PERFORM invalidate_audit_access_rollup(NEW.created_at);
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$;
    """


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TRIGGER invalidate_audit_access_rollups ON audit_logs")
    op.execute(_row_function("'UPDATE'"))
    op.execute(f"""
        CREATE TRIGGER invalidate_audit_access_rollups
            AFTER INSERT OR UPDATE OF {_TRIGGER_COLUMNS}
            ON audit_logs FOR EACH ROW EXECUTE FUNCTION invalidate_changed_audit_access_rollups();
    """)
    op.execute("""
        CREATE FUNCTION invalidate_deleted_audit_access_rollups() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM invalidate_audit_access_rollup(hour_start)
            FROM (
                SELECT DISTINCT date_bin('1 hour', created_at, TIMESTAMPTZ '1970-01-01 00:00Z') AS hour_start
                FROM deleted_audit_logs
                WHERE action = 'access.check' AND length(details ->> 'workflow_id') = 36
                ORDER BY hour_start
            ) hours;
            RETURN NULL;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER invalidate_deleted_audit_access_rollups
            AFTER DELETE ON audit_logs REFERENCING OLD TABLE AS deleted_audit_logs
            FOR EACH STATEMENT EXECUTE FUNCTION invalidate_deleted_audit_access_rollups();
    """)
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TRIGGER invalidate_deleted_audit_access_rollups ON audit_logs")
    op.execute("DROP FUNCTION invalidate_deleted_audit_access_rollups()")
    op.execute("DROP TRIGGER invalidate_audit_access_rollups ON audit_logs")
    op.execute(_row_function("'DELETE', 'UPDATE'"))
    op.execute(f"""
        CREATE TRIGGER invalidate_audit_access_rollups
            AFTER INSERT OR DELETE OR UPDATE OF {_TRIGGER_COLUMNS}
            ON audit_logs FOR EACH ROW EXECUTE FUNCTION invalidate_changed_audit_access_rollups();
    """)
    op.execute("RESET lock_timeout")
