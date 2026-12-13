"""Durable read grants for connector-addressed conversation threads."""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from src.models.orm.base import Base


class ThreadGrant(Base):
    """One user or role allowed to read an addressed thread."""

    __tablename__ = "thread_grants"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    thread_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    role_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("roles.id", ondelete="CASCADE"), nullable=True
    )
    granted_by_user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc), server_default=text("NOW()"),
    )

    __table_args__ = (
        CheckConstraint("(user_id IS NULL) <> (role_id IS NULL)", name="ck_thread_grants_one_subject"),
        UniqueConstraint("thread_id", "user_id", name="uq_thread_grants_user"),
        UniqueConstraint("thread_id", "role_id", name="uq_thread_grants_role"),
        Index("ix_thread_grants_thread_id", "thread_id"),
        Index("ix_thread_grants_user_id", "user_id"),
        Index("ix_thread_grants_role_id", "role_id"),
    )
