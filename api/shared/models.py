"""Small shared request and response models used outside a single API domain."""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from pydantic import (
    AfterValidator,
    AwareDatetime,
    Base64Bytes,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    field_validator,
    model_validator,
)


def _normalize_query_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    try:
        return value.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError("Timestamp is out of range in UTC") from exc


# Keep accepting offsetless timestamps and date-only values from existing clients.
UtcQueryDatetime = Annotated[datetime, AfterValidator(_normalize_query_datetime)]
# Execution logs have historically accepted Python's ISO 8601 forms, including compact ones.
IsoUtcQueryDatetime = Annotated[
    UtcQueryDatetime, BeforeValidator(datetime.fromisoformat, json_schema_input_type=str)
]


SEMVER_PATTERN = (
    r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-(?:(?:0|[1-9]\d*)|(?:\d*[A-Za-z-][0-9A-Za-z-]*))"
    r"(?:\.(?:(?:0|[1-9]\d*)|(?:\d*[A-Za-z-][0-9A-Za-z-]*)))*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


class GitAppManifestRequest(BaseModel):
    purpose: Literal["workspace", "solution"] = "workspace"
    organization_id: UUID | None = None
    owner: str = Field(min_length=1, max_length=39, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]*$")
    owner_type: Literal["organization", "user"] = "organization"
    name: str = Field(min_length=1, max_length=100)
    public: bool = False
    workflows: bool = False
    allow_workspace_write: bool = False
    connect_installations: bool = False

    @model_validator(mode="after")
    def validate_connection_intent(self) -> "GitAppManifestRequest":
        if self.connect_installations and (
            self.purpose != "solution" or "organization_id" not in self.model_fields_set
        ):
            raise ValueError(
                "Connecting installations requires a Solution target organization or explicit Global scope."
            )
        return self


class GitAppExistingRequest(BaseModel):
    purpose: Literal["workspace", "solution"] = "workspace"
    organization_id: UUID | None = None
    app_id: int = Field(gt=0)
    client_id: str = Field(min_length=1, max_length=100)
    private_key: SecretStr
    client_secret: SecretStr
    allow_workspace_write: bool = False
    connect_installations: bool = False

    @model_validator(mode="after")
    def validate_connection_intent(self) -> "GitAppExistingRequest":
        if self.connect_installations and (
            self.purpose != "solution" or "organization_id" not in self.model_fields_set
        ):
            raise ValueError(
                "Connecting installations requires a Solution target organization or explicit Global scope."
            )
        return self


class GitAppSetupRequest(BaseModel):
    setup_id: UUID


class GitAppReplacementCredentials(BaseModel):
    private_key: SecretStr = Field(min_length=1, max_length=32768)
    client_secret: SecretStr = Field(min_length=1, max_length=256)


class GitAppAuthorizeRequest(GitAppSetupRequest):
    connect_installations: bool = False
    installation_state: str | None = Field(default=None, min_length=1, max_length=4096, repr=False)
    replacement: GitAppReplacementCredentials | None = None


class GitAppCallbackRequest(BaseModel):
    code: str = Field(min_length=1, max_length=1024, repr=False)
    state: str = Field(min_length=1, max_length=4096, repr=False)


class GitAppInstallationRequest(GitAppSetupRequest):
    installation_id: int = Field(gt=0)


class GitAppConnectionRequest(GitAppInstallationRequest):
    organization_id: UUID | None
    name: str | None = Field(default=None, min_length=1, max_length=100)
    allow_workspace_write: bool = False


class GitAppRepositoryRequest(GitAppInstallationRequest):
    repository_id: int = Field(gt=0)
    name: str | None = Field(default=None, min_length=1, max_length=100)


class GitAppInstallation(BaseModel):
    id: int
    account: str


class GitAppRepository(BaseModel):
    id: int
    full_name: str
    private: bool
    default_branch: str


class GitAppSetupResponse(BaseModel):
    registration_saved: bool = False
    app_settings_url: str | None = None
    app_id: int | None = None
    recovery: Literal["reauthorize", "replace_credentials"] | None = None
    purpose: Literal["workspace", "solution"] = "workspace"
    source_organization_id: UUID | None = None
    source_id: UUID | None = None
    setup_id: UUID
    stage: Literal["registration", "registration_needs_review", "authorization", "installation", "repository", "ready", "connected"]
    expires_at: datetime
    app_name: str | None = None
    install_url: str | None = None
    allow_workspace_write: bool = False
    installations: list[GitAppInstallation]
    repositories: list[GitAppRepository]


class GitAppSetupHistory(GitAppSetupResponse):
    other_setups: list[GitAppSetupResponse] = Field(default_factory=list)


class GitAppManifestResponse(GitAppSetupResponse):
    registration_url: str
    manifest: dict[str, Any]


class GitAppAuthorizeResponse(BaseModel):
    authorization_url: str


class GitAppReuseRequest(BaseModel):
    source_id: UUID | None = None
    organization_id: UUID | None = None


class GitAppWebhookSetupRequest(BaseModel):
    source_id: UUID
    webhook_secret: SecretStr | None = Field(default=None, min_length=20, max_length=256)
    repair: bool = False
    organization_id: UUID | None = None

    @model_validator(mode="after")
    def require_one_operation(self):
        if self.repair == (self.webhook_secret is not None):
            raise ValueError("Choose webhook repair or supply the existing secret.")
        return self


class SolutionTokenRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    repository: str = Field(min_length=3, max_length=256)
    token: SecretStr = Field(min_length=1)
    organization_id: UUID | None = None


class GitHubSolutionBinding(BaseModel):
    id: UUID
    name: str
    repository: str


class SolutionGitSource(BaseModel):
    installation_slug: str | None = None
    id: UUID
    app_name: str
    app_id: int | None = None
    installation_id: int
    organization_id: UUID | None
    enabled: bool
    repositories: list[GitAppRepository]
    # Defaults make encrypted source rows created before named connections
    # readable without a data migration.
    name: str | None = None
    can_write: bool = False
    installation_account: str | None = None
    solution_bindings: list[GitHubSolutionBinding] = Field(default_factory=list)
    workspace_repository: str | None = None
    workspace_bound: bool = False
    webhook_enabled: bool = False
    auth_kind: Literal["app", "pat"] = "app"


class GitAppWebhookSetupResponse(BaseModel):
    source: SolutionGitSource
    webhook_url: str


class SolutionGitSources(BaseModel):
    sources: list[SolutionGitSource]


class GitHubConnectionAccess(BaseModel):
    """Live, non-persistent GitHub access state for a saved App connection."""

    status: Literal["verified", "unverified", "revoked"]
    account: str | None = None
    selection: Literal["all", "selected"] | None = None
    contents: Literal["read", "write"] | None = None
    settings_url: str | None = None


class GitHubConnections(BaseModel):
    # Keyed by GitHub App ID. Null means GitHub could not verify the list.
    installations: dict[str, list[GitAppInstallation] | None] = Field(default_factory=dict)
    connections: list[SolutionGitSource]
    access: dict[str, GitHubConnectionAccess] = Field(default_factory=dict)


class GitHubConnectionUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class GitHubWorkspaceConnectionRequest(BaseModel):
    repository: str = Field(min_length=1, max_length=200)


class SolutionGitReference(BaseModel):
    name: str
    value: str
    protected: bool | None = None
    tag_name: str | None = None
    prerelease: bool | None = None
    draft: bool | None = None


class SolutionGitReferences(BaseModel):
    latest_release: str | None = None
    repository: str
    branches: list[SolutionGitReference]
    tags: list[SolutionGitReference]
    releases: list[SolutionGitReference]


class AppConnectionDetails(BaseModel):
    """A user-bound preview of one external app connection."""

    client_name: str
    redirect_uri: str
    consent_token: str


class AppConnectionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved: bool
    consent_token: str = Field(min_length=64, max_length=64)


class AppConnectionResult(BaseModel):
    redirect_url: str | None = None


class MCPClientRegistration(BaseModel):
    client_name: str | None = Field(default=None, max_length=255)
    redirect_uris: list[str] = Field(min_length=1, max_length=20)


class UsageReport(BaseModel):
    """Pseudonymous aggregate activity for one completed UTC day."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    installation_id: UUID
    version: str = Field(min_length=5, max_length=128, pattern=SEMVER_PATTERN)
    period: date
    workflow_runs: int = Field(ge=0, le=1_000_000_000)
    agent_runs: int = Field(ge=0, le=1_000_000_000)
    environment: Literal["production"] = "production"

    @field_validator("installation_id")
    @classmethod
    def require_v4_installation_id(cls, value: UUID) -> UUID:
        if value.version != 4:
            raise ValueError("installation_id must be a UUIDv4")
        return value


class BrowserImpersonationTokenResponse(BaseModel):
    """A short-lived bearer credential for one browser impersonation tab."""
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: Literal[1800] = 1800


class SolutionDevContextRequest(BaseModel):
    """The selected portable app identity for a local Solution preview."""

    app_id: UUID


class SolutionDevContextResponse(BaseModel):
    """Short-lived, app-bound context accepted only as a supplemental header."""

    token: str
    expires_at: float
    solution_id: UUID
    organization_id: UUID | None
    app_id: UUID


class RuntimeLogRequest(BaseModel):
    """A line for the authenticated runtime's own log stream."""

    model_config = ConfigDict(extra="forbid")
    level: str = Field(min_length=1, max_length=32)
    message: str = Field(max_length=65536)
    metadata: dict[str, Any] | None = None
    timestamp: datetime | None = None


class RuntimeLogResponse(BaseModel):
    entry_id: str | None


class ServiceControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ready: bool = False
    token_expires_at: AwareDatetime


class ServiceControlResponse(BaseModel):
    stop_requested: bool
    access_token: str | None = None
    token_expires_at: datetime | None = None


class ProviderCacheReadRequest(BaseModel):
    """Parameters for the authenticated runtime's own data-provider cache read."""

    model_config = ConfigDict(extra="forbid")
    parameters: dict[str, Any] = Field(default_factory=dict)


class ProviderCacheReadResponse(BaseModel):
    hit: bool
    result: Any | None = None
    expires_at: datetime | None = None


class ProviderCacheWriteRequest(BaseModel):
    """Result for the authenticated runtime's own data-provider cache entry."""

    model_config = ConfigDict(extra="forbid")
    parameters: dict[str, Any] = Field(default_factory=dict)
    result: Any


class ProviderCacheWriteResponse(BaseModel):
    expires_at: datetime | None = None


class DeviceAuthorizeRequest(BaseModel):
    """The code for a CLI device login being approved or denied."""

    user_code: str


class AppFrameSigninSettings(BaseModel):
    allowed_origins: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("allowed_origins")
    @classmethod
    def validate_allowed_origins(cls, value: list[str]) -> list[str]:
        from shared.form_runtime import normalize_allowed_origins

        # Use only exact HTTPS origins and a CSP-safe host spelling.
        for origin in value:
            if not re.fullmatch(
                r"(?:https://(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])|http://(?:localhost|127\.0\.0\.1))(?::[0-9]+)?",
                origin,
            ):
                raise ValueError("Enter exact HTTPS or loopback origins, without paths or wildcards")
        return normalize_allowed_origins(value)


class AppFrameSigninCode(BaseModel):
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$", repr=False)


class AppSdkUpgradeSettings(BaseModel):
    """Platform-wide policy for automatic App SDK upgrades."""

    enabled: bool = False


class AppSdkUpgradeSettingsUpdate(BaseModel):
    """Requested platform-wide App SDK upgrade policy."""

    enabled: bool


class ApplicationSdkUpdatePayloadV1(BaseModel):
    """Legacy manual App SDK update payload retained for already queued jobs."""

    model_config = ConfigDict(extra="forbid")

    application_id: UUID
    deployment_id: UUID = Field(default_factory=uuid4)
    expected_active_deployment_id: UUID | None = None
    expected_sdk_package_version: str | None = None
    expected_sdk_fingerprint: str | None = None
    expected_sdk_contract_version: int | None = None
    expected_sdk_built_at: datetime | None = None


class HostedAppSdkDescriptor(BaseModel):
    """The current immutable browser SDK factory for one binding API major."""

    api_major: int = Field(ge=1)
    factory_version: int = Field(ge=1)
    factory_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    integrity: str = Field(pattern=r"^sha256-[A-Za-z0-9+/]{43}=$")
    asset_url: str = Field(pattern=r"^/api/app-sdk/assets/[a-f0-9]{64}\.js$")


class ApplicationSdkUpdatePayloadV2(ApplicationSdkUpdatePayloadV1):
    """Pinned-target jobs queued before hosted binding provenance existed."""

    target_sdk_fingerprint: str = Field(min_length=1)
    target_sdk_contract_version: int = Field(ge=1)
    automatic_upgrade: bool = False


class ApplicationSdkUpdatePayload(ApplicationSdkUpdatePayloadV2):
    """Version 3 fences the binding API major as well as the compiled bytes."""

    expected_sdk_binding_api_major: int | None = Field(default=None, ge=1)
    target_sdk_binding_api_major: int | None = Field(default=None, ge=1)


class VersionResponse(BaseModel):
    version: str
    min_cli_version: str
    contract_version: int
    sdk_fingerprint: str
    sdk_contract_version: int
    sdk_binding_api_major: int | None = None
    sdk_supported_binding_api_majors: list[int] = Field(default_factory=list)


class ApplicationBundleManifest(BaseModel):
    """Built App assets and the host contracts needed before entry evaluation."""

    entry: str | None
    css: str | None
    base_url: str
    mode: Literal["preview", "live"]
    dependencies: dict[str, str]
    migrated: bool = False
    organization_id: UUID | None = None
    app_model: Literal["inline_v1", "standalone_v2"] = "inline_v1"
    runtime_contract: Literal["mount-v1"] | None = None
    sdk_binding_api_major: int | None = Field(default=None, ge=1)


WorkerInstanceForm = Literal["external", "job", "static"]


class WorkerInstanceListQuery(BaseModel):
    worker_id: UUID | None = None
    form: WorkerInstanceForm | None = None
    limit: int = Field(default=25, ge=1, le=100)
    before_created_at: AwareDatetime | None = None
    before_id: UUID | None = None

    @model_validator(mode="after")
    def validate_cursor(self) -> WorkerInstanceListQuery:
        if (self.before_created_at is None) != (self.before_id is None):
            raise ValueError("A worker cursor requires both a timestamp and an ID")
        return self


class WorkerInstance(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    form: WorkerInstanceForm
    state: str
    capacity_scope: str | None
    capacity_resource_uid: str | None
    version: str | None
    created_at: AwareDatetime
    drain_acknowledged_at: AwareDatetime | None
    ended_at: AwareDatetime | None
    end_reason: str | None


class WorkerInstanceCursor(BaseModel):
    before_created_at: AwareDatetime
    before_id: UUID


class WorkerInstancePage(BaseModel):
    items: list[WorkerInstance]
    next_cursor: WorkerInstanceCursor | None


class WorkerCapacityProfile(BaseModel):
    """Capabilities of an authenticated external physical-capacity provider."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    protocol_version: Literal[1]
    scope: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:-]+$")
    worker_version: str = Field(min_length=1, max_length=100)
    memory_limit_bytes: int = Field(ge=67108864, le=137438953472, multiple_of=1048576, strict=True)
    max_workers: int = Field(ge=1, le=1000, strict=True)
    max_lifetime_seconds: int = Field(ge=60, le=604800, strict=True)


class WorkerCapacityReservation(BaseModel):
    """Immutable preparation of one canonical worker incarnation."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    worker_id: UUID
    worker_version: str = Field(min_length=1, max_length=100)
    memory_limit_bytes: int = Field(ge=67108864, le=137438953472, multiple_of=1048576, strict=True)
    max_lifetime_seconds: int = Field(ge=60, le=604800, strict=True)
    drain_grace_seconds: int = Field(ge=0, le=3600, strict=True)


class WorkerCapacityResource(BaseModel):
    """Provider state; canonical enrollment and work status remain in Postgres."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    scope: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9._:-]+$")
    worker_id: UUID
    worker_version: str = Field(min_length=1, max_length=100)
    resource_uid: str = Field(min_length=1, max_length=255, pattern=r"^[a-zA-Z0-9._:-]+$")
    state: Literal["prepared", "starting", "running", "stopped", "deleted"]
    out_of_memory: bool = Field(default=False, strict=True)


class SolutionAppBuildCandidate(BaseModel):
    """Manifest app identity and a digest computed before local compilation."""

    app_id: UUID
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class SolutionAppBuildLookup(BaseModel):
    apps: list[SolutionAppBuildCandidate]


class SolutionAppBuildMatches(BaseModel):
    matches: dict[str, UUID]


class MCPPackageBrandingUpdate(BaseModel):
    """Instance-wide identity for downloaded agent plugin packages."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)

    @field_validator("name")
    @classmethod
    def validate_package_name(cls, value: str) -> str:

        value = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]*", value):
            raise ValueError("Use letters, numbers, spaces, hyphens, or underscores; start with a letter or number")
        return value


class MCPPackageBranding(BaseModel):
    """Saved package display name, installation identifier, and optional logo."""

    name: str
    slug: str
    logo_url: str | None = None


ConversionStatus = Literal["ready", "needs_review", "blocked", "already_declared", "stale"]


class WorkflowConversionAnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # UUID-only selection remains bounded while supporting large filtered
    # workflow inventories; analysis itself still pages the durable snapshot.
    workflow_ids: list[UUID] | None = Field(default=None, max_length=10_000)
    scope: str | None = None
    platform_cutover: bool = False

    @field_validator("workflow_ids")
    @classmethod
    def _nonempty_explicit_selection(cls, value: list[UUID] | None) -> list[UUID] | None:
        if value == []:
            raise ValueError("workflow_ids must be omitted or contain at least one workflow")
        if value is not None and len(value) != len(set(value)):
            raise ValueError("workflow_ids must not contain duplicates")
        return value

    @field_validator("scope")
    @classmethod
    def _scope_shape(cls, value: str | None) -> str | None:
        if value in (None, "all", "global"):
            return value
        try:
            UUID(value)
        except ValueError as exc:
            raise ValueError("scope must be all, global, or an organization UUID") from exc
        return value

    @model_validator(mode="after")
    def _platform_cutover_uses_complete_inventory(self) -> "WorkflowConversionAnalyzeRequest":
        if self.platform_cutover and (self.workflow_ids is not None or self.scope not in (None, "all")):
            raise ValueError("platform_cutover requires the whole platform inventory")
        return self


class WorkflowConversionSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workflow_id: UUID
    source_fingerprint: str = Field(min_length=64, max_length=64)
    acknowledged_unknowns: bool = False


class WorkflowConversionApplyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    selections: list[WorkflowConversionSelection] = Field(min_length=1, max_length=10_000)
    acknowledged_solution_requests: bool = False

    @field_validator("selections")
    @classmethod
    def _unique_workflows(cls, value: list[WorkflowConversionSelection]) -> list[WorkflowConversionSelection]:
        if len({selection.workflow_id for selection in value}) != len(value):
            raise ValueError("selections must not contain duplicate workflows")
        return value


class WorkflowConversionCutoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    acknowledged_remaining_exceptions: bool = False


class WorkflowConversionEvidence(BaseModel):
    path: str
    line: int | None = None
    call: str
    via: list[str] = Field(default_factory=list)


class WorkflowConversionIdentitySummary(BaseModel):
    id: UUID | None = None
    name: str | None = None
    identity_kind: str | None = None
    organization_id: UUID | None = None
    shared: bool = False


class WorkflowConversionSolutionRequestSummary(BaseModel):
    status: str
    request_digest: str
    approved_digest: str | None = None
    requested_mode: str
    requested_permissions: list[str] = Field(default_factory=list)


class WorkflowConversionReportItem(BaseModel):
    workflow_id: UUID
    workflow_name: str
    organization_id: UUID | None = None
    solution_id: UUID | None = None
    source_fingerprint: str
    status: ConversionStatus
    current_permission_mode: Literal["full", "restricted"]
    proposed_permissions: list[str] = Field(default_factory=list)
    source_permissions: list[str] = Field(default_factory=list)
    observed_permissions: list[str] = Field(default_factory=list)
    observed_operations: list[str] = Field(default_factory=list)
    evidence: list[WorkflowConversionEvidence] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    identity: WorkflowConversionIdentitySummary | None = None
    solution_permission_request: WorkflowConversionSolutionRequestSummary | None = None
    error: str | None = None
    review: dict[str, Any] | None = None


class WorkflowConversionReportSummary(BaseModel):
    platform_cutover: bool = False
    analyzer_version: str
    total: int
    ready: int = 0
    needs_review: int = 0
    blocked: int = 0
    already_declared: int = 0
    stale: int = 0
    observation_window_days: int = 30
    default_permission_mode: Literal["full", "restricted"]
    cutover_ready: bool = False
    remaining_full: int = 0


class WorkflowConversionReport(BaseModel):
    job_id: UUID
    total: int
    offset: int
    limit: int
    items: list[WorkflowConversionReportItem]
    summary: WorkflowConversionReportSummary


class WorkflowConversionAnalyzePayload(WorkflowConversionAnalyzeRequest):
    pass


class WorkflowConversionApplyPayload(WorkflowConversionApplyRequest):
    analysis_job_id: UUID


class WorkflowConversionCutoverPayload(WorkflowConversionCutoverRequest):
    analysis_job_id: UUID


KnowledgeImageName = Annotated[
    str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,80}$")
]


