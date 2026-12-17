"""Store exact Recommended Access summaries for completed audit hours."""

from alembic import op

revision = "20270104_audit_access_rollups"
down_revision = "20270103_audit_workflow_timeline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        CREATE TABLE audit_access_rollup_hours (
            hour_start timestamptz PRIMARY KEY
        );
    """)
    op.execute("""
        CREATE TABLE audit_access_rollups (
            hour_start timestamptz NOT NULL
                REFERENCES audit_access_rollup_hours(hour_start) ON DELETE CASCADE,
            workflow_id varchar(36) NOT NULL,
            actions jsonb NOT NULL,
            execution_ids uuid[] NOT NULL,
            PRIMARY KEY (hour_start, workflow_id)
        );
    """)
    op.execute("""
        CREATE FUNCTION audit_access_rollup_lock_key(hour_start timestamptz) RETURNS bigint
        LANGUAGE sql IMMUTABLE STRICT
        RETURN hashtextextended(
            'bifrost:audit_access_rollup:' || extract(epoch FROM hour_start)::bigint::text, 0
        );
    """)
    op.execute("""
        CREATE FUNCTION invalidate_audit_access_rollup(changed_at timestamptz) RETURNS void
        LANGUAGE plpgsql AS $$
        DECLARE
            bucket timestamptz;
        BEGIN
            IF NOT isfinite(changed_at) THEN
                RETURN;
            END IF;
            bucket := date_bin('1 hour', changed_at, TIMESTAMPTZ '1970-01-01 00:00Z');
            -- Hold a shared lock even if this hour has never been summarized:
            -- it prevents a builder from missing this uncommitted source row.
            PERFORM pg_advisory_xact_lock_shared(audit_access_rollup_lock_key(bucket));
            DELETE FROM audit_access_rollup_hours WHERE hour_start = bucket;
        END;
        $$;
    """)
    op.execute("""
        CREATE FUNCTION invalidate_changed_audit_access_rollups() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP IN ('DELETE', 'UPDATE') THEN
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
    """)
    op.execute("""
        CREATE TRIGGER invalidate_audit_access_rollups
            AFTER INSERT OR DELETE OR UPDATE OF created_at, action, resource_type, execution_id, details
            ON audit_logs FOR EACH ROW EXECUTE FUNCTION invalidate_changed_audit_access_rollups();
    """)
    op.execute("""
        CREATE FUNCTION truncate_audit_access_rollups() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM audit_access_rollup_hours;
            RETURN NULL;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER truncate_audit_access_rollups
            AFTER TRUNCATE ON audit_logs FOR EACH STATEMENT EXECUTE FUNCTION truncate_audit_access_rollups();
    """)

    op.execute("RESET lock_timeout")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("DROP TRIGGER truncate_audit_access_rollups ON audit_logs")
    op.execute("DROP TRIGGER invalidate_audit_access_rollups ON audit_logs")
    op.execute("DROP FUNCTION truncate_audit_access_rollups()")
    op.execute("DROP FUNCTION invalidate_changed_audit_access_rollups()")
    op.execute("DROP FUNCTION invalidate_audit_access_rollup(timestamptz)")
    op.execute("DROP FUNCTION audit_access_rollup_lock_key(timestamptz)")
    op.execute("DROP TABLE audit_access_rollups")
    op.execute("DROP TABLE audit_access_rollup_hours")
    op.execute("RESET lock_timeout")
