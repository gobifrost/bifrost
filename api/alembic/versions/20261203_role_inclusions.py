"""Store direct role inclusions and invalidate authority on graph changes."""

import sqlalchemy as sa
from alembic import op

revision = "20261203_role_inclusions"
down_revision = "20261201_embedding_protocol"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "role_inclusions",
        sa.Column("role_id", sa.Uuid(), sa.ForeignKey("roles.id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("included_role_id", sa.Uuid(), sa.ForeignKey("roles.id", ondelete="RESTRICT"), primary_key=True),
        sa.CheckConstraint("role_id <> included_role_id", name="ck_role_inclusions_distinct"),
    )
    op.create_index("ix_role_inclusions_included_role_id", "role_inclusions", ["included_role_id"])
    op.execute("""
        CREATE CONSTRAINT TRIGGER authz_epoch_ins AFTER INSERT ON role_inclusions
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION authz_epoch_bump_trigger()
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER authz_epoch_upd AFTER UPDATE ON role_inclusions
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
        WHEN (to_jsonb(OLD) IS DISTINCT FROM to_jsonb(NEW)) EXECUTE FUNCTION authz_epoch_bump_trigger()
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER authz_epoch_del AFTER DELETE ON role_inclusions
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION authz_epoch_bump_trigger()
    """)
    op.execute("""
        CREATE TRIGGER authz_epoch_truncate AFTER TRUNCATE ON role_inclusions
        FOR EACH STATEMENT EXECUTE FUNCTION authz_epoch_bump_trigger()
    """)


def downgrade() -> None:
    op.drop_table("role_inclusions")
    op.execute("SELECT authz_epoch_bump_once()")
