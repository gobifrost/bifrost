"""Durable state for specialist conversations that may outlive a worker run."""

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.models.orm.base import Base


class SpecialistThread(Base):
    """Control state with a durable authority snapshot and receipt anchors."""

    __tablename__ = "specialist_threads"

    conversation_id: Mapped[UUID] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True)
    parent_conversation_id: Mapped[UUID | None] = mapped_column(ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True)
    parent_run_id: Mapped[UUID | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True)
    author_user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=False)
    resume_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", server_default=text("'pending'"))
    handoff: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    authority: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    checkpoint: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    pending_tool_call_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    pending_question: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    pending_question_message_id: Mapped[UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"), nullable=True)
    finding_message_id: Mapped[UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"), nullable=True)
    receipt_message_id: Mapped[UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), server_default=text("NOW()"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), server_default=text("NOW()"), onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("ix_specialist_threads_parent_conversation_id", "parent_conversation_id"),
        Index("ix_specialist_threads_author_user_id", "author_user_id"),
        Index("ix_specialist_threads_resume_user_id", "resume_user_id"),
        Index("ix_specialist_threads_status", "status"),
        Index("ix_specialist_threads_pending_tool_call_id", "pending_tool_call_id", postgresql_where=text("pending_tool_call_id IS NOT NULL")),
    )
