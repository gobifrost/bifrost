"""Durable daily facts for resource activity and logical storage reporting."""

from datetime import date, datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.models.orm.base import Base


class ResourceActivityDaily(Base):
    """One resource's successful-use counters for one UTC day.

    Resource identifiers deliberately are not foreign keys: reporting remains
    attributable after an App, Table, or install is removed.
    """

    __tablename__ = "resource_activity_daily"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    day: Mapped[date] = mapped_column(Date, nullable=False)
    resource_type: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(255), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(320), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column(nullable=True)
    solution_id: Mapped[UUID | None] = mapped_column(nullable=True)
    read_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    write_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    open_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    query_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    matched_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    distinct_actor_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    last_read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_write_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_open_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        UniqueConstraint(
            "day",
            "resource_type",
            "resource_id",
            "scope_key",
            name="uq_resource_activity_daily_scope",
        ),
        Index("ix_resource_activity_daily_org_day", "organization_id", "day"),
        Index("ix_resource_activity_daily_type_day", "resource_type", "day"),
    )


class ResourceActivityActorDaily(Base):
    """Opaque, keyed actor fingerprints used only to calculate daily distinct use."""

    __tablename__ = "resource_activity_actors_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    resource_type: Mapped[str] = mapped_column(String(32), primary_key=True)
    resource_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    scope_key: Mapped[str] = mapped_column(String(320), primary_key=True)
    actor_fingerprint: Mapped[str] = mapped_column(String(128), primary_key=True)


class UsageMeteringFlushReceipt(Base):
    """Idempotency receipt for a stable, Redis-staged activity batch."""

    __tablename__ = "usage_metering_flush_receipts"

    batch_token: Mapped[str] = mapped_column(String(32), primary_key=True)
    stage_key: Mapped[str] = mapped_column(String(512), nullable=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )


class TableStorageDaily(Base):
    """Logical JSON document bytes per immutable table and UTC snapshot date."""

    __tablename__ = "table_storage_daily"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    table_id: Mapped[UUID] = mapped_column(nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column(nullable=True)
    solution_id: Mapped[UUID | None] = mapped_column(nullable=True)
    document_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    logical_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )

    __table_args__ = (
        UniqueConstraint(
            "snapshot_date", "table_id", name="uq_table_storage_daily_table"
        ),
        Index("ix_table_storage_daily_org_date", "organization_id", "snapshot_date"),
    )


class FileStorageDaily(Base):
    """Logical stored bytes by authorized FileMetadata scope and location."""

    __tablename__ = "file_storage_daily"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column(nullable=True)
    solution_id: Mapped[UUID | None] = mapped_column(nullable=True)
    location: Mapped[str] = mapped_column(String(255), nullable=False)
    file_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    logical_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default=text("0")
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )

    __table_args__ = (
        Index("ix_file_storage_daily_org_date", "organization_id", "snapshot_date"),
        Index(
            "uq_file_storage_daily_global",
            "snapshot_date",
            "location",
            unique=True,
            postgresql_where=text("organization_id IS NULL AND solution_id IS NULL"),
        ),
        Index(
            "uq_file_storage_daily_org",
            "snapshot_date",
            "organization_id",
            "location",
            unique=True,
            postgresql_where=text(
                "organization_id IS NOT NULL AND solution_id IS NULL"
            ),
        ),
        Index(
            "uq_file_storage_daily_solution",
            "snapshot_date",
            "solution_id",
            "location",
            unique=True,
            postgresql_where=text("solution_id IS NOT NULL"),
        ),
    )
