"""
SQLAlchemy ORM Models for Bifrost

Pure database models using SQLAlchemy 2.0 declarative style.
These models define the database schema and relationships.

For API schemas (Create/Update/Public), see schemas.py
"""

from src.models.orm.agent_intake import AgentConversationAddress, AgentIntakeReceipt, ThreadMessageReceipt
from src.models.orm.thread_grants import ThreadGrant
from src.models.orm.agent_prompt_history import AgentPromptHistory
from src.models.orm.oauth_clients import OAuthClientRegistration
from src.models.orm.agent_run_flag_conversations import AgentRunFlagConversation
from src.models.orm.agent_run_verdict_history import AgentRunVerdictHistory
from src.models.orm.chat_routines import ChatRoutine
from src.models.orm.chat_spaces import ChatSpace
from src.models.orm.chat_work_preferences import UserChatWorkPreference
from src.models.orm.agent_runs import AgentRun, AgentRunStep
from src.models.orm.summary_backfill_job import SummaryBackfillJob
from src.models.orm.agents import Agent, AgentDelegation, AgentRole, AgentTool, Conversation, ConversationToolInvocation, Message, MessageAttachment
from src.models.orm.ai_usage import AIModelPricing, AIUsage
from src.models.orm.ai_models import AIEmbeddingConfig, AIModelAssignment, AIModelCatalog, AIModelProfile, AIProviderConnection
from src.models.orm.app_embed_secrets import AppEmbedSecret
from src.models.orm.artifacts import Artifact
from src.models.orm.platform_jobs import PlatformJob
from src.models.orm.platform_job_memory_profiles import PlatformJobMemoryProfile
from src.models.orm.scheduler_leases import SchedulerLease
from src.models.orm.work_dispatches import WorkDispatch
from src.models.orm.execution_workers import ExecutionWorker, ExecutionWorkerClaim
from src.models.orm.package_changes import PackageChange
from src.models.orm.scheduler_diagnostics import (
    SchedulerReplica,
    SchedulerTaskRun,
    SchedulerTaskState,
    SystemDiagnosticLog,
)
from src.models.orm.form_embed_secrets import FormEmbedSecret
from src.models.orm.form_publications import FormPublication
from src.models.orm.federated_credentials import FederatedCredential
from src.models.orm.human_sessions import HumanAuthSession
from src.models.orm.magic_login import MagicLoginLink
from src.models.orm.app_roles import AppRole
from src.models.orm.applications import Application
from src.models.orm.audit import AuditLog
from src.models.orm.audit_archive import AuditArchiveSegment
from src.models.orm.payload_archive import PayloadArchiveSegment
from src.models.orm.authz import AuthzProtocolState, AuthzVersion
from src.models.orm.base import Base
from src.models.orm.branding import GlobalBranding
from src.models.orm.config import Config, SystemConfig
from src.models.orm.events import Event, EventDelivery, EventSource, EventSubscription, WebhookSource
from src.models.orm.executions import Execution, ExecutionLog
from src.models.orm.external_mcp import (
    AgentMCPConnection,
    MCPConnection,
    MCPConnectionTool,
    MCPServer,
    UserMCPCredential,
)
from src.models.orm.forms import Form, FormField, FormRole
from src.models.orm.integrations import Integration, IntegrationConfigSchema, IntegrationMapping
from src.models.orm.knowledge import KnowledgeStore
from src.models.orm.memory import MemoryEntry, MemoryStore
from src.models.orm.metrics import ExecutionMetricsDaily, KnowledgeStorageDaily, PlatformMetricsSnapshot, WorkflowROIDaily
from src.models.orm.mfa import MFARecoveryCode, TrustedDevice, UserMFAMethod, UserOAuthAccount
from src.models.orm.oauth import OAuthProvider, OAuthToken
from src.models.orm.organizations import Organization
from src.models.orm.pending_capture import PendingCaptureORM
from src.models.orm.solution_config_schema import SolutionConfigSchema
from src.models.orm.solution_deploy_jobs import SolutionDeployJob
from src.models.orm.solution_connection_schema import SolutionConnectionSchema
from src.models.orm.solution_file_location import SolutionFileLocation
from src.models.orm.solution_workflow_permission_requests import SolutionWorkflowPermissionRequest
from src.models.orm.solutions import Solution
from src.models.orm.solution_export_jobs import SolutionExportJob
from src.models.orm.custom_claims import CustomClaim
from src.models.orm.tables import Document, Table
from src.models.orm.users import Role, RolePermission, User, UserRole, UserRoleBoundary
from src.models.orm.user_invites import UserInvite
from src.models.orm.identity_providers import (
    IdentityProvider,
    IdentityProviderGroup,
    IdentityProviderGroupMapping,
    IdentityProviderGroupMember,
    IdentityProviderGroupRole,
    IdentityProviderToken,
    IdentityProviderUser,
    OrganizationDomain,
)
from src.models.orm.workflow_operation_usage import WorkflowOperationUsage
from src.models.orm.workflow_permissions import WorkflowPermissionGrant
from src.models.orm.workflow_roles import WorkflowRole
from src.models.orm.workflow_run_daily import WorkflowRunDaily
from src.models.orm.workflows import Workflow
from src.models.orm.workflow_conversions import WorkflowConversionAnalysisCache, WorkflowConversionReport
from src.models.orm.file_index import FileIndex, SolutionFileIndex
from src.models.orm.file_metadata import FileMetadata, FilePolicy
from src.models.orm.policy_rule import PolicyRule
from src.models.orm.product_updates import ProductUpdateReceipt
from src.models.orm.services import ServiceAttempt, ServiceDefinition, ServiceLog
from src.models.orm.specialist_threads import SpecialistThread
from src.models.orm.worker_metric import WorkerMetric
from src.models.orm.usage_metering import (
    FileStorageDaily,
    ResourceActivityActorDaily,
    ResourceActivityDaily,
    TableStorageDaily,
    UsageMeteringFlushReceipt,
)

