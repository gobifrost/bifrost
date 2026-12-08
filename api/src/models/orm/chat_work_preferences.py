"""Private, revisioned Chat work-organization state."""

from uuid import UUID

from sqlalchemy import ForeignKey, Integer, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.models.orm.base import Base


class UserChatWorkPreference(Base):
    """One user-owned set of Chat pins, snoozes, and manual ordering."""

    __tablename__ = "user_chat_work_preferences"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    state: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
