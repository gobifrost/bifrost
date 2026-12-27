"""
Agent, AgentTool, AgentDelegation, AgentRole, Conversation, and Message ORM models.

Represents AI agents, their tool/delegation relationships, and chat conversations.
"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import Boolean, DateTime, Enum as SQLAlchemyEnum, ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint, select, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, column_property, mapped_column, relationship

from src.models.enums import AgentAccessLevel, MessageRole
from src.models.orm.base import Base

if TYPE_CHECKING:
    from src.models.orm.artifacts import Artifact
    from src.models.orm.ai_models import AIModelProfile
    from src.models.orm.ai_usage import AIUsage
    from src.models.orm.organizations import Organization
    from src.models.orm.users import Role, User
    from src.models.orm.workflows import Workflow


# Execution-resolution entity — access via AgentRepository (OrgScopedRepository).
# See api/src/repositories/README.md.
class Agent(Base):
    """Agent database table."""

    __tablename__ = "agents"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, default=None)
    logo_data: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    logo_content_type: Mapped[str | None] = mapped_column(String(50), default=None)
    logo_thumbnail_data: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    logo_thumbnail_content_type: Mapped[str | None] = mapped_column(String(50), default=None)
    logo_thumbnail_version: Mapped[str | None] = mapped_column(String(64), default=None)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    channels: Mapped[list] = mapped_column(JSONB, default=["chat"])
    access_level: Mapped[AgentAccessLevel] = mapped_column(
        SQLAlchemyEnum(
            AgentAccessLevel,
            name="agent_access_level",
            create_type=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        default=AgentAccessLevel.ROLE_BASED,
    )
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id"), default=None
    )
    # Solution scoping - NULL means ad-hoc _repo/ entity. NOT NULL = solution-
    # managed (read-only on platform). See solutions.py / success-criteria §3.2.
    solution_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("solutions.id", ondelete="CASCADE"),
        nullable=True,
        default=None,
        index=True,
    )
    owner_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # Knowledge namespaces this agent can search (RAG)
    knowledge_sources: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list, server_default='{}'
    )
    # Namespaces an agent may write with create_knowledge. Read sources never
    # imply write authority; creation of a new namespace has its own opt-in.
    knowledge_write_destinations: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list, server_default='{}'
    )
    allow_knowledge_namespace_creation: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # System tools enabled for this agent (e.g., ["execute_workflow", "search_knowledge"])
    system_tools: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, default=list, server_default='{}'
    )
    # LLM profile override (null = use global/default profile assignment)
    llm_profile_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("ai_model_profiles.id", ondelete="RESTRICT"), default=None
    )
    llm_max_tokens: Mapped[int | None] = mapped_column(Integer, default=None)
    max_iterations: Mapped[int | None] = mapped_column(Integer, default=None)
    max_token_budget: Mapped[int | None] = mapped_column(Integer, default=None)
    max_run_timeout: Mapped[int | None] = mapped_column(Integer, default=None)
    created_by: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    organization: Mapped["Organization | None"] = relationship(back_populates="agents")
    llm_profile: Mapped["AIModelProfile | None"] = relationship(
        back_populates="agents",
        lazy="raise",
    )
    owner: Mapped["User | None"] = relationship(foreign_keys=[owner_user_id])
    conversations: Mapped[list["Conversation"]] = relationship(
        back_populates="agent", cascade="all, delete-orphan"
    )
    # Tools via junction table
    tools: Mapped[list["Workflow"]] = relationship(
        secondary="agent_tools",
        back_populates="agents",
    )
    # Delegations (agents this agent can delegate to)
    delegated_agents: Mapped[list["Agent"]] = relationship(
        secondary="agent_delegations",
        primaryjoin="Agent.id == agent_delegations.c.parent_agent_id",
        secondaryjoin="Agent.id == agent_delegations.c.child_agent_id",
        backref="parent_agents",
    )
    # Roles via junction table
    roles: Mapped[list["Role"]] = relationship(
        secondary="agent_roles",
        back_populates="agents",
    )
    # External MCP connections this agent has been explicitly granted access
    # to. Default for new agents is empty (deny-by-default); the migration
    # that introduces ``agent_mcp_connections`` backfills grants for existing
    # rows so the rollout preserves current behavior.
    #
    # Untyped on purpose: importing MCPConnection (even under TYPE_CHECKING)
    # closes a CodeQL-flagged cycle through external_mcp → organizations →
    # agents. SQLAlchemy resolves the string class name at mapper config
    # time, so the runtime is unaffected.
    mcp_connections = relationship(
        "MCPConnection",
        secondary="agent_mcp_connections",
    )

    __table_args__ = (
        Index("ix_agents_organization_id", "organization_id"),
        Index("ix_agents_is_active", "is_active"),
        Index("ix_agents_owner_user_id", "owner_user_id"),
        Index("ix_agents_llm_profile_id", "llm_profile_id"),
    )

    # Computed properties for Pydantic from_attributes compatibility
    @property
    def tool_ids(self) -> list[str]:
        """List of workflow IDs used as tools."""
        return [str(t.id) for t in self.tools]

    @property
    def delegated_agent_ids(self) -> list[str]:
        """List of agent IDs this agent can delegate to."""
        return [str(a.id) for a in self.delegated_agents]

    @property
    def role_ids(self) -> list[str]:
        """List of role IDs that can access this agent."""
        return [str(r.id) for r in self.roles]

    @property
    def mcp_connection_ids(self) -> list[str]:
        """List of MCP connection UUIDs granted to this agent."""
        return [str(c.id) for c in self.mcp_connections]


class AgentTool(Base):
    """Agent-Tool (Workflow) association table."""

    __tablename__ = "agent_tools"

    agent_id: Mapped[UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )
    workflow_id: Mapped[UUID] = mapped_column(
        ForeignKey("workflows.id", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )


class AgentDelegation(Base):
    """Agent-to-Agent delegation association table."""

    __tablename__ = "agent_delegations"

    parent_agent_id: Mapped[UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )
    child_agent_id: Mapped[UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )


class AgentRole(Base):
    """Agent-Role association table."""

    __tablename__ = "agent_roles"

    agent_id: Mapped[UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )
    role_id: Mapped[UUID] = mapped_column(
        ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True
    )
    assigned_by: Mapped[str] = mapped_column(String(255))
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=text("NOW()")
    )


class Conversation(Base):
    """Conversation database table."""

    __tablename__ = "conversations"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    agent_id: Mapped[UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL", onupdate="CASCADE"), nullable=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    space_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("chat_spaces.id", ondelete="SET NULL"), nullable=True
    )
    channel: Mapped[str] = mapped_column(String(50), default="chat")
    title: Mapped[str | None] = mapped_column(String(500), default=None)
    extra_data: Mapped[dict] = mapped_column(JSONB, default={})  # Channel-specific metadata
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Relationships
    agent: Mapped["Agent | None"] = relationship(back_populates="conversations")
    user: Mapped["User"] = relationship()
    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.sequence",
    )
    attachments: Mapped[list["MessageAttachment"]] = relationship(
        back_populates="conversation",
        cascade="all, delete-orphan",
    )
    ai_usages: Mapped[list["AIUsage"]] = relationship(back_populates="conversation")

    __table_args__ = (
        Index("ix_conversations_user_id", "user_id"),
        Index("ix_conversations_space_id", "space_id"),
        Index("ix_conversations_agent_id", "agent_id"),
        Index("ix_conversations_created_at", "created_at"),
    )


class ConversationToolInvocation(Base):
    """One canonical tool-invocation occurrence and its separated projections."""

    __tablename__ = "conversation_tool_invocations"
    __table_args__ = (
        UniqueConstraint("run_id", "call_id", "occurrence", name="uq_invocation_run_call_occurrence"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True)
    call_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurrence: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    message_id: Mapped[UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), nullable=True, unique=True)
    model_message_id: Mapped[UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"), nullable=True, unique=True)
    parent_id: Mapped[UUID | None] = mapped_column(ForeignKey("conversation_tool_invocations.id", ondelete="SET NULL"), nullable=True)
    audit: Mapped[dict] = mapped_column(JSONB, nullable=False)
    viewer: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    def call_step_content(self) -> dict:
        if "historical_call_step" in self.audit:
            return self.audit["historical_call_step"]
        return {
            "tool_name": self.audit["tool_name"],
            "arguments": self.audit["arguments"],
            "tool_call_id": self.call_id,
            **self.audit.get("provenance", {}),
        }


class Message(Base):
    """Message database table."""

    __tablename__ = "messages"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[MessageRole] = mapped_column(
        SQLAlchemyEnum(
            MessageRole,
            name="message_role",
            create_type=False,
            values_callable=lambda x: [e.value for e in x],
        ),
        nullable=False,
    )
    content: Mapped[str | None] = mapped_column(Text, default=None)
    # For assistant messages requesting tool calls: [{id, name, arguments}]
    tool_calls: Mapped[list | None] = mapped_column(JSONB, default=None)
    # For tool result messages - which tool call this responds to
    tool_call_id: Mapped[str | None] = mapped_column(String(255), default=None)
    tool_name: Mapped[str | None] = mapped_column(String(255), default=None)
    # Execution ID for fetching logs from tool executions
    execution_id: Mapped[str | None] = mapped_column(String(36), default=None)
    thread_input: Mapped[dict | None] = mapped_column(JSONB, nullable=True, default=None)
    # Client-generated ID for optimistic update reconciliation
    local_id: Mapped[str | None] = mapped_column(String(36), default=None)
    # Tool call state tracking (for TOOL_CALL role)
    tool_state: Mapped[str | None] = mapped_column(String(20), default=None)  # running, completed, error
    tool_result: Mapped[dict | None] = mapped_column(JSONB, default=None)  # Result data from tool execution
    tool_input: Mapped[dict | None] = mapped_column(JSONB, default=None)  # Input arguments for tool call
    viewer_tool: Mapped[dict | None] = column_property(
        select(ConversationToolInvocation.viewer)
        .where(ConversationToolInvocation.message_id == id)
        .scalar_subquery()
    )

    @property
    def viewer_tool_input(self) -> dict | None:
        return self.viewer_tool.get("input") if self.viewer_tool is not None else self.tool_input

    @property
    def viewer_tool_result(self) -> dict | None:
        return self.viewer_tool.get("result") if self.viewer_tool is not None else self.tool_result

    @property
    def viewer_tool_state(self) -> str | None:
        return self.viewer_tool.get("state") if self.viewer_tool is not None else self.tool_state

    @property
    def viewer_duration_ms(self) -> int | None:
        return self.viewer_tool.get("duration_ms") if self.viewer_tool is not None else self.duration_ms
    # Token usage metrics
    token_count_input: Mapped[int | None] = mapped_column(Integer, default=None)
    token_count_output: Mapped[int | None] = mapped_column(Integer, default=None)
    model: Mapped[str | None] = mapped_column(String(100), default=None)
    duration_ms: Mapped[int | None] = mapped_column(Integer, default=None)
    # Order within conversation
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=text("NOW()")
    )

    # Relationships
    conversation: Mapped["Conversation"] = relationship(back_populates="messages")
    attachments: Mapped[list["MessageAttachment"]] = relationship(
        back_populates="message",
        cascade="all, delete-orphan",
        order_by="MessageAttachment.created_at",
    )

    __table_args__ = (
        Index("ix_messages_conversation_sequence", "conversation_id", "sequence"),
    )


class MessageAttachment(Base):
    """User-uploaded file bound to a chat message."""

    __tablename__ = "message_attachments"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    artifact_id: Mapped[UUID] = mapped_column(
        ForeignKey("artifacts.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="CASCADE"), nullable=True, default=None
    )
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    s3_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    filename: Mapped[str] = mapped_column(String(500), nullable=False)
    content_type: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    extracted_text: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )

    message: Mapped["Message | None"] = relationship(back_populates="attachments")
    conversation: Mapped["Conversation"] = relationship(back_populates="attachments")
    artifact: Mapped["Artifact"] = relationship(back_populates="chat_bindings")

    __table_args__ = (
        Index("ix_message_attachments_artifact_id", "artifact_id"),
        Index("ix_message_attachments_message_id", "message_id"),
        Index("ix_message_attachments_conversation_id", "conversation_id"),
    )