__all__ = [
    "AgentConversationAddress",
    "AgentIntakeReceipt",
    "ThreadMessageReceipt",
    "ThreadGrant",
    "ChatRoutine",
    "ChatSpace",
    "UserChatWorkPreference",
    "OAuthClientRegistration",
    "HomeCollection",
    "HomeResourcePreference",
    # Base
    "Base",
    "WorkflowConversionAnalysisCache",
    "WorkflowConversionReport",
    # Organizations
    "Organization",
    # Solutions (installable surfaces)
    "Solution",
    "SolutionConfigSchema",
    "SolutionConnectionSchema",
    "SolutionFileLocation",
    "SolutionWorkflowPermissionRequest",
    "SolutionDeployJob",
    "SolutionExportJob",
    "PendingCaptureORM",
    # Applications (App Builder)
    "Application",
    "Artifact",
    "PlatformJob",
    "PlatformJobMemoryProfile",
    "SchedulerLease",
    "AuthzVersion",
    "AuthzProtocolState",
    "WorkDispatch",
    "ExecutionWorker",
    "ExecutionWorkerClaim",
    "PackageChange",
    "SchedulerReplica",
    "SchedulerTaskRun",
    "SchedulerTaskState",
    "SystemDiagnosticLog",
    "AppEmbedSecret",
    "AppRole",
    "FederatedCredential",
    # Users and Roles
    "User",
    "Role",
    "RolePermission",
    "UserRole",
    "UserRoleBoundary",
    "UserInvite",
    "IdentityProvider",
    "IdentityProviderGroup",
    "IdentityProviderGroupMapping",
    "IdentityProviderGroupMember",
    "IdentityProviderGroupRole",
    "IdentityProviderToken",
    "IdentityProviderUser",
    "OrganizationDomain",
    "HumanAuthSession",
    "MagicLoginLink",
    "ProductUpdateReceipt",
    # Agent Runs
    "AgentRun",
    "AgentRunFlagConversation",
    "AgentRunStep",
    "AgentRunVerdictHistory",
    "SummaryBackfillJob",
    # Agents
    "Agent",
    "AgentPromptHistory",
    "AgentTool",
    "AgentDelegation",
    "AgentRole",
    "Conversation",
    "ConversationToolInvocation",
    "Message",
    "MessageAttachment",
    "SpecialistThread",
    # AI Usage
    "AIModelPricing",
    "AIUsage",
    "AIModelAssignment",
    "AIEmbeddingConfig",
    "AIModelCatalog",
    "AIModelProfile",
    "AIProviderConnection",
    # Forms
    "Form",
    "FormField",
    "FormRole",
    "FormEmbedSecret",
    "FormPublication",
    # Executions
    "Execution",
    "ExecutionLog",
    # Config
    "Config",
    "SystemConfig",
    # Workflows
    "Workflow",
    "WorkflowOperationUsage",
    "WorkflowPermissionGrant",
    "WorkflowRole",
    # Services (supervised executables)
    "ServiceDefinition",
    "ServiceAttempt",
    "ServiceLog",
    # OAuth
    "OAuthProvider",
    "OAuthToken",
    # Integrations
    "Integration",
    "IntegrationConfigSchema",
    "IntegrationMapping",
    # Knowledge Store
    "KnowledgeStore",
    # Memory
    "MemoryStore",
    "MemoryEntry",
    # Audit
    "AuditLog",
    "AuditArchiveSegment",
    "PayloadArchiveSegment",
    # MFA
    "UserMFAMethod",
    "MFARecoveryCode",
    "TrustedDevice",
    "UserOAuthAccount",
    # Branding
    "GlobalBranding",
    # Metrics
    "ExecutionMetricsDaily",
    "KnowledgeStorageDaily",
    "PlatformMetricsSnapshot",
    "WorkflowROIDaily",
    "WorkflowRunDaily",
    # Workspace
    "FileIndex",
    "SolutionFileIndex",
    "FileMetadata",
    "FilePolicy",
    # Policy Rules
    "PolicyRule",
    # Worker Metrics
    "WorkerMetric",
    "ResourceActivityDaily",
    "ResourceActivityActorDaily",
    "UsageMeteringFlushReceipt",
    "TableStorageDaily",
    "FileStorageDaily",
    # Events
    "EventSource",
    "WebhookSource",
    "EventSubscription",
    "Event",
    "EventDelivery",
    # External MCP (client)
    "MCPServer",
    "MCPConnection",
    "MCPConnectionTool",
    "UserMCPCredential",
    "AgentMCPConnection",
    # Tables (App Builder)
    "Table",
    "Document",
    # Custom Claims
    "CustomClaim",
]

from src.models.orm.home import HomeCollection, HomeResourcePreference
