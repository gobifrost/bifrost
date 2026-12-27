"""
Agent and Chat contract models for Bifrost.
"""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from src.models.contracts.agent_stats import AgentStatsResponse
from src.models.contracts.artifacts import ArtifactRef, ModelCapabilities
from src.models.contracts.refs import WorkflowRef
from src.models.enums import AgentAccessLevel, AgentChannel, MessageRole


# ==================== TOOL CALL MODELS ====================


class ToolCall(BaseModel):
    """Tool call from assistant message."""
    id: str = Field(..., description="Unique identifier for this tool call")
    name: str = Field(..., description="Name of the tool to call")
    arguments: dict[str, Any] = Field(default_factory=dict, description="Arguments to pass to the tool")


class SubagentActivity(BaseModel):
    """Recorded outcome of a child AgentRun created by Chat."""

    agent_id: UUID
    run_id: UUID
    agent_name: str
    status: str


class ToolResult(BaseModel):
    """Result from tool execution."""
    tool_call_id: str = Field(..., description="ID of the tool call this responds to")
    tool_name: str = Field(..., description="Name of the tool that was called")
    result: Any = Field(..., description="Result from tool execution")
    error: str | None = Field(default=None, description="Error message if tool failed")
    subagent: SubagentActivity | None = Field(default=None, exclude_if=lambda activity: activity is None)
    duration_ms: int | None = Field(default=None, description="Execution duration in milliseconds")
    error_type: str | None = Field(
        default=None,
        description=(
            "Optional structured error class. Used by the chat surface to "
            "render specialized recovery UIs (e.g. 'needs_reauth' shows an "
            "inline reconnect button instead of a plain error message)."
        ),
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Optional structured payload that travels alongside the error. "
            "For 'needs_reauth' this carries 'reauth_url', 'connection_id', "
            "and 'tool_name' so the chat surface can build the reconnect "
            "button without re-querying."
        ),
    )


# ==================== AGENT MODELS ====================


#: Max characters for an agent system prompt. Shared by agent CRUD and the
#: tuning dry-run/apply DTOs so a prompt that saves on the agent also passes
#: dry-run validation (previously dry-run capped at 20k vs 50k here).
AGENT_PROMPT_MAX_LENGTH = 50000


class AgentCreate(BaseModel):
    """Request model for creating an agent."""
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    system_prompt: str = Field(..., min_length=1, max_length=AGENT_PROMPT_MAX_LENGTH)
    channels: list[AgentChannel] = Field(default_factory=lambda: [AgentChannel.CHAT])
    access_level: AgentAccessLevel = Field(default=AgentAccessLevel.ROLE_BASED)
    organization_id: UUID | None = Field(
        default=None, description="Organization ID (null = global resource)"
    )
    tool_ids: list[str] = Field(default_factory=list, description="List of workflow IDs to use as tools")
    delegated_agent_ids: list[str] = Field(default_factory=list, description="List of agent IDs this agent can delegate to")
    role_ids: list[str] = Field(default_factory=list, description="List of role IDs that can access this agent (for role_based access)")
    knowledge_sources: list[str] = Field(default_factory=list, description="List of knowledge namespaces this agent can search")
    knowledge_write_destinations: list[str] = Field(default_factory=list, description="List of knowledge namespaces this agent may write")
    allow_knowledge_namespace_creation: bool = Field(default=False, description="Whether this agent may create an approved write destination when it does not exist")
    system_tools: list[str] = Field(default_factory=list, description="List of system tool names enabled for this agent")
    mcp_connection_ids: list[UUID] = Field(
        default_factory=list,
        description=(
            "MCP connection UUIDs this agent is granted access to. Empty list "
            "(default) means the agent receives no external MCP tools. The "
            "agent's organization must own each listed connection."
        ),
    )
    llm_profile_id: UUID | None = Field(default=None, description="Model profile UUID (null=use default profile assignment)")
    llm_max_tokens: int | None = Field(default=None, ge=1, le=200000, description="Override max tokens")
    max_iterations: int | None = Field(default=None, ge=1, le=200, description="Max LLM iterations for autonomous runs")
    max_token_budget: int | None = Field(default=None, ge=1000, le=1000000, description="Max token budget for autonomous runs")


