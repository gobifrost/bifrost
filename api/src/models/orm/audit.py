"""
AuditLog ORM model.

Represents audit logs for tracking user actions.
"""

from datetime import datetime, timezone
from uuid import UUID, uuid4

from sqlalchemy import ColumnElement, DateTime, ForeignKey, Index, String, Text, Uuid, and_, func, literal_column, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.models.orm.base import Base


AUDIT_IP_ADDRESS_MAX_LENGTH = 45


# Identity entity — write-only from execution path, not name-cascade resolved.
# See api/src/repositories/README.md.
class AuditLog(Base):
    """Audit log for tracking user actions."""

    __tablename__ = "audit_logs"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id"), default=None
    )
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), default=None)
    # The operator is an immutable audit stamp, rather than an FK: audit rows
    # retain the attribution when that operator account is deleted.
    impersonated_by_user_id: Mapped[UUID | None] = mapped_column(default=None)
    impersonation_session_id: Mapped[UUID | None] = mapped_column(default=None)
    action: Mapped[str] = mapped_column(String(100))
    resource_type: Mapped[str | None] = mapped_column(String(100), default=None)
    resource_id: Mapped[UUID | None] = mapped_column(default=None)
    details: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(AUDIT_IP_ADDRESS_MAX_LENGTH), default=None)
    user_agent: Mapped[str | None] = mapped_column(Text, default=None)
    # Workflow execution that produced the event. No FK: service attempt ids
    # are not executions, and executions are retention-deleted.
    execution_id: Mapped[UUID | None] = mapped_column(default=None)
    outcome: Mapped[str] = mapped_column(String(16), default="success", server_default=text("'success'"))
    source: Mapped[str] = mapped_column(String(32), default="http", server_default=text("'http'"))
    # Catalog operation id (operation_catalog.py) for the route that produced
    # this event; NULL for routes with no catalog binding.
    operation_id: Mapped[str | None] = mapped_column(String(128), default=None)
    # Transport the request came in over: web/cli/mcp/embed/workflow/service.
    surface: Mapped[str | None] = mapped_column(String(16), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=text("NOW()")
    )

    __table_args__ = (
        Index("ix_audit_logs_org_time", "organization_id", "created_at"),
        Index("ix_audit_logs_user", "user_id"),
        Index("ix_audit_logs_action_created", "action", "created_at"),
        Index("ix_audit_logs_execution_id", "execution_id"),
        Index("ix_audit_logs_created_id", "created_at", "id"),
        # Every read of a named workflow's entries uses this index: the Event
        # Log filter across all actions, and Recommended Access and permission
        # conversion over access checks, which are nearly all such entries.
        # Only canonical UUID lengths can match, and arbitrary audit metadata
        # stays out of the index. Read through names_workflow().
        Index(
            "ix_audit_logs_workflow_timeline",
            text("(details ->> 'workflow_id')"),
            "created_at",
            "id",
            postgresql_where=text("length(details ->> 'workflow_id') = 36"),
        ),
        # Access-check aggregates also drill into checks that name no workflow.
        Index(
            "ix_audit_logs_access_check_unnamed",
            "created_at",
            "id",
            postgresql_where=text("action = 'access.check' AND (details ->> 'workflow_id') IS NULL"),
        ),
    )


def named_workflow_id() -> ColumnElement[str]:
    """The workflow an entry names in its details, as text (None when it names
    none). The key is a literal, not a bound parameter, so the expression is
    the one ix_audit_logs_workflow_timeline indexes."""
    return AuditLog.details[literal_column("'workflow_id'")].astext


def names_workflow(workflow_id: str) -> ColumnElement[bool]:
    """Entries naming this workflow, matched through ix_audit_logs_workflow_timeline.

    The planner cannot derive the index's length predicate from the equality,
    so a canonical ID states it too. The equality already implies it, so the
    matching entries are the same.
    """
    workflow = named_workflow_id()
    if len(workflow_id) != 36:
        return workflow == workflow_id
    return and_(workflow == workflow_id, func.length(workflow) == literal_column("36"))


class AuditAccessRollupHour(Base):
    """A fully summarized hour, including hours without any access checks."""

    __tablename__ = "audit_access_rollup_hours"

    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    permission_evidence_ready: Mapped[bool] = mapped_column(server_default=text("false"))


class AuditAccessRollup(Base):
    """A rebuildable projection of one workflow's checks in a completed hour."""

    __tablename__ = "audit_access_rollups"

    hour_start: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        ForeignKey("audit_access_rollup_hours.hour_start", ondelete="CASCADE"),
        primary_key=True,
    )
    workflow_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    actions: Mapped[list] = mapped_column(JSONB)
    execution_ids: Mapped[list[UUID]] = mapped_column(ARRAY(Uuid))
    permission_evidence: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
