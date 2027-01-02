"""Add permission evidence to rebuildable hourly access summaries."""

from alembic import op

revision = "20270114_audit_perm_evidence"
down_revision = "20270113_certificate_rotation"
branch_labels = None
depends_on = None

_TRIGGER_COLUMNS = "created_at, action, resource_type, execution_id, details"


def _replace_update_trigger(columns: str) -> None:
    op.execute("DROP TRIGGER invalidate_audit_access_rollups ON audit_logs")
    op.execute(f"""
        CREATE TRIGGER invalidate_audit_access_rollups
            AFTER INSERT OR UPDATE OF {columns}
            ON audit_logs FOR EACH ROW EXECUTE FUNCTION invalidate_changed_audit_access_rollups()
    """)


def upgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    op.execute("""
        ALTER TABLE audit_access_rollup_hours
        ADD COLUMN permission_evidence_ready boolean NOT NULL DEFAULT false
    """)
    op.execute("""
        ALTER TABLE audit_access_rollups
        ADD COLUMN permission_evidence text[] NOT NULL DEFAULT '{}'
    """)
    _replace_update_trigger(f"{_TRIGGER_COLUMNS}, outcome")
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    _replace_update_trigger(_TRIGGER_COLUMNS)
    op.drop_column("audit_access_rollups", "permission_evidence")
    op.drop_column("audit_access_rollup_hours", "permission_evidence_ready")
    op.execute("RESET lock_timeout")
