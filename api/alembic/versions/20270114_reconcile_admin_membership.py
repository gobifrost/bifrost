"""Require a home organization for people and reconcile legacy admin flags."""

from pathlib import Path

from alembic import op

revision = "20270114_reconcile_admin"
down_revision = "20270114_session_deadline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Prevent an old application instance from inserting a Global person while
    # the legacy records are assessed and the replacement check is installed.
    op.execute("LOCK TABLE users, user_roles, user_role_boundaries, role_permissions, identity_provider_users IN SHARE ROW EXCLUSIVE MODE")
    review_query = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    op.execute(f"""
        DO $$ BEGIN
          IF EXISTS (
            {review_query}
          ) THEN
            RAISE EXCEPTION 'Organization-less human accounts require explicit review before migration';
          END IF;
        END $$
    """)
    op.execute("""
        UPDATE users SET organization_id = '00000000-0000-0000-0000-000000000002'::uuid
        WHERE organization_id IS NULL AND NOT is_system AND identity_kind IS NULL
    """)
    op.execute("""
        UPDATE users u SET is_superuser = false
        WHERE u.is_superuser AND NOT u.is_system AND u.identity_kind IS NULL
          AND NOT EXISTS (
            SELECT 1 FROM user_roles ur
            WHERE ur.user_id = u.id
              AND ur.role_id = '00000000-0000-0000-0000-000000000005'::uuid
          )
    """)
    op.execute("SET CONSTRAINTS ALL IMMEDIATE")
    # Keep membership removals made by older API replicas consistent during rollout.
    op.execute("""
        CREATE FUNCTION clear_removed_admin_flag() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            UPDATE users SET is_superuser = false
              WHERE id = OLD.user_id AND is_superuser AND NOT is_system AND identity_kind IS NULL;
            RETURN OLD;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER clear_removed_admin_flag AFTER DELETE ON user_roles
        FOR EACH ROW WHEN (OLD.role_id = '00000000-0000-0000-0000-000000000005'::uuid)
        EXECUTE FUNCTION clear_removed_admin_flag()
    """)
    op.drop_constraint("ck_users_org_requires_superuser", "users", type_="check")
    op.create_check_constraint(
        "ck_users_human_requires_organization", "users",
        "organization_id IS NOT NULL OR is_system = true OR identity_kind IS NOT NULL",
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER clear_removed_admin_flag ON user_roles")
    op.execute("DROP FUNCTION clear_removed_admin_flag()")
    op.drop_constraint("ck_users_human_requires_organization", "users", type_="check")
    op.create_check_constraint(
        "ck_users_org_requires_superuser", "users",
        "organization_id IS NOT NULL OR is_superuser = true OR identity_kind IS NOT NULL OR is_system = true",
    )