class AgentUpdate(BaseModel):
    """Request model for updating an agent."""
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    system_prompt: str | None = Field(default=None, min_length=1, max_length=AGENT_PROMPT_MAX_LENGTH)
    channels: list[AgentChannel] | None = None
    access_level: AgentAccessLevel | None = None
    organization_id: UUID | None = Field(
        default=None, description="Organization ID (null = global resource)"
    )
    is_active: bool | None = None
    tool_ids: list[str] | None = Field(default=None, description="List of workflow IDs to use as tools")
    delegated_agent_ids: list[str] | None = Field(default=None, description="List of agent IDs this agent can delegate to")
    role_ids: list[str] | None = Field(default=None, description="List of role IDs that can access this agent (for role_based access)")
    knowledge_sources: list[str] | None = Field(default=None, description="List of knowledge namespaces this agent can search")
    knowledge_write_destinations: list[str] | None = Field(default=None, description="List of knowledge namespaces this agent may write")
    allow_knowledge_namespace_creation: bool | None = Field(default=None, description="Whether this agent may create an approved write destination when it does not exist")
    system_tools: list[str] | None = Field(default=None, description="List of system tool names enabled for this agent")
    mcp_connection_ids: list[UUID] | None = Field(
        default=None,
        description=(
            "MCP connection UUIDs this agent is granted access to. Replaces "
            "the agent's full grant list when provided; omit to leave grants "
            "unchanged. Pass [] to revoke all grants."
        ),
    )
    clear_roles: bool = Field(default=False, description="If true, clear all role assignments (sets to role_based with no roles)")
    llm_profile_id: UUID | None = Field(default=None, description="Model profile UUID (null=use default profile assignment)")
    llm_max_tokens: int | None = Field(default=None, ge=1, le=200000, description="Override max tokens")
    max_iterations: int | None = Field(default=None, ge=1, le=200, description="Max LLM iterations for autonomous runs")
    max_token_budget: int | None = Field(default=None, ge=1000, le=1000000, description="Max token budget for autonomous runs")


class AgentPromoteRequest(BaseModel):
    """Request to promote a private agent to organization scope."""
    access_level: AgentAccessLevel = Field(
        default=AgentAccessLevel.ROLE_BASED,
        description="Target access level (authenticated or role_based)"
    )
    role_ids: list[str] = Field(
        default_factory=list,
        description="Role IDs for role_based access"
    )


class AccessibleTool(BaseModel):
    """A tool the current user can assign to their agents."""
    id: str
    name: str
    description: str | None = None


