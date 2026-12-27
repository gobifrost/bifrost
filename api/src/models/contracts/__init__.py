"""Bifrost contract models organized by domain."""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from src.models._exports import CONTRACT_ALL, CONTRACT_EXPORTS

if TYPE_CHECKING:
    from shared.models import DeviceAuthorizeRequest  # noqa: F401
    from src.models.contracts.base import (  # noqa: F401
        DataProviderInputMode,
        IntegrationType,
        RetryPolicy,
    )
    from src.models.contracts.ai_models import (  # noqa: F401
        AIConnectionTestResponse,
        AIModelAssignmentKey,
        AIModelAssignmentResponse,
        AIModelAssignmentUpdate,
        AIModelProfileCreate,
        AIModelProfileMergeRequest,
        AIModelProfileMergeResponse,
        AIModelProfileResponse,
        AIModelProfileUpdate,
        AIModelsResponse,
        AIProviderConnectionCreate,
        AIProviderConnectionResponse,
        AIProviderConnectionSummary,
        AIProviderConnectionUpdate,
        AIProviderKind,
    )
    from src.models.contracts.organizations import (  # noqa: F401
        OrganizationBase,
        OrganizationCreate,
        OrganizationPublic,
        OrganizationTagsBulkUpdate,
        OrganizationUpdate,
    )
    from src.models.contracts.users import (  # noqa: F401
        AssignAppsToRoleRequest,
        AssignFormsToRoleRequest,
        AssignUsersToRoleRequest,
        AssignWorkflowsToRoleRequest,
        RoleAppsResponse,
        RoleBase,
        RoleConsumerCounts,
        RolePlacementSummary,
        RoleCreate,
        RoleFormsResponse,
        RolePublic,
        RoleUpdate,
        RoleUserSummary,
        RoleUsersResponse,
        RoleWorkflowsResponse,
        UnassignAgentsFromRoleRequest,
        UnassignAppsFromRoleRequest,
        UnassignFormsFromRoleRequest,
        UnassignUsersFromRoleRequest,
        UnassignWorkflowsFromRoleRequest,
        BulkUserFailure,
        BulkUserOperation,
        BulkUserResponse,
        UserBase,
        UserCreate,
        UserFormsResponse,
        UserPublic,
        UserRolesResponse,
        UserUpdate,
    )
    from src.models.contracts.auth import (  # noqa: F401
        AuthStatusResponse,
        DeviceCodeResponse,
        DeviceTokenErrorResponse,
        DeviceTokenRequest,
        DeviceTokenResponse,
        LoginResponse,
        MFAEnrollVerifyRequest,
        MFAEnrollVerifyResponse,
        MFARequiredResponse,
        MFASetupRequiredResponse,
        MFASetupResponse,
        MFASetupTokenRequest,
        MFAVerifyRequest,
        OAuthLoginRequest,
        OAuthProviderInfo,
        TokenRefresh,
    )
    from src.models.contracts.passkeys import (  # noqa: F401
        PasskeyAuthOptionsRequest,
        PasskeyAuthOptionsResponse,
        PasskeyAuthVerifyRequest,
        PasskeyDeleteResponse,
        PasskeyListResponse,
        PasskeyPublic,
        PasskeyRegistrationOptionsRequest,
        PasskeyRegistrationOptionsResponse,
        PasskeyRegistrationVerifyRequest,
        PasskeyRegistrationVerifyResponse,
    )
    from src.models.contracts.forms import (  # noqa: F401
        DataProviderInputConfig,
        FormCaptchaChallenge,
        FormCreate,
        FormConfirmationResponse,
        FormExecutionResponse,
        FormFieldOptionsRequest,
        FormFieldOptionsResponse,
        FormPublicationPublic,
        FormPublicationReview,
        FormPublicationUpdate,
        FormPublic,
        FormRuntimeDefinition,
        AuthenticatedFormRuntimeDefinition,
        FormSchema,
        FormSubmissionRequest,
        FormSubmissionResponse,
        FormStartupResponse,
        FormUpdate,
    )
    from src.models.contracts.applications import (  # noqa: F401
        AppFileUpdate,
        ApplicationCreate,
        ApplicationListResponse,
        ApplicationPublic,
        ApplicationPublishRequest,
        ApplicationUpdate,
    )
    from src.models.contracts.platform_jobs import (  # noqa: F401
        PlatformJobAccepted,
        PlatformJobCancelResponse,
        PlatformJobError,
        PlatformJobListResponse,
        PlatformJobProgress,
        PlatformJobPublic,
        PlatformJobStatus,
    )
    from src.models.contracts.scheduler_diagnostics import (  # noqa: F401
        SchedulerCapacityStatus,
        SchedulerDiagnosticsResponse,
        SchedulerLeaderStatus,
        SchedulerReplicaStatus,
        SchedulerTaskRunStatus,
        SchedulerTaskStatus,
        SystemDiagnosticLogPublic,
    )
    from src.models.contracts.agents import (  # noqa: F401
        AgentCreate,
        AgentPublic,
        AgentSummary,
        AgentUpdate,
        AssignAgentsToRoleRequest,
        ChatRequest,
        ChatResponse,
        ChatStreamChunk,
        ConversationCreate,
        ConversationPublic,
        ConversationSummary,
        MessagePublic,
        RoleAgentsResponse,
        ToolCall,
        ToolResult,
    )
    from src.models.contracts.audit import (  # noqa: F401
        AuditLogActor,
        AuditLogEntry,
        AuditLogListResponse,
    )
    from src.models.contracts.executions import (  # noqa: F401
        AIUsagePublicSimple,
        AIUsageTotalsSimple,
        CleanupTriggeredResponse,
        ExecutionLogPublic,
        ExecutionsListResponse,
        StuckExecutionsResponse,
        WorkflowExecution,
        WorkflowExecutionRequest,
        WorkflowExecutionResponse,
    )
    from src.models.contracts.config import (  # noqa: F401
        ConfigBase,
        ConfigCreate,
        ConfigResponse,
        ConfigUpdate,
        SetConfigRequest,
        UpdateConfigRequest,
    )
    from src.models.contracts.oauth import (  # noqa: F401
        CreateOAuthConnectionRequest,
        EntityIdPickerCandidate,
        OAuthCallbackRequest,
        OAuthCallbackResponse,
        OAuthConnection,
        OAuthConnectionDetail,
        OAuthConnectionSummary,
        OAuthCredentials,
        OAuthCredentialsModel,
        OAuthCredentialsResponse,
        OAuthFlowType,
        OAuthProviderBase,
        OAuthProviderCreate,
        OAuthProviderPublic,
        OAuthProviderUpdate,
        OAuthStatus,
        UpdateOAuthConnectionRequest,
    )
    from src.models.contracts.workflows import (  # noqa: F401
        AssignRolesToWorkflowRequest,
        DataProviderMetadata,
        RegisterWorkflowRequest,
        RegisterWorkflowResponse,
        ValidationIssue,
        WorkflowKeyCreateRequest,
        WorkflowKeyResponse,
        WorkflowMetadata,
        WorkflowParameter,
        WorkflowRolesResponse,
        WorkflowUpdateRequest,
        WorkflowValidationRequest,
        WorkflowValidationResponse,
        EntityUsage,
        WorkflowUsageStats,
        DeleteWorkflowRequest,
    )
    from src.models.contracts.dashboard import (  # noqa: F401
        DashboardMetricsResponse,
        ExecutionTimeSeriesBucket,
        ExecutionTimeSeriesResponse,
        ROISnapshot,
        ExecutionStats,
        RecentFailure,
        WorkflowMetricsResponse,
        WorkflowMetricsSummary,
    )
    from src.models.contracts.editor import (  # noqa: F401
        AffectedEntity,
        AvailableReplacement,
        FileConflictResponse,
        FileContentRequest,
        FileContentResponse,
        FileDiagnostic,
        FileMetadata,
        FileType,
        FileStatResponse,
        PendingDeactivation,
        SearchRequest,
        SearchSource,
        SearchMatch,
        SearchFileHit,
        SearchResponse,
        WorkflowIdConflict,
    )
    from src.models.contracts.files import (  # noqa: F401
        WatchSessionRequest,
    )
    from src.models.contracts.common import (  # noqa: F401
        BrandingSettings,
        BrandingTerm,
        BrandingTerminology,
        BrandingUpdateRequest,
        ErrorResponse,
        FileUploadRequest,
        FileUploadResponse,
        InstallPackageRequest,
        InstalledPackage,
        InstalledPackagesResponse,
        PackageInstallResponse,
        PackageUpdate,
        PackageUpdatesResponse,
        UploadedFileMetadata,
    )
    from src.models.contracts.scheduling import (  # noqa: F401
        CronValidationRequest,
        CronValidationResponse,
    )
    from src.models.contracts.github import (  # noqa: F401
        CommitHistoryResponse,
        CommitInfo,
        CompatibleReplacement,
        CompatibleReplacementsResponse,
        ConflictInfo,
        CreateRepoRequest,
        CreateRepoResponse,
        DeactivateWorkflowResponse,
        DetectedRepoInfo,
        FileChange,
        GitFileStatus,
        GitHubBranchInfo,
        GitHubBranchesResponse,
        GitHubConfigResponse,
        GitHubRepoInfo,
        GitHubReposResponse,
        GitRefreshStatusResponse,
        OrphanedWorkflowInfo,
        OrphanedWorkflowsResponse,
        PreflightIssue,
        PreflightResult,
        RecreateFileResponse,
        RemapWorkflowRequest,
        RemapWorkflowResponse,
        ReplaceWorkflowRequest,
        ReplaceWorkflowResponse,
        ValidateTokenRequest,
        WorkflowReference,
        GitOpRequest,
        SyncRequest,
        CommitRequest,
        ResolveRequest,
        DiffRequest,
        DiscardRequest,
        DiscardResult,
        ChangedFile,
        MergeConflict,
        FetchResult,
        WorkingTreeStatus,
        CommitResult,
        PullResult,
        PushResult,
        RepoStatusResponse,
        ResolveResult,
        SyncResult,
        AbortMergeResult,
        DiffResult,
    )
    from src.models.contracts.cli import (  # noqa: F401
        CLIConfigDeleteRequest,
        CLIConfigGetRequest,
        CLIConfigListRequest,
        CLIConfigSetRequest,
        CLIConfigValue,
        CLIFileDeleteRequest,
        CLIFileListRequest,
        CLIFileReadRequest,
        CLIFileWriteRequest,
    )
    from src.models.contracts.profile import (  # noqa: F401
        PasswordChange,
        ProfileResponse,
        ProfileUpdate,
    )
    from src.models.contracts.memory import (  # noqa: F401
        MemoryDeleteResponse,
        MemoryEntryList,
        MemoryEntryPublic,
        MemoryPlatformSettings,
        MemoryPlatformSettingsUpdate,
        MemorySaveRequest,
        MemorySearchRequest,
        MemorySearchResponse,
        MemorySearchResult,
        MemoryUserSettings,
        MemoryUserSettingsUpdate,
    )
    from src.models.contracts.required_instructions import (  # noqa: F401
        RequiredInstructionsResponse,
        RequiredInstructionsSettings,
    )
    from src.models.contracts.kubernetes import (  # noqa: F401
        KubernetesExecutionJobType,
        KubernetesExecutionSettings,
        KubernetesExecutionUpdate,
        KubernetesPolicyProvenance,
        KubernetesPolicyUpdate,
        KubernetesPolicyValues,
        KubernetesStatus,
    )
    from src.models.contracts.notifications import (  # noqa: F401
        NotificationCategory,
        NotificationCreate,
        NotificationListResponse,
        NotificationPublic,
        NotificationStatus,
        NotificationUpdate,
    )
    from src.models.contracts.external_mcp import (  # noqa: F401
        MCPServerCreate,
        MCPServerUpdate,
        MCPServerSummary,
        MCPServerPublic,
        MCPConnectionSummary,
        MCPConnectionPublic,
        MCPConnectionToolPublic,
        UserMCPCredentialPublic,
    )
    from src.models.contracts.integrations import (  # noqa: F401
        ConfigSchemaItem,
        ConfigItemType,
        IntegrationCreate,
        IntegrationUpdate,
        IntegrationResponse,
        IntegrationDetailResponse,
        IntegrationListResponse,
        IntegrationMappingCreate,
        IntegrationMappingUpdate,
        IntegrationMappingBatchItem,
        IntegrationMappingBatchRequest,
        IntegrationMappingBatchResponse,
        IntegrationMappingResponse,
        IntegrationMappingListResponse,
        EntityIdSourceUpdateRequest,
        MappingAuthorizeRequest,
        MappingAuthorizeResponse,
        OAuthConfigSummary,
        IntegrationTestRequest,
        IntegrationTestResponse,
    )
    from src.models.contracts.maintenance import (  # noqa: F401
        CleanupOrphanedResponse,
        DocsIndexResponse,
        OrphanedEntity,
        PreflightIssueResponse,
        PreflightResponse,
        ReimportJobResponse,
    )
    from src.models.contracts.roi import (  # noqa: F401
        ROISettingsRequest,
        ROISettingsResponse,
        ROISummaryResponse,
        WorkflowROIEntry,
        ROIByWorkflowResponse,
        OrganizationROIEntry,
        ROIByOrganizationResponse,
        ROITrendEntry,
        ROITrendsResponse,
    )
    from src.models.contracts.ai_usage import (  # noqa: F401
        AIModelPricingBase,
        AIModelPricingCreate,
        AIModelPricingUpdate,
        AIModelPricingPublic,
        AIModelPricingListItem,
        AIModelPricingListResponse,
        AIUsageBase,
        AIUsagePublic,
        AIUsageTotals,
        AIUsageByModel,
        UsageReportSummary,
        UsageTrend,
        WorkflowUsage,
        ConversationUsage,
        AgentUsage,
        OrganizationUsage,
        KnowledgeStorageUsage,
        KnowledgeStorageTrend,
        UsageReportResponse,
        WorkflowResourceReport,
        WorkflowResourceRun,
        WorkflowResourceSummary,
        WorkflowResourceWorkflow,
    )
    from src.models.contracts.export_import import (  # noqa: F401
        BulkExportRequest,
        ConfigExportFile,
        ExportMetadata,
        ImportResult,
        ImportResultItem,
        IntegrationExportFile,
        KnowledgeExportFile,
        TableExportFile,
    )
    from src.models.contracts.dependencies import (  # noqa: F401
        DependencyAvailabilityRequest,
        DependencyAvailabilityResponse,
    )
    from src.models.contracts.platform import (  # noqa: F401
        PoolsListResponse,
        PoolSummary,
        QueueItem,
        QueueStatusResponse,
    )

__all__ = list(CONTRACT_ALL)


def __getattr__(name: str) -> Any:
    export = CONTRACT_EXPORTS.get(name)
    if export is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    module_name, attr_name = export
    module = import_module(module_name)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value
