"""
CLI contract models for Bifrost (file operations, config, oauth).
"""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from shared.connection_fields import FieldValues
from shared.models import KnowledgeImageInputs


class SDKConnectionFieldSource(BaseModel):
    """Non-sensitive provenance for an effective connection field."""

    key: str
    label: str
    managed: bool
    source: Literal["override", "mapping", "missing"]


class SDKConnectionFieldInspection(BaseModel):
    """Only non-secret overrides and provenance available to SDK callers."""

    connection_field_overrides: FieldValues = Field(default_factory=dict)
    connection_field_sources: list[SDKConnectionFieldSource] = Field(default_factory=list)


class SDKMCPConnectionFieldsRequest(BaseModel):
    """Select one MCP connection by validated UUID."""

    connection_id: UUID


class SDKMCPConnectionFieldsUpdateRequest(SDKMCPConnectionFieldsRequest):
    """Replace an MCP connection's field overrides; an empty object clears them."""

    connection_field_overrides: FieldValues


class SDKIntegrationMappingFieldsRequest(BaseModel):
    """Select one integration mapping by validated UUIDs."""

    integration_id: UUID
    mapping_id: UUID


class SDKIntegrationMappingFieldsUpdateRequest(SDKIntegrationMappingFieldsRequest):
    """Replace a mapping's field overrides; an empty object clears them."""

    connection_field_overrides: FieldValues


# ==================== CLI FILE OPERATIONS ====================


FILE_LOCATION_DESCRIPTION = (
    "Storage location. Special values: workspace (default), temp, uploads. "
    "Custom names like reports are accepted; internal prefixes _repo, _tmp, "
    "and _apps are blocked."
)


class CLIFileReadRequest(BaseModel):
    """Request to read a file via CLI."""

    path: str = Field(..., description="Relative path to file")
    location: str = Field(default="workspace", description=FILE_LOCATION_DESCRIPTION)

    model_config = ConfigDict(from_attributes=True)


class CLIFileWriteRequest(BaseModel):
    """Request to write a file via CLI."""

    path: str = Field(..., description="Relative path to file")
    content: str = Field(..., description="File content (text)")
    location: str = Field(default="workspace", description=FILE_LOCATION_DESCRIPTION)
    expected_version: str | None = Field(
        default=None,
        description="Opaque version required for a guarded write",
    )
    create_only: bool = Field(
        default=False, description="Fail if the file already exists"
    )

    model_config = ConfigDict(from_attributes=True)


class CLIFileListRequest(BaseModel):
    """Request to list files in a directory via CLI."""

    directory: str = Field(default="", description="Directory path (relative)")
    location: str = Field(default="workspace", description=FILE_LOCATION_DESCRIPTION)

    model_config = ConfigDict(from_attributes=True)


class CLIFileDeleteRequest(BaseModel):
    """Request to delete a file or directory via CLI."""

    path: str = Field(..., description="Path to file or directory")
    location: str = Field(default="workspace", description=FILE_LOCATION_DESCRIPTION)
    expected_version: str | None = Field(
        default=None,
        description="Opaque version required for a guarded delete",
    )

    model_config = ConfigDict(from_attributes=True)


class FileMoveResult(BaseModel):
    """One item's outcome in a ``files.move`` platform-job result.

    ``path`` is set only when the file landed somewhere other than
    ``destination`` (rename mode). ``error`` is ``code`` or ``code: message``
    (≤ 500 characters), and the literal ``"forbidden"`` for a policy denial.
    """

    source: str
    destination: str
    path: str | None = None
    renamed: bool = False
    adopted: bool = False
    status_code: int
    error: str | None = None


# ==================== CLI CONFIG OPERATIONS ====================


class CLIConfigGetRequest(BaseModel):
    """Request to get a config value via CLI."""

    key: str = Field(..., description="Configuration key")
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )

    model_config = ConfigDict(from_attributes=True)


class CLIConfigSetRequest(BaseModel):
    """Request to set a config value via CLI."""

    key: str = Field(..., description="Configuration key")
    value: Any = Field(..., description="Configuration value")
    is_secret: bool = Field(default=False, description="Whether to encrypt the value")
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )

    model_config = ConfigDict(from_attributes=True)


class CLIConfigListRequest(BaseModel):
    """Request to list config values via CLI."""

    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )

    model_config = ConfigDict(from_attributes=True)


