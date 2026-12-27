"""Let PostgreSQL inline the hourly audit rollup lock key.

EXTRACT(epoch FROM timestamptz) is marked STABLE in PostgreSQL. Declaring
its SQL wrapper IMMUTABLE prevents inlining on every named access check.
Only change the planner metadata so writers and builders still take the
same transaction locks, including during an upgrade.
"""

from alembic import op

revision = "20270107_audit_rollup_lock_key"
down_revision = "20270106_audit_rollup_deletes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER FUNCTION audit_access_rollup_lock_key(timestamptz) STABLE")


def downgrade() -> None:
    op.execute("ALTER FUNCTION audit_access_rollup_lock_key(timestamptz) IMMUTABLE")