class KnowledgeImageInput(BaseModel):
    """An image supplied alongside a matching Markdown attachment reference."""

    filename: str = Field(min_length=1, max_length=200)
    content_type: Literal["image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"]
    data: Base64Bytes = Field(description="Base64-encoded original image")


KnowledgeImageInputs = Annotated[dict[KnowledgeImageName, KnowledgeImageInput], Field(max_length=5)]


class KnowledgeImagePublic(BaseModel):
    """An image linked to a readable knowledge document."""

    filename: str
    description: str
    url: str


class MagicLoginSettingsUpdate(BaseModel):
    enabled: bool


class MagicLoginSettings(MagicLoginSettingsUpdate):
    unavailable_reason: str | None


class MagicLoginIssueRequest(BaseModel):
    redirect_path: str = Field(default="/", max_length=1024)
    expires_in: int | None = Field(default=None, ge=300, le=86400)
    display_name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] | None = None
    branding_app_slug: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)] | None = None

    @field_validator("display_name")
    @classmethod
    def normalize_display_name(cls, value: str | None) -> str | None:
        if value and not value.isprintable():
            raise ValueError("Display name must contain printable characters")
        return value or None


class MagicLoginIssueResponse(BaseModel):
    link_id: UUID
    url: str = Field(repr=False)
    expires_at: datetime


class MagicLoginRedeemRequest(BaseModel):
    token: SecretStr


class MagicLoginPresentation(BaseModel):
    display_name: str | None = None
    app_name: str | None = None
    app_logo_webp: str | None = None


class MagicLoginRedeemResponse(BaseModel):
    redirect_path: str


class InstanceDrainStatus(BaseModel):
    generation: UUID | None
    draining: bool
    ready_to_stop: bool
    in_flight: int
    pending_sync: int
    platform_jobs: int
    services: int
    awaiting_replicas: int
