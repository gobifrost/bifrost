"""
External MCP client contract models.

Pydantic Create / Update / Public models for the four external-MCP ORM
entities: ``MCPServer`` (template, no secrets), ``MCPConnection`` (template or
organization client), ``MCPConnectionTool`` (per-connection catalog
populated from vendor's tools/list), ``UserMCPCredential`` (per-user delegated
tokens with consent metadata).

``*Public`` models intentionally omit ``encrypted_client_secret`` so they can
be returned by the API without leaking secrets.
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from shared.connection_fields import ConnectionFieldSource, ConnectionFields, FieldValues


# ==================== MCP SERVER ====================


class MCPDiscoveredAuthorizationServerMetadata(BaseModel):
    """Safe subset of an advertised OAuth/OIDC authorization server document."""

    model_config = ConfigDict(extra="allow")

    issuer: str | None = None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    scopes_supported: list[str] | None = None
    grant_types_supported: list[str] | None = None
    client_id_metadata_document_supported: bool | None = None


class MCPDiscoveredProtectedResourceMetadata(BaseModel):
    """RFC 9728 metadata retained from an MCP resource discovery response."""

    model_config = ConfigDict(extra="allow")

    resource: str | None = None
    authorization_servers: list[str] | None = None
    scopes_supported: list[str] | None = None


class MCPServerDiscoveredMetadata(BaseModel):
    """Discovery snapshot used by the MCP admin editor; it contains no secrets."""

    model_config = ConfigDict(extra="allow")

    authorization_server_metadata: MCPDiscoveredAuthorizationServerMetadata | None = None
    protected_resource_metadata: MCPDiscoveredProtectedResourceMetadata | None = None
    issuer: str | None = None
    authorization_endpoint: str | None = None
    token_endpoint: str | None = None
    client_id_metadata_document_supported: bool | None = None


class MCPServerOAuthProviderCreate(BaseModel):
    """Inline OAuth provider creation block carried on ``MCPServerCreate``.

    When present, ``POST /api/mcp-servers`` creates an ``OAuthProvider`` row
    and links it via ``mcp_servers.oauth_provider_id``. A placeholder
    ``encrypted_client_secret`` is stored on the provider. The template’s
    personal client and any organization clients store their OAuth settings
    on separate ``mcp_connections`` rows.
    """

    oauth_flow_type: Literal["authorization_code", "client_credentials"] = Field(
        default="authorization_code",
        description=(
            "OAuth grant type. Detect from discovery's ``grant_types_supported``: "
            "if ``client_credentials`` is supported, default to that; else "
            "``authorization_code``. Admin can override."
        ),
    )
    token_url: str = Field(..., min_length=1, max_length=500)
    authorization_url: str | None = Field(
        default=None,
        max_length=500,
        description=(
            "Required for ``authorization_code`` flow; ignored for "
            "``client_credentials``."
        ),
    )
    scopes: list[str] = Field(default_factory=list)
    audience: str | None = Field(default=None, max_length=500)


class MCPServerCreate(BaseModel):
    """Request model for creating an MCP server template."""

    model_config = ConfigDict(extra="forbid")

    connection_fields: ConnectionFields = Field(default_factory=list)
    allow_personal_connections: bool = Field(default_factory=bool)
    name: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Unique server name (e.g. 'Microsoft 365 Copilot', 'halopsa-mcp')",
    )
    server_url: str = Field(
        ...,
        min_length=1,
        max_length=2048,
        description="MCP server URL (Streamable HTTP endpoint)",
    )
    oauth_provider: MCPServerOAuthProviderCreate | None = Field(
        default=None,
        description=(
            "Inline OAuth provider creation. When set, the router creates an "
            "OAuthProvider row and links it via ``oauth_provider_id``."
        ),
    )
    redirect_url: str | None = Field(
        default=None,
        max_length=2048,
        description="Deterministic redirect URL for the OAuth callback",
    )
    discovery_metadata: dict[str, Any] | None = Field(
        default=None,
        description="Snapshot of /.well-known/oauth-authorization-server at create time",
    )
    organization_id: UUID | None = Field(
        default=None,
        description="Org UUID (NULL = platform-level template visible to all orgs)",
    )
    is_active: bool = Field(default=True, description="Active flag")


class MCPServerUpdate(BaseModel):
    """Request model for updating an MCP server template."""

    model_config = ConfigDict(extra="forbid")

    connection_fields: ConnectionFields = Field(default_factory=list)
    allow_personal_connections: bool = Field(default_factory=bool)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    server_url: str | None = Field(default=None, min_length=1, max_length=2048)
    redirect_url: str | None = Field(default=None, max_length=2048)
    discovery_metadata: dict[str, Any] | None = Field(default=None)
    organization_id: UUID | None = Field(default=None)
    is_active: bool | None = Field(default=None)


class MCPServerSummary(BaseModel):
    """Lightweight server summary used in list responses."""

    model_config = ConfigDict(from_attributes=True)

    connection_fields: ConnectionFields = Field(default_factory=list)
    allow_personal_connections: bool = Field(default_factory=bool)
    logo_url: str | None = None
    id: UUID
    name: str
    server_url: str
    organization_id: UUID | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class MCPServerPublic(BaseModel):
    """Detailed server response including personal and organization clients."""

    model_config = ConfigDict(from_attributes=True)

    connection_fields: ConnectionFields = Field(default_factory=list)
    allow_personal_connections: bool = Field(default_factory=bool)
    logo_url: str | None = None
    id: UUID
    name: str
    server_url: str
    oauth_provider_id: UUID | None
    oauth_flow_type: str | None = Field(
        default=None,
        description=(
            "OAuth flow type of the linked provider, if any. One of "
            "``authorization_code`` | ``client_credentials``. The frontend "
            "branches on this when rendering the connect button (popup vs "
            "synchronous activate)."
        ),
    )
    workload_identity_incompatibility: str | None = None
    workload_identity_token_endpoint: str | None = None
    workload_identity_scope: str | None = None
    redirect_url: str | None
    discovery_metadata: dict[str, Any] | None
    public_client_id: str | None = None
    organization_id: UUID | None
    is_active: bool
    created_at: datetime
    updated_at: datetime
    connections: list["MCPConnectionPublic"] = Field(default_factory=list)


# ==================== MCP CONNECTION ====================


class MCPConnectionSummary(BaseModel):
    """Lightweight connection summary; omits encrypted secret."""

    model_config = ConfigDict(from_attributes=True)

    connection_field_overrides: FieldValues = Field(default_factory=dict)
    id: UUID
    server_id: UUID
    organization_id: UUID | None
    client_id: str
    server_url_override: str | None
    available_in_chat: bool
    available_to_autonomous: bool
    service_oauth_token_id: UUID | None
    created_at: datetime
    updated_at: datetime


class MCPConnectionPublic(BaseModel):
    """Detailed connection response; omits encrypted_client_secret."""

    model_config = ConfigDict(from_attributes=True)

    connection_field_overrides: FieldValues = Field(default_factory=dict)
    connection_field_sources: list[ConnectionFieldSource] = Field(default_factory=list)
    id: UUID
    server_id: UUID
    organization_id: UUID | None
    client_id: str
    assertion_source_id: str | None = None
    server_url_override: str | None
    available_in_chat: bool
    available_to_autonomous: bool
    service_oauth_token_id: UUID | None
    use_personal_connections: bool
    token_endpoint_auth_method: Literal["none", "client_secret_basic", "client_secret_post"] = Field(default_factory=lambda: "client_secret_post")
    credentials_configured: bool | None = None
    service_oauth_status: str | None = None
    service_oauth_refresh_error: str | None = None
    service_oauth_last_refresh_attempt: datetime | None = None
    created_at: datetime
    updated_at: datetime
    tools: list["MCPConnectionToolPublic"] = Field(default_factory=list)


# ==================== MCP CONNECTION TOOL ====================


class MCPConnectionToolPublic(BaseModel):
    """Tool catalog response."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    connection_id: UUID
    tool_name: str
    tool_schema: dict[str, Any]
    enabled: bool
    disabled_reason: str | None
    last_seen_at: datetime
    created_at: datetime
    updated_at: datetime


# ==================== USER MCP CREDENTIAL ====================


class UserMCPCredentialPublic(BaseModel):
    """Per-user credential response. Does not embed the OAuth tokens."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: UUID
    connection_id: UUID
    oauth_token_id: UUID
    consent_granted_at: datetime
    consent_expires_at: datetime | None
    granted_scopes: list[str]
    created_at: datetime
    updated_at: datetime


# ==================== Forward-reference resolution ====================

MCPServerPublic.model_rebuild()
MCPConnectionPublic.model_rebuild()