class CLIConfigDeleteRequest(BaseModel):
    """Request to delete a config value via CLI."""

    key: str = Field(..., description="Configuration key")
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )

    model_config = ConfigDict(from_attributes=True)


class CLIConfigValue(BaseModel):
    """Config value response from CLI."""

    key: str = Field(..., description="Configuration key")
    value: Any = Field(..., description="Configuration value")
    config_type: str = Field(
        ..., description="Type of the config (string, int, bool, json, secret)"
    )

    model_config = ConfigDict(from_attributes=True)


# ==================== SDK INTEGRATIONS MODELS ====================


class SDKIntegrationsGetRequest(BaseModel):
    """Request to get integration configuration via SDK."""

    name: str = Field(..., description="Integration name")
    instance: str | None = Field(default=None, description="Named connection instance key")
    on_missing: Literal["fail", "default"] = Field(
        default="fail", description="How an explicit missing instance is handled"
    )
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )
    oauth_scope: str | None = Field(
        default=None,
        description="Override OAuth scope for token request (e.g., 'https://outlook.office365.com/.default'). "
        "When provided, triggers fresh token fetch for client_credentials flows.",
    )
    solution: str | None = Field(
        default=None,
        description="Solution install id (from ctx.solution_id) — when set and the "
        "named integration is missing but DECLARED by this solution, the server "
        "raises 424 instead of returning null.",
    )
    personal: bool = Field(
        default=False,
        description=(
            "Require the signed-in user's personal OAuth credential. This never "
            "falls back to an organization or service credential."
        ),
    )

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsOAuthData(BaseModel):
    """OAuth data nested in integration response."""

    connection_name: str = Field(..., description="OAuth connection/provider name")
    client_id: str = Field(..., description="OAuth client ID")
    client_secret: str | None = Field(
        None, description="OAuth client secret (decrypted)"
    )
    authorization_url: str | None = Field(None, description="OAuth authorization URL")
    token_url: str | None = Field(
        None, description="OAuth token URL (with {entity_id} resolved)"
    )
    scopes: list[str] = Field(default_factory=list, description="OAuth scopes")
    access_token: str | None = Field(
        None, description="Current access token (decrypted)"
    )
    refresh_token: str | None = Field(None, description="Refresh token (decrypted)")
    expires_at: str | None = Field(None, description="Token expiration (ISO format)")
    personal: bool = Field(
        default=False,
        description="Whether this credential is isolated to the signed-in user.",
    )

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsGetResponse(BaseModel):
    """Integration data response from SDK."""

    integration_id: str = Field(..., description="Integration UUID")
    definition_id: str = Field(..., description="Shared integration definition UUID")
    instance_key: str = Field(..., description="Resolved connection instance key")
    entity_id: str | None = Field(
        None, description="Mapped external entity ID (e.g., tenant ID)"
    )
    entity_name: str | None = Field(
        None, description="Display name for the mapped entity"
    )
    config: dict[str, Any] = Field(
        default_factory=dict,
        description="Merged configuration (schema defaults + org overrides)",
    )
    oauth: SDKIntegrationsOAuthData | None = Field(
        None, description="Full OAuth credentials and configuration"
    )
    config_secret_keys: list[str] = Field(
        default_factory=list,
        description="Config keys that contain secret values (for log masking)",
    )

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsListMappingsRequest(BaseModel):
    """Request to list integration mappings via SDK."""

    name: str = Field(..., description="Integration name")
    instance: str | None = Field(default=None, description="Named connection instance key")
    scope: str | None = Field(
        default=None,
        description=(
            "Accepted from older SDK callers and ignored: the list always "
            "returns every mapping the caller may read with Integrations Read."
        ),
    )

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsMappingItem(BaseModel):
    """Single integration mapping in list response."""

    id: str = Field(..., description="Mapping UUID")
    integration_id: str = Field(..., description="Integration UUID")
    definition_id: str = Field(..., description="Shared integration definition UUID")
    instance_key: str = Field(..., description="Connection instance key")
    organization_id: str = Field(..., description="Organization UUID")
    entity_id: str = Field(..., description="External entity ID")
    entity_name: str | None = Field(None, description="Display name")
    oauth_token_id: str | None = Field(
        None, description="Per-org OAuth token override ID"
    )
    config: dict[str, Any] | None = Field(
        None, description="Organization-specific config"
    )
    created_at: str = Field(..., description="Creation timestamp (ISO format)")
    updated_at: str = Field(..., description="Last update timestamp (ISO format)")

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsListMappingsResponse(BaseModel):
    """Response for listing integration mappings."""

    items: list[SDKIntegrationsMappingItem] = Field(..., description="List of mappings")

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsGetMappingRequest(BaseModel):
    """Request to get a specific mapping via SDK."""

    name: str = Field(..., description="Integration name")
    instance: str | None = Field(default=None, description="Named connection instance key")
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org",
    )
    entity_id: str | None = Field(default=None, description="External entity ID")

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsUpsertMappingRequest(BaseModel):
    """Request to create or update a mapping via SDK."""

    name: str = Field(..., description="Integration name")
    instance: str | None = Field(default=None, description="Named connection instance key")
    scope: str = Field(..., description="Organization ID (required for upsert)")
    entity_id: str = Field(..., description="External entity ID")
    entity_name: str | None = Field(
        default=None, description="Display name for the entity"
    )
    config: dict[str, Any] | None = Field(
        default=None, description="Org-specific configuration"
    )

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsDeleteMappingRequest(BaseModel):
    """Request to delete a mapping via SDK."""

    name: str = Field(..., description="Integration name")
    instance: str | None = Field(default=None, description="Named connection instance key")
    scope: str = Field(..., description="Organization ID (required for delete)")

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsFindMappingRequest(BaseModel):
    """Request to find one mapping by exact entity ID within authorized reach."""

    name: str = Field(..., description="Integration name")
    instance: str | None = Field(default=None, description="Named connection instance key")
    entity_id: str = Field(..., description="External entity ID (exact match)")

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsFindMappingReceipt(BaseModel):
    """Search receipt: authorized-reach scope only, never global absence."""

    operation: str = Field(..., description="Reach operation searched")
    searched: str = Field(..., description="Always 'authorized_reach'")
    candidates_considered: int = Field(..., description="Mappings in reach scanned")
    entity_id: str = Field(..., description="Entity ID searched")

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsFindMappingResponse(BaseModel):
    """Discriminated exact-lookup result within authorized reach."""

    status: Literal["unique", "ambiguous", "not_found_in_authorized_scope"] = Field(
        ..., description="Lookup outcome within authorized reach"
    )
    mapping: SDKIntegrationsMappingItem | None = Field(
        default=None, description="Matched mapping (unique only)"
    )
    receipt: SDKIntegrationsFindMappingReceipt = Field(
        ..., description="Search receipt (never claims global absence)"
    )

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsRefreshTokenRequest(BaseModel):
    """Request to refresh an OAuth token for an integration."""

    connection_name: str = Field(..., description="OAuth connection/provider name")
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )
    personal: bool = Field(
        default=False,
        description="Refresh only the signed-in user's personal OAuth credential.",
    )

    model_config = ConfigDict(from_attributes=True)


