"""
Organization Context
Context object passed to all workflows with org data, config, secrets, and integrations

Execution Context - Unified context for all requests, workflows, and scripts

This replaces both ExecutionContext and ExecutionContext with a single,
unified context that works everywhere:
- HTTP endpoint handlers
- Workflows and data providers
- Scripts
- Bifrost SDK
- Repository queries
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from bifrost._context import collect_worker_secrets
from bifrost.models import ThreadTrigger

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

_MIN_SECRET_LENGTH = 4


def _public_snapshot(value: Any, secrets: tuple[str, ...], active: set[int]) -> Any:
    """Copy JSON-shaped diagnostics, scrubbing registered secrets and cycles.

    This SDK module must also work without server imports. Secret-wrapper
    strings expose get_secret_value; their JSON buffer must never pass through.
    """
    def scrub(text: str) -> str:
        for secret in secrets:
            text = text.replace(secret, "[REDACTED]")
        return text

    if isinstance(value, str):
        if callable(getattr(value, "get_secret_value", None)):
            return "[REDACTED]"
        return scrub(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (dict, list, tuple, set)):
        identity = id(value)
        if identity in active:
            return "[Circular Reference]"
        active.add(identity)
        try:
            if not isinstance(value, dict):
                return [_public_snapshot(item, secrets, active) for item in value]
            copied: dict[Any, Any] = {}
            occupied = set(value)
            for key, item in value.items():
                safe_key = _public_snapshot(key, secrets, active)
                if not isinstance(safe_key, (str, int, float, bool, type(None))):
                    safe_key = scrub(str(key))
                if safe_key != key:
                    # Redacted keys cannot overwrite an ordinary key or each other.
                    index = 1
                    safe_key = f"[REDACTED_KEY_{index}]"
                    while safe_key in occupied or safe_key in copied:
                        index += 1
                        safe_key = f"[REDACTED_KEY_{index}]"
                copied[safe_key] = _public_snapshot(item, secrets, active)
            return copied
        finally:
            active.remove(identity)
    # Match the persistence serializer's default=str behavior, then scrub it.
    return scrub(str(value))


@dataclass
class Organization:
    """Organization entity."""
    id: str
    name: str
    is_active: bool = True
    is_provider: bool = False

    @property
    def org_id(self) -> str:
        """Backwards compatibility: alias for id"""
        return self.id


@dataclass
class Caller:
    """User who triggered the execution."""
    user_id: str
    email: str
    name: str


@dataclass
class EventContext:
    """Event metadata for event-triggered workflow executions."""
    id: str
    type: str
    data: dict
    organization_id: str | None
    received_at: str


@dataclass
class ROIContext:
    """
    ROI tracking for workflow executions.

    Initialized from workflow defaults, can be modified during execution.
    Final values are captured when execution completes.
    """
    time_saved: int = 0   # Minutes saved, initialized from workflow default
    value: float = 0.0    # Value generated, initialized from workflow default


@dataclass
class ExecutionContext:
    """
    Unified execution context for all code execution.

    Provides:
    - User identity (user_id, email, name)
    - Scope (GLOBAL or organization ID)
    - Authorization (is_platform_admin, is_function_key)
    - Configuration and secrets
    - Workflow state tracking (logs, variables, checkpoints)

    Used everywhere:
    - HTTP handlers receive this from middleware
    - Workflows receive this as first parameter
    - Scripts have this available as `context`
    - Bifrost SDK accesses this via ContextVar
    - Repositories use this for scoped queries
    """

    # ==================== IDENTITY ====================
    user_id: str
    email: str
    name: str

    # ==================== SCOPE ====================
    scope: str  # "GLOBAL" or organization ID
    organization: Organization | None  # None for GLOBAL scope

    # ==================== AUTHORIZATION ====================
    is_platform_admin: bool
    is_function_key: bool

    # ==================== EXECUTION ====================
    execution_id: str
    # UTC deadline for a timed workflow; None when timeout_seconds=0.
    workflow_deadline: datetime | None = None
    workflow_timeout_seconds: int | None = None
    workflow_name: str = field(default="")  # Name of the executing workflow
    is_agent: bool = False  # True when triggered by an autonomous agent
    # Durable provenance is server-controlled; unknown is conservative for
    # executions created before this field existed or without a proven origin.
    execution_origin: str = field(default="unknown")
    agent_id: str | None = field(default=None)
    # Trusted conversation turn supplied only when an agent directly launches
    # a workflow tool. It is intentionally not inherited by nested workflows.
    thread_trigger: ThreadTrigger | None = field(default=None)
    # Current original-user authority, resolved by the runtime authorizer.
    # It is separate from the effective actor's is_platform_admin fact.
    original_user_is_platform_admin: bool = field(default=False)
    original_user_id: str | None = field(default=None)
    # Shared file workspace inherited by nested tools. Chat uses the
    # conversation id; autonomous/coding runs use their root run id.
    artifact_workspace_id: str | None = field(default=None)
    # The install this execution belongs to, when the workflow is solution-managed.
    # The SDK appends it to name lookups (tables/configs) so they resolve the
    # install's OWN entity first, then _repo/. None for plain _repo/ executions.
    solution_id: str | None = field(default=None)

    # ==================== PLATFORM ====================
    # Public URL for constructing external links (e.g., workflow URLs, execution URLs)
    public_url: str = field(default="http://localhost:8000")

    # ==================== DATABASE SESSION ====================
    # Database session for SDK operations (injected during execution)
    _db: "AsyncSession | None" = field(default=None, repr=False)

    # ==================== EXECUTION PARAMETERS ====================
    # All parameters passed to the workflow/script execution
    # Access via context.parameters.get('param_name') or context.parameters['param_name']
    parameters: dict[str, Any] = field(default_factory=dict)

    # ==================== LAUNCH WORKFLOW DATA ====================
    # Results from the launch workflow (pre-execution context population)
    # Access via context.startup (None if no launch workflow)
    startup: Any | None = field(default=None)

    # Validated values submitted through a form. These remain separate from
    # signed embed context so browser fields can never overwrite trusted data.
    form_inputs: dict[str, Any] = field(default_factory=dict)

    # HMAC-verified embed values. Empty for authenticated and public forms.
    embed: dict[str, Any] = field(default_factory=dict)

    # ==================== EVENT ====================
    # Populated when a workflow is triggered by an Event row (topic, webhook, schedule).
    # Access via context.event.type, context.event.data, etc.
    event: "EventContext | None" = field(default=None)

    # ==================== ROI ====================
    # ROI tracking - initialized from workflow defaults, modifiable during execution
    roi: ROIContext = field(default_factory=ROIContext)

    # ==================== WORKFLOW STATE (private) ====================
    _integration_cache: dict = field(default_factory=dict)
    _integration_calls: list = field(default_factory=list)
    _dynamic_secrets: set[str] = field(default_factory=set, repr=False)
    _scope_override: str | None = field(default=None, repr=False)

    # ==================== COMPUTED PROPERTIES ====================

    @property
    def org_id(self) -> str | None:
        """Organization ID (None for GLOBAL scope)"""
        if self._scope_override is not None:
            return self._scope_override
        return self.organization.id if self.organization else None

    @property
    def org_name(self) -> str | None:
        """Organization name (None for GLOBAL scope)"""
        return self.organization.name if self.organization else None

    @property
    def is_global_scope(self) -> bool:
        """True if executing in GLOBAL scope (no organization)"""
        return self.scope == "GLOBAL"

    def set_scope(self, org_id: str | None) -> None:
        """Select the scope sent on subsequent SDK calls.

        Selection grants no authority; the API checks current original-user
        reach and the operation permission for every request.
        """
        original_org_id = self.organization.id if self.organization else None
        self._scope_override = None if org_id is None or org_id == original_org_id else org_id

    @property
    def db(self) -> "AsyncSession":
        """
        Database session for SDK operations.

        Raises:
            RuntimeError: If no database session is available
        """
        if self._db is None:
            raise RuntimeError(
                "No database session available. "
                "SDK operations require a database context."
            )
        return self._db

    @property
    def executed_by(self) -> str:
        """Backwards compatibility: alias for user_id"""
        return self.user_id

    @property
    def executed_by_email(self) -> str:
        """Backwards compatibility: alias for email"""
        return self.email

    @property
    def executed_by_name(self) -> str:
        """Backwards compatibility: alias for name"""
        return self.name

    def to_public_dict(self) -> dict[str, Any]:
        """Copy non-private fields for persistence, redacting registered secrets."""
        return _public_snapshot({
            "user_id": self.user_id,
            "email": self.email,
            "name": self.name,
            "scope": self.scope,
            "organization": {
                "id": self.organization.id,
                "name": self.organization.name,
                "is_active": self.organization.is_active,
                "is_provider": self.organization.is_provider,
            } if self.organization else None,
            "is_platform_admin": self.is_platform_admin,
            "is_function_key": self.is_function_key,
            "execution_id": self.execution_id,
            "workflow_deadline": (
                self.workflow_deadline.isoformat() if self.workflow_deadline else None
            ),
            "workflow_timeout_seconds": self.workflow_timeout_seconds,
            "workflow_name": self.workflow_name,
            "is_agent": self.is_agent,
            "execution_origin": self.execution_origin,
            "agent_id": self.agent_id,
            "original_user_is_platform_admin": self.original_user_is_platform_admin,
            "original_user_id": self.original_user_id,
            "artifact_workspace_id": self.artifact_workspace_id,
            "public_url": self.public_url,
            "parameters": self.parameters,
            "startup": self.startup,
            "form_inputs": self.form_inputs,
            "embed": self.embed,
            "roi": {
                "time_saved": self.roi.time_saved,
                "value": self.roi.value,
            },
        }, tuple(sorted(self._collect_secret_values(), key=len, reverse=True)), set())

    # ==================== STATE TRACKING ====================

    def _track_integration_call(
        self,
        integration: str,
        method: str,
        endpoint: str,
        status_code: int,
        duration_ms: int,
        error: str | None = None
    ) -> None:
        """
        Track external integration call.

        Called automatically by integration clients.
        """
        call_record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "integration": integration,
            "method": method,
            "endpoint": endpoint,
            "status_code": status_code,
            "duration_ms": duration_ms,
            "error": error,
            "success": status_code < 400 and not error
        }
        self._integration_calls.append(call_record)

    async def finalize_execution(self) -> dict[str, Any]:
        """
        Get final execution state for persistence.

        Called automatically at end of execution.

        Returns:
            Dict with integration_calls
        """
        return {
            "integration_calls": self._integration_calls,
        }

    def _collect_secret_values(self) -> set[str]:
        """
        Collect all registered secret values for scrubbing.

        Returns a set of plaintext secret values that should be redacted
        from execution output. Secrets are registered dynamically via
        _register_dynamic_secret() (called by SDK modules like
        integrations.get() and config.get()).
        """
        return self._dynamic_secrets | collect_worker_secrets()

    def _register_dynamic_secret(self, value: str | None) -> None:
        """Register a dynamically obtained secret value for output scrubbing."""
        if value and len(value) >= _MIN_SECRET_LENGTH:
            self._dynamic_secrets.add(value)


# Backward compatibility alias
OrganizationContext = ExecutionContext
