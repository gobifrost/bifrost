"""External addresses, message receipts, and outstanding agent questions."""

from uuid import UUID

from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.models.orm.base import Base


class AgentConversationAddress(Base):
    __tablename__ = "agent_conversation_addresses"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), unique=True
    )
    address: Mapped[dict] = mapped_column(JSONB)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    owner_workflow_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="SET NULL")
    )
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE")
    )

    __table_args__ = (Index("ix_agent_addresses_thread", text("(address - 'connection_id'::text)"), postgresql_using="hash"),)


class AgentIntakeReceipt(Base):
    __tablename__ = "agent_intake_receipts"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    address_key: Mapped[str] = mapped_column(
        ForeignKey("agent_conversation_addresses.key", ondelete="CASCADE")
    )
    sequence: Mapped[int] = mapped_column(Integer)
    external_message_id: Mapped[str] = mapped_column(String(512))
    author_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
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


class AgentSentReceipt(Base):
    __tablename__ = "agent_sent_receipts"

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
