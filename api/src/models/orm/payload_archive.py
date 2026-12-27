"""Catalog of verified workflow-execution payload archive segments."""

from datetime import date, datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, Date, DateTime, Index, Integer, SmallInteger, String, text
from sqlalchemy.orm import Mapped, mapped_column

from src.models.orm.base import Base


class PayloadArchiveSegment(Base):
    """One gzip JSONL segment for one organization and UTC completion day."""

    __tablename__ = "payload_archive_segments"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID | None] = mapped_column(default=None)
    day: Mapped[date] = mapped_column(Date)
    object_key: Mapped[str] = mapped_column(String(512), unique=True)
    schema_version: Mapped[int] = mapped_column(SmallInteger)
    row_count: Mapped[int] = mapped_column(Integer)
    byte_size: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    first_completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    first_execution_id: Mapped[UUID]
    last_execution_id: Mapped[UUID]
    archived_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )
    platform_job_id: Mapped[UUID | None] = mapped_column(default=None)

    __table_args__ = (
        Index("ix_payload_archive_segments_org_day", "organization_id", "day"),
        Index("ix_payload_archive_segments_last_completed", "last_completed_at"),
    )
