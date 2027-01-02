"""Bound existing sessions once and preserve earlier refresh expirations."""
from pathlib import Path

from alembic import op

revision = "20270114_session_deadline"
down_revision = "20270114_audit_perm_evidence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Stop before modifying the session registry if this installation needs review.
    # The account migration repeats this check under lock to cover concurrent edits.
    review = Path(__file__).with_name("20270114_reconcile_admin_membership.sql").read_text(encoding="utf-8")
    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS ({review}) THEN
            RAISE EXCEPTION 'Organization-less human accounts require explicit review before migration';
          END IF;
        END $$
    """)
    # Both revisions run in one transaction. Take the final users lock before
    # touching sessions, in the same order as sign-in and refresh. Avoid a
    # later lock upgrade while an old issuer is waiting on the registry.
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        ALTER TABLE human_auth_sessions ADD COLUMN absolute_expires_at timestamptz
        NOT NULL DEFAULT (CURRENT_TIMESTAMP + interval '720 hours')
    """)
    op.execute("""
        UPDATE human_auth_sessions SET expires_at = absolute_expires_at
        WHERE expires_at > absolute_expires_at
    """)
    # Only pre-upgrade issuers omit the deadline. Never give them a sliding default.
    op.execute("ALTER TABLE human_auth_sessions ALTER COLUMN absolute_expires_at DROP DEFAULT")
    # Guard the deadline even if a previous writer attempts a sliding extension.
    op.execute("""
        CREATE FUNCTION bound_human_refresh() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' AND NEW.absolute_expires_at IS NULL THEN
                -- Legacy writes omit the source session, even for derived grants.
                -- Bound them by the transition deadline and any earlier source.
                SELECT LEAST(TG_ARGV[0]::timestamptz, min(absolute_expires_at))
                  INTO NEW.absolute_expires_at
                  FROM human_auth_sessions
                 WHERE user_id = NEW.user_id AND revoked_at IS NULL
                   AND expires_at > CURRENT_TIMESTAMP;
                IF NEW.absolute_expires_at <= clock_timestamp() THEN
                    RAISE EXCEPTION 'Legacy session issuer expired. Upgrade the API before issuing sessions.';
                END IF;
            END IF;
            NEW.expires_at := LEAST(NEW.expires_at, NEW.absolute_expires_at);
            RETURN NEW;
        END $$
    """)
    op.execute("""
        DO $$ BEGIN
            EXECUTE format(
                'CREATE TRIGGER bound_human_refresh BEFORE INSERT OR UPDATE OF expires_at, absolute_expires_at
                 ON human_auth_sessions FOR EACH ROW EXECUTE FUNCTION bound_human_refresh(%L)',
                CURRENT_TIMESTAMP + interval '720 hours'
            );
        END $$
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER bound_human_refresh ON human_auth_sessions")
    op.execute("DROP FUNCTION bound_human_refresh()")
    op.drop_column("human_auth_sessions", "absolute_expires_at")