class AgentPublic(BaseModel):
    """Agent output for API responses."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None = None
    system_prompt: str
    channels: list[str]
    access_level: AgentAccessLevel | None = None
    organization_id: UUID | None = None
    is_solution_managed: bool = Field(default=False, description="True if managed by a deployed Solution (read-only on platform)")
    solution_id: UUID | None = Field(default=None, description="UUID of the owning Solution install (null if not solution-managed)")
    is_active: bool
    created_by: str | None = None
    owner_user_id: UUID | None = None
    owner_email: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    # Populated from relationships
    tool_ids: Annotated[list[str], WorkflowRef()] = Field(default_factory=list)
    delegated_agent_ids: list[str] = Field(default_factory=list)
    role_ids: list[str] = Field(default_factory=list)
    knowledge_sources: list[str] = Field(default_factory=list)
    knowledge_write_destinations: list[str] = Field(default_factory=list)
    allow_knowledge_namespace_creation: bool = Field(default=False)
    system_tools: list[str] = Field(default_factory=list)
    mcp_connection_ids: list[str] = Field(
        default_factory=list,
        description="MCP connection UUIDs this agent is granted access to.",
    )
    llm_profile_id: UUID | None = None
    llm_max_tokens: int | None = None
    max_iterations: int | None = None
    max_token_budget: int | None = None
    logo: str | None = Field(
        default=None,
        description="Inline presentation logo as a data URL on single-agent responses.",
    )
    logo_url: str | None = Field(
        default=None,
        description="Versioned presentation-logo URL, or null when no logo is set.",
    )
    logo_version: str | None = Field(default=None, description="Presentation-logo content hash.")

    @field_serializer("id")
    def serialize_id(self, v: UUID) -> str:
        return str(v)

    @field_serializer("organization_id", "owner_user_id", "llm_profile_id")
    def serialize_nullable_uuid(self, v: UUID | None) -> str | None:
        return str(v) if v else None

    @field_serializer("created_at", "updated_at")
    def serialize_dt(self, dt: datetime | None) -> str | None:
        return dt.isoformat() if dt else None


class AgentSummary(BaseModel):
    """Lightweight agent summary for listings."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None = None
    channels: list[str]
    is_active: bool
    access_level: AgentAccessLevel
    role_ids: list[str] = Field(default_factory=list, description="List of role IDs assigned to this agent")
    organization_id: UUID | None = None
    owner_user_id: UUID | None = None
    created_at: datetime
    llm_profile_id: UUID | None = None
    dependency_count: int = Field(default=0, description="Number of tool dependencies this agent uses")
    mcp_connection_count: int = Field(
        default=0,
        description="Number of MCP connections explicitly granted to this agent.",
    )
    logo: str | None = Field(
        default=None,
        description="Inline presentation logo as a data URL when explicitly requested.",
    )
    logo_url: str | None = Field(
        default=None,
        description="Versioned presentation-logo URL, or null when no logo is set.",
    )
    logo_version: str | None = Field(default=None, description="Presentation-logo content hash.")
    stats: AgentStatsResponse | None = Field(
        default=None,
        description="Per-agent run stats when explicitly requested by the list caller.",
    )
    is_solution_managed: bool = Field(default=False, description="True if managed by a deployed Solution (read-only on platform)")
    solution_id: UUID | None = Field(default=None, description="UUID of the owning Solution install (null if not solution-managed)")

    @model_validator(mode="before")
    @classmethod
    def _derive_solution_managed(cls, data):
        """Derive is_solution_managed from the ORM's solution_id.

        The DTO field has no matching ORM attribute, so set a transient
        attribute on the ORM instance for from_attributes to read. This is a
        non-mapped attribute — SQLAlchemy ignores it for flush.
        """
        if not isinstance(data, dict) and hasattr(data, "solution_id"):
            try:
                data.is_solution_managed = data.solution_id is not None
            except (AttributeError, ValueError):
                pass  # read-only/detached instance — DTO default (False) applies
        return data

    @field_serializer("id")
    def serialize_id(self, v: UUID) -> str:
        return str(v)

    @field_serializer("organization_id", "owner_user_id", "solution_id", "llm_profile_id")
    def serialize_nullable_uuid(self, v: UUID | None) -> str | None:
        return str(v) if v else None

    @field_serializer("created_at")
    def serialize_dt(self, dt: datetime) -> str:
        return dt.isoformat()


# ==================== CONVERSATION MODELS ====================


class ConversationCreate(BaseModel):
    """Request model for creating a conversation."""
    agent_id: UUID | None = Field(default=None, description="ID of the agent to chat with (optional for agentless chat)")
    space_id: UUID | None = Field(default=None, description="Caller-owned private Chat space (optional)")
    channel: AgentChannel = Field(default=AgentChannel.CHAT)
    title: str | None = Field(default=None, max_length=500)


ChatSourceIcon = Literal["discord", "teams", "slack", "telegram", "github", "chat", "mail", "ticket", "phone", "channel"]
ChatSourceColor = Literal["blue", "purple", "teal", "green", "amber"]


class ConversationPublic(BaseModel):
    """Conversation output for API responses."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    agent_id: UUID | None = None
    user_id: UUID | None = None
    space_id: UUID | None = None
    channel: str
    needs_presentation: bool = False
    source_label: str | None = None
    source_icon: ChatSourceIcon | None = None
    source_color: ChatSourceColor | None = None
    title: str | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime
    # Computed fields (populated by query)
    message_count: int | None = None
    last_message_at: datetime | None = None
    agent_name: str | None = None
    read_only: bool = Field(default=False)

    @field_serializer("id")
    def serialize_uuid(self, v: UUID) -> str:
        return str(v)

    @field_serializer("user_id")
    def serialize_user_id(self, v: UUID | None) -> str | None:
        return str(v) if v is not None else None

    @field_serializer("agent_id", "space_id")
    def serialize_agent_id(self, v: UUID | None) -> str | None:
        return str(v) if v else None

    @field_serializer("created_at", "updated_at", "last_message_at")
    def serialize_dt(self, dt: datetime | None) -> str | None:
        return dt.isoformat() if dt else None


class ConversationSummary(BaseModel):
    """Lightweight conversation summary for sidebar listings."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    agent_id: UUID | None = None
    space_id: UUID | None = None
    agent_name: str | None = None
    source_label: str | None = None
    source_icon: ChatSourceIcon | None = None
    source_color: ChatSourceColor | None = None
    title: str | None = None
    updated_at: datetime
    last_message_preview: str | None = None
    read_only: bool = Field(default=False)

    @field_serializer("id")
    def serialize_uuid(self, v: UUID) -> str:
        return str(v)

    @field_serializer("agent_id", "space_id")
    def serialize_agent_id(self, v: UUID | None) -> str | None:
        return str(v) if v else None

    @field_serializer("updated_at")
    def serialize_dt(self, dt: datetime) -> str:
        return dt.isoformat()