class SDKIntegrationsRefreshTokenResponse(BaseModel):
    """Response from refreshing an OAuth token."""

    access_token: str = Field(..., description="New access token (decrypted)")
    expires_at: str | None = Field(None, description="Token expiration (ISO format)")

    model_config = ConfigDict(from_attributes=True)


# ==================== SDK AI MODELS ====================


class CLIAIInputFile(BaseModel):
    """Base64 binary input for an SDK AI request."""

    filename: str
    content_type: str
    data_base64: str


class CLIAICompleteRequest(BaseModel):
    """Request for AI completion via CLI."""

    messages: list[dict[str, str]] = Field(
        ..., description="List of messages with role and content"
    )
    max_tokens: int | None = Field(default=None, description="Override max tokens")
    org_id: str | None = Field(
        default=None, description="Organization ID for knowledge search"
    )
    profile: str | None = Field(
        default=None, description="Model profile name (null = platform default profile)"
    )
    model: str | None = Field(
        default=None,
        description="Override model (e.g., 'gpt-4o', 'claude-sonnet-4-20250514')",
    )
    execution_id: str | None = Field(
        default=None, description="Execution ID for AI usage tracking"
    )
    input_files: list[CLIAIInputFile] = Field(default_factory=list, max_length=5)

    model_config = ConfigDict(from_attributes=True)


class CLIAICompleteResponse(BaseModel):
    """Response from AI completion."""

    content: str | None = Field(None, description="Generated text content")
    input_tokens: int | None = Field(None, description="Number of input tokens")
    output_tokens: int | None = Field(None, description="Number of output tokens")
    model: str | None = Field(None, description="Model identifier used")

    model_config = ConfigDict(from_attributes=True)


