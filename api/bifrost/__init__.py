"""
Bifrost Platform SDK

Provides Python API access to platform features from workflows.

All SDK methods are async and must be awaited.

Usage:
    from bifrost import organizations, workflows, files, forms, executions, roles
    from bifrost import config, integrations, ai, knowledge, tables

Example:
    # AI Completions
    response = await ai.complete("Summarize this text...")
    print(response.content)

    # Structured AI output with Pydantic
    from pydantic import BaseModel
    class Summary(BaseModel):
        title: str
        points: list[str]
    result = await ai.complete("Summarize...", response_format=Summary)
    print(result.title)  # Typed!

    # AI with RAG context
    response = await ai.complete(
        "What is our refund policy?",
        knowledge=["policies", "faq"]
    )

    # Streaming AI
    async for chunk in ai.stream("Write a story..."):
        print(chunk.content, end="")

    # Knowledge Store (RAG)
    await knowledge.store(
        "Our refund policy allows 30-day returns.",
        namespace="policies",
        key="refund-policy"
    )
    results = await knowledge.search("return policy", namespace="policies")
    for doc in results:
        print(doc.content, doc.score)

    # Create an organization
    org = await organizations.create("Acme Corp", domain="acme.com")

    # List workflows
    wf_list = await workflows.list()
    for wf in wf_list:
        print(wf.name, wf.description)

    # File operations (async)
    await files.write("data/temp.txt", "content", location="temp")
    data = await files.read("data/customers.csv", location="workspace")

    # List executions
    recent = await executions.list(limit=10)
    for execution in recent:
        print(f"{execution.workflow_name}: {execution.status}")

    # Create a role
    role = await roles.create("Manager", description="Can manage team data")

    # Manage configuration
    await config.set("api_url", "https://api.example.com")
    url = await config.get("api_url")
    cfg = await config.list()
    print(cfg.api_url)  # Dot notation access

    # Get integration with OAuth tokens
    integration = await integrations.get("HaloPSA")
    if integration and integration.oauth:
        client_id = integration.oauth.client_id
        refresh_token = integration.oauth.refresh_token
"""

# SDK Modules
# Most modules are imported eagerly — they share a common httpx dependency via .client.
# The ai module is lazy-loaded via __getattr__ because it pulls in openai/anthropic
# (~1,078 modules) which are only needed if a workflow calls ai.complete().
from .api import api
from .config import config
from .connections import connections
from .events import events
from .executions import executions
from .files import files
from .forms import forms
from .integrations import integrations
from .knowledge import knowledge
from .organizations import organizations
from .roles import roles
from .tables import tables
from .users import users
from .workflows import workflows
from .agents import agents
from .threads import threads
from .artifacts import artifacts
from .reports import reports
from .solutions import SecretString, solutions

# SDK Models (single source of truth)
from .models import (
    Organization,
    Role,
    UserPublic,
    FormPublic,
    WorkflowMetadata,
    WorkflowExecution,
    AgentRun,
    AgentAddressedResult,
    AgentConversationAddress,
    ThreadAppendResponse,
    ThreadGrantPublic,
    ThreadPublic,
    AgentRunHandle,
    AgentRunPending,
    IntegrationData,
    OAuthCredentials,
    IntegrationMappingResponse,
    ConnectionFieldInspection,
    ConnectionFieldSource,
    ConfigData,
    AIResponse,
    AIStreamChunk,
    AIInputFile,
    ArtifactRef,
    KnowledgeDocument,
    NamespaceInfo,
    TableInfo,
    DocumentData,
    DocumentList,
    DocumentCountGroup,
    DocumentCountResult,
    BatchResult,
    BatchDeleteResult,
    BulkUpsertResult,
)

# ExecutionContext lives in bifrost/ — available in both CLI and platform
from ._execution_context import ExecutionContext
from ._service_runtime import attach_service_runtime as _attach_service_runtime

import typing as _typing

# Type checkers analyse the platform imports below as the standalone SDK, which
# has no `src` package. An unresolvable `from src... import` would hand these
# names to the module __getattr__, typing them as the lazy `ai` class.

# Import decorators - try platform module first, fall back to local SDK version
if _typing.TYPE_CHECKING:
    from .decorators import workflow, data_provider, tool, service, export
else:
    try:
        from src.sdk.decorators import workflow, data_provider, tool, service
    except ImportError:
        # CLI/standalone mode - use local decorators
        from .decorators import workflow, data_provider, tool, service
        _ = WorkflowMetadata  # noqa: F401 - re-exported from .models above
    from .decorators import export

# Import context proxy for accessing ExecutionContext without parameter
from ._context import context

# SDK Errors - shared with the platform, which re-exports them from src.sdk.errors
from ._errors import (
    ConfigurationError,
    IntegrationError,
    NeedsReauthError,
    UserError,
    ValidationError,
    WorkflowError,
)

