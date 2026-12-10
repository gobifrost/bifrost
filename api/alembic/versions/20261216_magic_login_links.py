"""Persist one-time magic login links."""

from alembic import op
import sqlalchemy as sa

revision = "20261216_magic_login_links"
down_revision = "20261215_chat_space_appearance"


def upgrade() -> None:
    op.create_table(
        "magic_login_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("token_digest", sa.String(64), unique=True, nullable=False),
        sa.Column("redirect_path", sa.String(1024), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_magic_login_links_user_id", "magic_login_links", ["user_id"])
    op.execute("""
        CREATE FUNCTION revoke_pending_magic_login_links() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            UPDATE magic_login_links
            SET revoked_at = now()
            WHERE user_id = NEW.id AND consumed_at IS NULL AND revoked_at IS NULL;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER users_revoke_pending_magic_login_links
        AFTER UPDATE OF is_active, email, organization_id ON users
        FOR EACH ROW WHEN (
            (OLD.is_active AND NOT NEW.is_active)
            OR OLD.email IS DISTINCT FROM NEW.email
            OR OLD.organization_id IS DISTINCT FROM NEW.organization_id
        )
        EXECUTE FUNCTION revoke_pending_magic_login_links();
    """)



def downgrade() -> None:
    op.execute("DROP TRIGGER users_revoke_pending_magic_login_links ON users")
    op.execute("DROP FUNCTION revoke_pending_magic_login_links()")
    op.drop_table("magic_login_links")