class CLIAIInfoResponse(BaseModel):
    """Response with AI model information."""

    provider: str = Field(..., description="LLM provider (openai, anthropic, google)")
    model: str = Field(..., description="Model identifier")

    model_config = ConfigDict(from_attributes=True)


# ==================== SDK KNOWLEDGE MODELS ====================


class CLIKnowledgeStoreRequest(BaseModel):
    """Request to store a document in knowledge store."""

    content: str = Field(..., description="Text content to store and embed")
    namespace: str = Field(default="default", description="Namespace for organization")
    key: str | None = Field(default=None, description="Optional key for upserts")
    metadata: dict[str, Any] | None = Field(
        default=None, description="Optional metadata dict"
    )
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )

    images: KnowledgeImageInputs | None = None

    model_config = ConfigDict(from_attributes=True)


class CLIKnowledgeStoreManyRequest(BaseModel):
    """Request to store multiple documents."""

    documents: list[dict[str, Any]] = Field(
        ..., description="List of document dicts with content, key, metadata"
    )
    namespace: str = Field(default="default", description="Namespace for all documents")
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )

    model_config = ConfigDict(from_attributes=True)


class CLIKnowledgeSearchRequest(BaseModel):
    """Request to search knowledge store."""

    query: str = Field(..., description="Search query (will be embedded)")
    namespace: list[str] = Field(
        default=["default"], description="Namespace(s) to search"
    )
    limit: int = Field(default=5, description="Maximum results")
    min_score: float | None = Field(
        default=None, description="Minimum similarity score (0-1)"
    )
    metadata_filter: dict[str, Any] | None = Field(
        default=None, description="Filter by metadata fields"
    )
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )
    fallback: bool = Field(
        default=True, description="If True, also search global scope"
    )

    model_config = ConfigDict(from_attributes=True)


class CLIKnowledgeDocumentResponse(BaseModel):
    """Knowledge document in response."""

    id: str = Field(..., description="Document UUID")
    namespace: str = Field(..., description="Namespace")
    content: str = Field(..., description="Text content")
    metadata: dict[str, Any] = Field(default_factory=dict, description="Metadata")
    score: float | None = Field(default=None, description="Similarity score (0-1)")
    organization_id: str | None = Field(default=None, description="Organization scope")
    key: str | None = Field(default=None, description="User-provided key")
    created_at: str | None = Field(default=None, description="Creation timestamp")

    model_config = ConfigDict(from_attributes=True)


class CLIKnowledgeDeleteRequest(BaseModel):
    """Request to delete a document by key."""

    key: str = Field(..., description="Document key")
    namespace: str = Field(default="default", description="Namespace")
    scope: str | None = Field(
        default=None,
        description="Organization scope: None=context default, UUID=specific org, 'global'=global scope",
    )

    model_config = ConfigDict(from_attributes=True)


class CLIKnowledgeNamespaceInfo(BaseModel):
    """Namespace information with document counts."""

    namespace: str = Field(..., description="Namespace name")
    scopes: dict[str, int] = Field(
        ..., description="Document counts by scope (global, org, total)"
    )

    model_config = ConfigDict(from_attributes=True)


# ==================== SDK TABLES MODELS ====================


class SDKTableCreateRequest(BaseModel):
    """SDK request for creating a table."""

    name: str = Field(
        ..., pattern=r"^[a-z][a-z0-9_]*$", description="Table name (lowercase)"
    )
    table_schema: dict[str, Any] | None = Field(
        default=None, description="Optional schema hints"
    )
    description: str | None = Field(default=None, description="Table description")
    scope: str | None = Field(
        default=None,
        description="Scope: None=context org, 'global'=global, UUID=specific org",
    )

    model_config = ConfigDict(from_attributes=True)


class SDKTableListRequest(BaseModel):
    """SDK request for listing tables."""

    scope: str | None = Field(default=None, description="Organization scope")

    model_config = ConfigDict(from_attributes=True)


class SDKTableInfo(BaseModel):
    """Table info response for SDK."""

    id: str = Field(..., description="Table UUID")
    name: str = Field(..., description="Table name")
    organization_id: str | None = Field(
        None, description="Organization UUID or null for global"
    )
    table_schema: dict[str, Any] | None = Field(None, description="Schema hints")
    description: str | None = Field(None, description="Table description")
    created_at: str = Field(..., description="Creation timestamp (ISO format)")
    updated_at: str = Field(..., description="Last update timestamp (ISO format)")

    model_config = ConfigDict(from_attributes=True)