# Enums - try platform module first, fall back to local definitions
# NOTE: We load src/models/enums.py directly via spec_from_file_location instead of
# `from src.models.enums import ...` because the normal import triggers
# src/models/__init__.py which eagerly loads ALL ORM models → sqlalchemy → fastapi
# (~200 modules, ~50MB). Worker subprocesses never need sqlalchemy.
try:
    import importlib.util as _imputil
    from pathlib import Path as _Path
    _enums_path = _Path(__file__).parent.parent / "src" / "models" / "enums.py"
    _spec = _imputil.spec_from_file_location("_bifrost_enums", str(_enums_path))
    if _spec and _spec.loader:
        _enums_mod = _imputil.module_from_spec(_spec)
        _spec.loader.exec_module(_enums_mod)
        ExecutionStatus = _enums_mod.ExecutionStatus  # type: ignore[assignment,misc]
        ConfigType = _enums_mod.ConfigType  # type: ignore[assignment,misc]
        FormFieldType = _enums_mod.FormFieldType  # type: ignore[assignment,misc]
        del _enums_mod
    else:
        raise ImportError("Could not load enums")
    del _spec, _enums_path, _Path, _imputil
except (ImportError, ModuleNotFoundError, OSError):
    # Standalone-SDK fallback (no src/ on path). These MUST mirror
    # src/models/enums.py value-for-value — diverging members/values here ship
    # a CLI that silently produces wrong enum strings against the server.
    from enum import Enum

    class ExecutionStatus(str, Enum):  # type: ignore[no-redef]
        """Workflow execution status."""
        SCHEDULED = "Scheduled"
        PENDING = "Pending"
        RUNNING = "Running"
        SUCCESS = "Success"
        FAILED = "Failed"
        TIMEOUT = "Timeout"
        STUCK = "Stuck"
        COMPLETED_WITH_ERRORS = "CompletedWithErrors"
        CANCELLING = "Cancelling"
        CANCELLED = "Cancelled"

    class ConfigType(str, Enum):  # type: ignore[no-redef]
        """Configuration value type."""
        STRING = "string"
        INT = "int"
        BOOL = "bool"
        JSON = "json"
        SECRET = "secret"

    class FormFieldType(str, Enum):  # type: ignore[no-redef]
        """Form field type."""
        TEXT = "text"
        EMAIL = "email"
        NUMBER = "number"
        SELECT = "select"
        MULTI_SELECT = "multi_select"
        CHECKBOX = "checkbox"
        TEXTAREA = "textarea"
        RADIO = "radio"
        DATE = "date"
        DATETIME = "datetime"
        MARKDOWN = "markdown"
        HTML = "html"
        FILE = "file"

# Lazy-load the ai module on first access.
# bifrost.ai imports openai + anthropic (~1,078 modules, ~100MB) which are only
# needed if a workflow calls ai.complete(). Lazy loading means lightweight
# workflows never pay this cost. Type checkers see the class __getattr__
# returns, not the bifrost.ai submodule of the same name.
if _typing.TYPE_CHECKING:
    from .ai import ai


def __getattr__(name: str):
    if name == "ai":
        from .ai import ai
        globals()["ai"] = ai  # Cache so __getattr__ is not called again
        return ai
    raise AttributeError(f"module 'bifrost' has no attribute {name!r}")


__all__ = [
    # SDK Modules
    'agents',
    'artifacts',
    'api',
    'ai',
    'config',
    'connections',
    'events',
    'executions',
    'files',
    'forms',
    'integrations',
    'knowledge',
    'organizations',
    'roles',
    'reports',
    'solutions',
    'tables',
    'users',
    'workflows',
    'threads',
    # SDK Models
    'Organization',
    'Role',
    'UserPublic',
    'FormPublic',
    'WorkflowMetadata',
    'WorkflowExecution',
    'AgentRun',
    'AgentAddressedResult',
    'AgentConversationAddress',
    'ThreadAppendResponse',
    'ThreadGrantPublic',
    'ThreadPublic',
    'AgentRunHandle',
    'AgentRunPending',
    'IntegrationData',
    'OAuthCredentials',
    'IntegrationMappingResponse',
    'ConnectionFieldInspection',
    'ConnectionFieldSource',
    'ConfigData',
    'AIResponse',
    'AIStreamChunk',
    'AIInputFile',
    'ArtifactRef',
    'KnowledgeDocument',
    'NamespaceInfo',
    'TableInfo',
    'DocumentData',
    'DocumentList',
    'DocumentCountGroup',
    'DocumentCountResult',
    'BatchResult',
    'BatchDeleteResult',
    'BulkUpsertResult',
    'SecretString',
    # Decorators
    'workflow',
    'data_provider',
    'tool',
    'service',
    'export',
    # Context
    'context',
    'ExecutionContext',
    # Enums
    'ExecutionStatus',
    'ConfigType',
    'FormFieldType',
    # Errors
    'UserError',
    'WorkflowError',
    'ValidationError',
    'IntegrationError',
    'NeedsReauthError',
    'ConfigurationError',
]

import os as _os  # noqa: E402  -- kept below __all__ so it isn't re-exported
import subprocess as _subprocess  # noqa: E402


def _compute_version() -> str:
    if v := _os.environ.get("BIFROST_VERSION"):
        return v
    try:
        return _subprocess.check_output(
            ["git", "describe", "--tags", "--always", "--dirty"],
            text=True,
            stderr=_subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"


__version__ = _compute_version()

# Bind the supervision namespace (service.ready/is_stopping/...) to
# whichever `service` object the decorator import above selected, so the
# namespace exists immediately after `import bifrost` in every mode
# (platform and CLI/standalone). Kept down here with the other late
# statements so module-level imports above stay E402-clean.
_attach_service_runtime(service)
