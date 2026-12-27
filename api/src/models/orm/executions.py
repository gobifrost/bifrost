"""
Execution and ExecutionLog ORM models.

Represents workflow executions and their logs.
"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Enum as SQLAlchemyEnum, Float, ForeignKey, Index, Integer, Numeric, SmallInteger, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.models.enums import ExecutionStatus
from src.models.orm.base import Base

if TYPE_CHECKING:
    from src.models.orm.ai_usage import AIUsage
    from src.models.orm.forms import Form
    from src.models.orm.organizations import Organization
    from src.models.orm.users import User
    from src.models.orm.workflows import Workflow


# Identity entity — execution telemetry, not resolved by name with cascade.
# See api/src/repositories/README.md.
class Execution(Base):
    """Execution database table."""

    __tablename__ = "executions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    workflow_name: Mapped[str] = mapped_column(String(255))
    workflow_version: Mapped[str | None] = mapped_column(String(50), default=None)
    status: Mapped[ExecutionStatus] = mapped_column(
        SQLAlchemyEnum(
            ExecutionStatus,
            name="execution_status",
            create_type=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        default=ExecutionStatus.PENDING,
    )
    execution_lane: Mapped[str] = mapped_column(
        String(20), nullable=False, default="normal", server_default=text("'normal'")
    )
    # ``None`` means the payload was moved to a verified archive segment;
    # an empty object remains a real, completed run input.
    parameters: Mapped[dict | None] = mapped_column(JSONB, default={})
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    result_type: Mapped[str | None] = mapped_column(String(50), default=None)
    variables: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    execution_context: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, default=None)
    error_type: Mapped[str | None] = mapped_column(String(64), default=None)
    error_details: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    duration_ms: Mapped[int | None] = mapped_column(Integer, default=None)

    # Resource metrics (captured from worker process)
    peak_memory_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    process_rss_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    cpu_user_seconds: Mapped[float | None] = mapped_column(Float, default=None)
    cpu_system_seconds: Mapped[float | None] = mapped_column(Float, default=None)
    cpu_total_seconds: Mapped[float | None] = mapped_column(Float, default=None)
    peak_cpu_cores: Mapped[float | None] = mapped_column(Float, default=None)
    peak_process_rss_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)
    # Peak RSS minus RSS at fork: the most memory the run itself added.
    peak_memory_growth_bytes: Mapped[int | None] = mapped_column(BigInteger, default=None)

    # Economics - final values for this execution
    time_saved: Mapped[int] = mapped_column(Integer, default=0)  # Minutes saved
    value: Mapped[float] = mapped_column(Numeric(10, 2), default=0)  # Value generated

    executed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    executed_by_name: Mapped[str] = mapped_column(String(255))
    # Run lineage: who this run is for, who started its run tree, and the
    # tree's first execution. Recorded by shared.run_lineage; execution reads
    # use it (shared.execution_visibility). NULL on rows created before
    # lineage was recorded.
    run_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    started_by_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    root_execution_id: Mapped[UUID | None] = mapped_column(default=None)
    # Provenance is immutable audit/runtime input.  No foreign key preserves
    # Agent attribution if that Agent is later removed.
    execution_origin: Mapped[str | None] = mapped_column(String(16), default=None)
    agent_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), default=None)
    # Browser impersonation is audit provenance, never execution authority.
    # These are intentionally not foreign keys so deleting an operator does
    # not erase attribution from durable history.
    impersonated_by_user_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), default=None)
    impersonation_session_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), default=None)
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id"), default=None
    )
    form_id: Mapped[UUID | None] = mapped_column(ForeignKey("forms.id", ondelete="SET NULL", onupdate="CASCADE"), default=None)
    workflow_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="SET NULL", onupdate="CASCADE"), default=None
    )  # FK to the workflow that was executed (null for inline scripts/legacy)
    api_key_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("workflows.id", ondelete="SET NULL", onupdate="CASCADE"), default=None
    )  # Workflow whose API key triggered this execution (null for user-triggered)
    execution_model: Mapped[str | None] = mapped_column(
        String(20), default=None
    )  # 'process' or 'thread' - tracks which execution model ran the job
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=text("NOW()")
    )
    scheduled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None, nullable=True
    )
    # Format of the credentials minted for this run: 2 = access token plus
    # run refresh token; NULL = the legacy single runtime token (older code
    # does not know this column).
    credential_version: Mapped[int | None] = mapped_column(SmallInteger, default=None)
    # Identity of the verified payload archive segment.  This intentionally
    # has no FK: archived records must remain exportable after the run row is
    # pruned, and the catalog must outlive the platform job that wrote it.
    payload_archive_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), default=None)

    # Relationships
    executed_by_user: Mapped["User"] = relationship(back_populates="executions", foreign_keys=[executed_by])
    workflow: Mapped["Workflow | None"] = relationship(
        foreign_keys=[workflow_id]
    )  # The workflow that was executed
    api_key_workflow: Mapped["Workflow | None"] = relationship(
        foreign_keys=[api_key_id]
    )  # The workflow whose API key triggered this execution
    organization: Mapped["Organization | None"] = relationship(
        back_populates="executions"
    )
    form: Mapped["Form | None"] = relationship(back_populates="executions")
    logs: Mapped[list["ExecutionLog"]] = relationship(back_populates="execution")
    ai_usages: Mapped[list["AIUsage"]] = relationship(
        back_populates="execution",
        primaryjoin="AIUsage.execution_id == Execution.id",
        foreign_keys="AIUsage.execution_id",
    )

    __table_args__ = (
        Index("ix_executions_org_status", "organization_id", "status"),
        Index(
            "ix_executions_history_timeline",
            func.coalesce(started_at, scheduled_at, completed_at, created_at).desc(),
            id.desc(),
        ),
        Index(
            "ix_executions_workflow_timeline",
            workflow_id,
            func.coalesce(started_at, scheduled_at, completed_at, created_at).desc(),
            id.desc(),
        ),
        Index("ix_executions_created", "created_at"),
        Index("ix_executions_completed_id", "completed_at", "id"),
        Index("ix_executions_started_at", "started_at"),
        CheckConstraint(
            "(payload_archive_id IS NULL AND parameters IS NOT NULL) OR "
            "(payload_archive_id IS NOT NULL AND parameters IS NULL AND result IS NULL "
            "AND variables IS NULL AND execution_context IS NULL)",
            name="ck_execution_payload_location",
        ),
        Index("ix_executions_payload_archive", "payload_archive_id", postgresql_where=payload_archive_id.isnot(None)),
        Index("ix_executions_user", "executed_by"),
        Index("ix_executions_workflow", "workflow_name"),
        Index("ix_executions_workflow_id", "workflow_id"),
        Index("ix_executions_run_user_id", "run_user_id", postgresql_where=run_user_id.isnot(None)),
        Index(
            "ix_executions_started_by_user_id",
            "started_by_user_id",
            postgresql_where=started_by_user_id.isnot(None),
        ),
    )


class ExecutionLog(Base):
    """Execution log entries."""

    __tablename__ = "execution_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    execution_id: Mapped[UUID] = mapped_column(ForeignKey("executions.id"))
    level: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(Text)
    log_metadata: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=text("NOW()")
    )
    sequence: Mapped[int] = mapped_column(Integer, default=0)

    # Relationships
    execution: Mapped["Execution"] = relationship(back_populates="logs")

    __table_args__ = (Index("ix_execution_logs_exec_seq", "execution_id", "sequence"),)