ChatSpaceAppearance = Literal["folder", "development", "service"]


class ChatSpaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    appearance: ChatSpaceAppearance = "folder"


class ChatSpaceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=120)
    appearance: ChatSpaceAppearance | None = None

    @model_validator(mode="after")
    def require_change(self) -> "ChatSpaceUpdate":
        if self.name is None and self.appearance is None:
            raise ValueError("Provide a name or appearance.")
        return self


class ChatSpacePublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    appearance: ChatSpaceAppearance
    created_at: datetime
    updated_at: datetime

    @field_serializer("id")
    def serialize_id(self, value: UUID) -> str:
        return str(value)

    @field_serializer("created_at", "updated_at")
    def serialize_datetime(self, value: datetime) -> str:
        return value.isoformat()


class ConversationSpaceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    space_id: UUID | None = None


ThreadStatus = Literal["open", "waiting", "done"]


class ThreadShareRequest(BaseModel):
    """Persisted reader grants for one externally addressed thread."""

    model_config = ConfigDict(extra="forbid")

    user_ids: list[UUID] = Field(default_factory=list, max_length=100)
    role_ids: list[UUID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def require_subjects(self) -> "ThreadShareRequest":
        if not self.user_ids and not self.role_ids:
            raise ValueError("Select at least one user or role")
        if len(set(self.user_ids)) != len(self.user_ids) or len(set(self.role_ids)) != len(self.role_ids):
            raise ValueError("Users and roles must be unique")
        return self


class ThreadUpdateRequest(BaseModel):
    """Owner-managed operational state for an addressed thread."""

    model_config = ConfigDict(extra="forbid")

    status: ThreadStatus | None = None
    assignee_user_id: UUID | None = None

    @model_validator(mode="after")
    def require_change(self) -> "ThreadUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("Provide a status or assignee")
        return self


class ThreadGrantPublic(BaseModel):
    id: UUID
    user_id: UUID | None = None
    role_id: UUID | None = None
    granted_by_user_id: UUID
    created_at: datetime

    @field_serializer("id", "user_id", "role_id", "granted_by_user_id")
    def serialize_id(self, value: UUID | None) -> str | None:
        return str(value) if value is not None else None

    @field_serializer("created_at")
    def serialize_created_at(self, value: datetime) -> str:
        return value.isoformat()


class ThreadPublic(BaseModel):
    id: UUID
    address: dict
    owner_id: UUID
    organization_id: UUID | None = None
    status: ThreadStatus
    assignee_user_id: UUID | None = None
    grants: list[ThreadGrantPublic] = Field(default_factory=list)
    read_only: bool

    @field_serializer("id", "owner_id", "organization_id", "assignee_user_id")
    def serialize_thread_id(self, value: UUID | None) -> str | None:
        return str(value) if value is not None else None


class ChatWorkMark(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    label: str | None = Field(default=None, max_length=80)
    next_up: bool = False
    defer_until: datetime | None = None


class ChatWorkPreferenceState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    marks: dict[UUID, ChatWorkMark] = Field(default_factory=dict, max_length=500)
    order: list[UUID] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def validate_order(self) -> "ChatWorkPreferenceState":
        if len(set(self.order)) != len(self.order):
            raise ValueError("Next Up chats must be unique")
        return self


class ChatWorkPreferencePublic(BaseModel):
    revision: int
    state: ChatWorkPreferenceState


class ChatWorkPreferenceWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_revision: int = Field(ge=0)
    state: ChatWorkPreferenceState


# ==================== MESSAGE MODELS ====================


class AttachmentPublic(BaseModel):
    """Metadata for a file attached to a chat message."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    filename: str
    content_type: str
    size_bytes: int
    kind: Literal["attachment", "artifact"] = "attachment"

    @field_serializer("id")
    def serialize_id(self, value: UUID) -> str:
        return str(value)


class AttachmentUploadResponse(BaseModel):
    """Files accepted for the next message in a conversation."""

    attachments: list[AttachmentPublic]


class ChatArtifactPublic(AttachmentPublic):
    """A durable Chat file with enough context for the user's artifact library."""

    conversation_id: UUID | None = None
    message_id: UUID | None = None
    conversation_title: str | None = None
    created_at: datetime

    @field_serializer("conversation_id", "message_id")
    def serialize_parent_ids(self, value: UUID | None) -> str | None:
        return str(value) if value is not None else None

    @field_serializer("created_at")
    def serialize_created_at(self, value: datetime) -> str:
        return value.isoformat()


class ChatArtifactUpdate(BaseModel):
    """Editable metadata for a durable Chat file."""

    filename: str = Field(min_length=1, max_length=500)

    @field_validator("filename")
    @classmethod
    def validate_filename(cls, value: str) -> str:
        cleaned = value.strip()
        if cleaned in {"", ".", ".."} or "/" in cleaned or "\\" in cleaned:
            raise ValueError("Enter a filename without folders.")
        return cleaned


class ChatModelProfilePublic(BaseModel):
    """One administrator-governed reusable model profile exposed in Chat."""

    id: UUID
    name: str
    label: str
    capabilities: ModelCapabilities

    @field_serializer("id")
    def serialize_id(self, value: UUID) -> str:
        return str(value)


class ChatModelProfilesResponse(BaseModel):
    """Enabled Chat model profiles and the default selection."""

    profiles: list[ChatModelProfilePublic]
    default_profile_id: UUID | None = None

    @field_serializer("default_profile_id")
    def serialize_default_profile_id(self, value: UUID | None) -> str | None:
        return str(value) if value else None


class MessagePublic(BaseModel):
    """Message output for API responses."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    role: MessageRole
    content: str | None = None
    scheduled_at: datetime | None = None
    # Display-only external author label for addressed-thread correspondence.
    author: str | None = None
    attachments: list[AttachmentPublic] = Field(default_factory=list)
    tool_calls: list[ToolCall] | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    execution_id: str | None = Field(default=None, description="Execution ID for tool results (for fetching logs)")
    # New fields for TOOL_CALL messages
    tool_state: Literal["running", "completed", "error"] | None = Field(default=None, description="Tool execution state")
    tool_result: Any | None = Field(default=None, description="Result from tool execution")
    tool_input: dict[str, Any] | None = Field(default=None, description="Input arguments for tool call")
    subagent: SubagentActivity | None = None
    token_count_input: int | None = None
    token_count_output: int | None = None
    model: str | None = None
    duration_ms: int | None = None
    sequence: int
    created_at: datetime

    @field_serializer("id", "conversation_id")
    def serialize_uuid(self, v: UUID) -> str:
        return str(v)

    @field_serializer("created_at")
    def serialize_dt(self, dt: datetime) -> str:
        return dt.isoformat()


# ==================== CHAT REQUEST/RESPONSE MODELS ====================


class ChatRequest(BaseModel):
    """Request for sending a chat message."""
    message: str = Field(default="", max_length=100000)
    stream: bool = Field(default=True, description="Whether to stream the response")
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=5)
    model_profile_id: UUID | None = None

    @model_validator(mode="after")
    def require_content(self):
        if not self.message.strip() and not self.attachment_ids:
            raise ValueError("A message or attachment is required")
        return self


class ChatResponse(BaseModel):
    """Response from chat completion (non-streaming)."""
    message_id: UUID
    content: str
    tool_calls: list[ToolCall] | None = None
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    token_count_input: int | None = None
    token_count_output: int | None = None
    duration_ms: int | None = None
    finish_reason: str | None = None
    incomplete: bool | None = None

    @field_serializer("message_id")
    def serialize_uuid(self, v: UUID) -> str:
        return str(v)


class ChatRunCreateRequest(BaseModel):
    """Request for durable chat submission."""

    timezone: str | None = Field(default=None, max_length=100, description="IANA time zone for scheduling from Chat.")

    conversation_id: UUID | None = Field(
        default=None,
        description="Conversation to append to. Omit to create a new chat conversation.",
    )
    content: str = Field(default="", max_length=100000)
    client_run_id: UUID | None = Field(
        default=None,
        description="Client-provided idempotency key for the run. Server creates one if omitted.",
    )
    user_message_id: UUID | None = Field(
        default=None,
        description="Client-generated UUID for the persisted user message. Server creates one if omitted.",
    )
    agent_id: UUID | None = Field(
        default=None,
        description="Optional agent override. Null means use the conversation's current agent (or agentless chat).",
    )
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=5)
    model_profile_id: UUID | None = None
    reply_to_tool_call_id: str | None = Field(
        default=None,
        max_length=255,
        description="Deferred specialist question this message answers.",
    )

    @model_validator(mode="after")
    def require_content(self):
        if not self.content.strip() and not self.attachment_ids:
            raise ValueError("A message or attachment is required")
        return self


class ChatRunCreateResponse(BaseModel):
    """Response from durable chat submission."""

    run_id: UUID
    conversation: ConversationPublic
    user_message: MessagePublic
    status: str
    idempotent: bool = False

    @field_serializer("run_id")
    def serialize_uuid(self, v: UUID) -> str:
        return str(v)


class AgentSwitch(BaseModel):
    """Agent switch event during chat."""
    agent_id: str = Field(..., description="ID of the agent switched to")
    agent_name: str = Field(..., description="Name of the agent switched to")
    reason: str = Field(default="", description="Reason for the switch (e.g., '@mention', 'routed')")


class ContextWarning(BaseModel):
    """Context window warning/compaction event."""
    current_tokens: int = Field(..., description="Estimated current token count")
    max_tokens: int = Field(..., description="Configured threshold")
    action: str = Field(..., description="'warning' or 'compacted'")
    message: str = Field(..., description="Human-readable explanation")


class ToolProgressLog(BaseModel):
    """Log entry for tool execution progress."""
    level: str = Field(..., description="Log level: debug, info, warning, error")
    message: str = Field(..., description="Log message")


class ToolProgress(BaseModel):
    """Tool execution progress update."""
    tool_call_id: str = Field(..., description="ID of the tool call")
    execution_id: str | None = Field(default=None, description="Execution ID for tracking")
    status: str | None = Field(default=None, description="Status: pending, running, success, failed, timeout")
    log: ToolProgressLog | None = Field(default=None, description="Log entry if this is a log update")


class ChatContextUsage(BaseModel):
    """Context and cached input for the latest request in the Chat conversation."""

    input_tokens: int = Field(ge=0)
    context_window: int | None = Field(default=None, gt=0)
    cache_read_tokens: int = Field(ge=0)
    model_profile_id: UUID

    @field_serializer("model_profile_id")
    def serialize_model_profile_id(self, value: UUID) -> str:
        return str(value)


class ChatStreamChunk(BaseModel):
    """
    Unified streaming chat response chunk.

    This is the single source of truth for streaming chunk format.
    """

    type: Literal[
        # Regular agent types
        "message_start",
        "delta",
        "assistant_message_end",
        "tool_call",
        "tool_progress",
        "tool_result",
        "artifact_started",
        "artifact_ready",
        "artifact_failed",
        "agent_switch",
        "context_warning",
        "context_usage",
        "run_status",
        "title_update",
        "done",
        "cancelled",
        "error",
    ]

    # Text content (for delta)
    content: str | None = None

    # Tool-related fields
    tool_call: ToolCall | None = None
    tool_progress: ToolProgress | None = None
    tool_result: ToolResult | None = None
    artifact: ArtifactRef | None = None
    execution_id: str | None = Field(default=None, description="Execution ID for tool_call chunks")

    # Agent switch and context warning
    agent_switch: AgentSwitch | None = None
    context_warning: ContextWarning | None = None
    context_usage: ChatContextUsage | None = None

    # Message IDs
    message_id: str | None = None
    user_message_id: str | None = Field(default=None, description="Real UUID of user message (sent in message_start)")
    assistant_message_id: str | None = Field(default=None, description="Real UUID of assistant message (sent in message_start)")
    local_id: str | None = Field(default=None, description="Client-generated ID echoed back for optimistic update reconciliation")

    # Conversation ID (for routing chunks to correct conversation)
    conversation_id: str | None = None

    # Usage metrics (for done)
    token_count_input: int | None = None
    token_count_output: int | None = None
    duration_ms: int | None = None
    finish_reason: str | None = None
    incomplete: bool | None = None
    run_status: str | None = None

    # Error info
    error: str | None = None

    # Title update (for title_update type)
    title: str | None = None

    # Message boundary fields (for assistant_message_end)
    stop_reason: str | None = Field(default=None, description="Why message ended: 'tool_use' or 'end_turn'")


class ChatRunEventPublic(BaseModel):
    """Versioned event envelope broadcast over chat:{conversation_id}."""

    type: Literal["chat_run_event"] = "chat_run_event"
    protocol_version: Literal[1] = 1
    event_id: UUID
    sequence: int
    conversation_id: UUID
    run_id: UUID
    occurred_at: datetime
    kind: str
    status: str
    payload: ChatStreamChunk

    @field_serializer("event_id", "conversation_id", "run_id")
    def serialize_uuid(self, v: UUID) -> str:
        return str(v)

    @field_serializer("occurred_at")
    def serialize_dt(self, v: datetime) -> str:
        return v.isoformat()


class ChatRunPublic(BaseModel):
    """Run status needed to reconstruct the realtime chat projection."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    agent_id: UUID | None = None
    status: str
    error: str | None = None
    created_at: datetime
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @field_serializer("id", "conversation_id")
    def serialize_uuid(self, v: UUID) -> str:
        return str(v)

    @field_serializer("agent_id")
    def serialize_optional_uuid(self, v: UUID | None) -> str | None:
        return str(v) if v else None

    @field_serializer("created_at")
    def serialize_dt(self, v: datetime) -> str:
        return v.isoformat()

    @field_serializer("started_at", "completed_at")
    def serialize_optional_dt(self, v: datetime | None) -> str | None:
        return v.isoformat() if v else None


class ChatRunStateResponse(BaseModel):
    """Authoritative snapshot for a chat conversation and its active run."""

    conversation: ConversationPublic
    active_run: ChatRunPublic | None = None
    messages: list[MessagePublic] = Field(default_factory=list)
    events: list[ChatRunEventPublic] = Field(default_factory=list)
    latest_sequence: int = 0
    context_usage: ChatContextUsage | None = None


class ChatRunCancelResponse(BaseModel):
    run_id: UUID
    status: Literal["cancelling", "cancelled"]

    @field_serializer("run_id")
    def serialize_uuid(self, v: UUID) -> str:
        return str(v)


# ==================== ROLE ASSIGNMENT MODELS ====================


class RoleAgentsResponse(BaseModel):
    """Response for getting agents assigned to a role."""
    agent_ids: list[str] = Field(default_factory=list)


class AssignAgentsToRoleRequest(BaseModel):
    """Request for assigning agents to a role."""
    agent_ids: list[str] = Field(..., min_length=1)


# ==================== UNIFIED TOOLS ====================


class ToolInfo(BaseModel):
    """
    Unified tool information for both system and workflow tools.

    Used by the /api/tools endpoint to provide a single view of all available tools.
    """
    id: str = Field(..., description="Tool ID (UUID for workflows, name for system tools)")
    name: str = Field(..., description="Display name")
    description: str = Field(..., description="What the tool does")
    type: str = Field(..., description="Tool type: 'system' or 'workflow'")
    category: str | None = Field(default=None, description="Category for grouping (workflows only)")
    default_enabled_for_coding_agent: bool = Field(
        default=False,
        description="Whether this tool is enabled by default for coding agents"
    )
    is_active: bool = Field(
        default=True,
        description="Whether the workflow tool is active (always true for system tools)"
    )
    organization_id: str | None = Field(
        default=None,
        description="Owning organization UUID (workflow tools only; null = global tool or system tool)"
    )
    organization_name: str | None = Field(
        default=None,
        description="Owning organization display name (workflow tools only; null = global tool or system tool)"
    )


class ToolsResponse(BaseModel):
    """Response model for listing available tools."""
    tools: list[ToolInfo] = Field(default_factory=list)
