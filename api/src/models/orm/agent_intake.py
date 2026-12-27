"""External addresses, message receipts, and outstanding agent questions."""

from uuid import UUID

from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.models.orm.base import Base


class ChatSourceStyle(Base):
    """Reusable, display-only metadata. No message or external address IDs."""

    __tablename__ = "chat_source_styles"

    organization_id: Mapped[UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    label: Mapped[str | None] = mapped_column(String(60))
    icon: Mapped[str | None] = mapped_column(String(24))
    color: Mapped[str | None] = mapped_column(String(24))


class AgentConversationAddress(Base):
    __tablename__ = "agent_conversation_addresses"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), unique=True
    )
    address: Mapped[dict] = mapped_column(JSONB)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # Preserve the audience even if the original account is deleted.
    private_memory_user_id: Mapped[UUID | None] = mapped_column(nullable=True)
    owner_workflow_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="SET NULL")
    )
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default=text("'open'")
    )
    assignee_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        Index("ix_agent_addresses_thread", text("(address - 'connection_id'::text)"), postgresql_using="hash"),
        Index("ix_agent_conversation_addresses_assignee_user_id", "assignee_user_id"),
    )


class AgentIntakeReceipt(Base):
    __tablename__ = "agent_intake_receipts"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    address_key: Mapped[str] = mapped_column(
        ForeignKey("agent_conversation_addresses.key", ondelete="CASCADE")
    )
    sequence: Mapped[int] = mapped_column(Integer)
    external_message_id: Mapped[str] = mapped_column(String(512))
    message_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), unique=True
    )
    author_grant: Mapped[dict | None] = mapped_column(JSONB)
    author_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    respondent_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("agent_runs.id", ondelete="SET NULL"), unique=True
    )
    reply_workflow_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="SET NULL")
    )
    reply: Mapped[str | None] = mapped_column(Text)
    question: Mapped[str | None] = mapped_column(Text)
    continuation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("agent_intake_receipts.id", ondelete="SET NULL"), unique=True
    )

    __table_args__ = (
        UniqueConstraint("address_key", "external_message_id"),
        UniqueConstraint("address_key", "sequence"),
    )


class ThreadMessageReceipt(Base):
    """External ID ledger for both directions. Keep the deployed table and keys."""
    __tablename__ = "agent_sent_receipts"

    input_request_id: Mapped[UUID | None]

    id: Mapped[UUID] = mapped_column(primary_key=True)
    address_key: Mapped[str] = mapped_column(
        ForeignKey("agent_conversation_addresses.key", ondelete="CASCADE")
    )
    external_message_id: Mapped[str] = mapped_column(String(512))
    fingerprint: Mapped[str] = mapped_column(String(64))
    message_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"), unique=True
    )

    __table_args__ = (UniqueConstraint("address_key", "external_message_id"),)
