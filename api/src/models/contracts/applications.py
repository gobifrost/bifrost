"""
Application contract models for Bifrost App Builder.

Provides Pydantic models for API request/response handling.
Applications use code-based files (TSX/TypeScript) stored in S3 via file_index.

Type Alignment:
These models are designed to match the frontend TypeScript types exactly.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    field_serializer,
    field_validator,
    model_validator,
)
import re
from typing import Literal

EmbedHmacScheme = Literal["shopify", "halopsa"]
ApplicationSdkStatus = Literal[
    "not_applicable",
    "unknown",
    "current",
    "update_available",
    "update_required",
]
ApplicationConnectionKind = Literal["integration", "mcp_server"]


# ==================== APPLICATION MODELS ====================


class ApplicationConnectionRequirement(BaseModel):
    """An approved local Integration or MCP template an App may depend on."""

    name: str = Field(min_length=1, max_length=255)
    kind: ApplicationConnectionKind


class ApplicationBase(BaseModel):
    """Shared application fields."""

    name: str = Field(
        min_length=1,
        max_length=255,
        description="Application display name",
    )
    description: str | None = Field(default=None, description="Optional application description")
    icon: str | None = Field(
        default=None,
        max_length=50,
        description="Icon identifier (e.g., 'home', 'settings', 'chart')",
    )


class ApplicationCreate(ApplicationBase):
    """Input for creating an application."""

    slug: str = Field(
        min_length=1,
        max_length=255,
        pattern=r"^[a-z][a-z0-9-]*$",
        description="URL-friendly slug (lowercase letters, numbers, hyphens)",
    )
    access_level: str = Field(
        default="authenticated",
        description="Access level: 'authenticated' (any logged-in user) or 'role_based' (specific roles)",
    )
    app_model: str = Field(
        default="standalone_v2",
        description="Render model: 'standalone_v2' (default — own createRoot + router + real SDK) or 'inline_v1' (legacy inline render). New apps default to v2; pass inline_v1 explicitly only for the legacy model.",
    )
    role_ids: list[UUID] = Field(
        default_factory=list,
        description="Role IDs for role_based access (ignored if access_level is 'authenticated')",
    )
    organization_id: UUID | None = Field(
        default=None,
        description="Organization ID. Null for global application.",
    )
    connection_requirements: list[ApplicationConnectionRequirement] = Field(
        default_factory=list,
        description="Approved Integration or MCP Server template references used by this standalone App.",
    )

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, v: str) -> str:
        """Validate slug format."""
        if not re.match(r"^[a-z][a-z0-9-]*$", v):
            raise ValueError(
                "Slug must start with a letter and contain only lowercase letters, "
                "numbers, and hyphens"
            )
        return v

    @field_validator("access_level")
    @classmethod
    def validate_access_level(cls, v: str) -> str:
        """Validate access_level is one of the allowed values."""
        if v not in ("authenticated", "everyone", "role_based"):
            raise ValueError(
                "access_level must be 'authenticated', 'everyone', or 'role_based'"
            )
        return v


class ApplicationUpdate(BaseModel):
    """Input for updating application metadata."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    slug: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        pattern=r"^[a-z][a-z0-9-]*$",
        description="URL-friendly slug. Warning: changing this will change the app's URL.",
    )
    description: str | None = None
    icon: str | None = Field(default=None, max_length=50)
    scope: str | None = Field(
        default=None,
        description="Organization scope: 'global' for platform-wide, or org UUID string. Platform admin only.",
    )
    access_level: str | None = Field(
        default=None,
        description="Access level: 'authenticated' (any logged-in user) or 'role_based' (specific roles)",
    )
    role_ids: list[UUID] | None = Field(
        default=None,
        description="Role IDs for role_based access (replaces existing roles)",
    )
    connection_requirements: list[ApplicationConnectionRequirement] | None = Field(
        default=None,
        description="Replace approved Integration or MCP Server template references.",
    )
    @field_validator("slug")
    @classmethod
    def validate_slug(cls, v: str | None) -> str | None:
        """Validate slug format."""
        if v is not None and not re.match(r"^[a-z][a-z0-9-]*$", v):
            raise ValueError(
                "Slug must start with a letter and contain only lowercase letters, "
                "numbers, and hyphens"
            )
        return v

    @field_validator("access_level")
    @classmethod
    def validate_access_level(cls, v: str | None) -> str | None:
        """Validate access_level is one of the allowed values."""
        if v is not None and v not in ("authenticated", "everyone", "role_based"):
            raise ValueError(
                "access_level must be 'authenticated', 'everyone', or 'role_based'"
            )
        return v


class ApplicationPublic(ApplicationBase):
    """Application output for API responses.

    This is the unified model for both list/get operations AND export/import.
    """

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    slug: str
    organization_id: UUID | None
    published_at: datetime | None
    deployed_at: datetime | None = Field(
        default=None,
        description="When the currently active app artifact was deployed.",
    )
    created_at: datetime
    updated_at: datetime
    created_by: str | None
    is_published: bool
    has_unpublished_changes: bool
    access_level: str = Field(default="authenticated")
    app_model: str = Field(default="inline_v1", description="Render model: inline_v1 (legacy inline) | standalone_v2")
    is_solution_managed: bool = Field(default=False, description="True if managed by a deployed Solution (read-only on platform)")
    solution_id: UUID | None = Field(default=None, description="UUID of the owning Solution install (null if not solution-managed)")
    connection_requirements: list[ApplicationConnectionRequirement] = Field(default_factory=list)
    role_ids: list[UUID] = Field(default_factory=list)
    repo_path: str | None = Field(
        default=None,
        description="Workspace source path for legacy or Solution-owned apps. Independent apps have no server-side source path.",
    )
    logo: str | None = Field(
        default=None,
        description="Inline presentation logo as a data URL on single-application responses.",
    )
    logo_url: str | None = Field(
        default=None,
        description="Versioned presentation-logo URL, or null when no logo is set.",
    )
    logo_version: str | None = Field(default=None, description="Presentation-logo content hash.")
    sdk_package_version: str | None = Field(
        default=None,
        description="Bifrost SDK package version used for the active app build.",
    )
    sdk_fingerprint: str | None = Field(
        default=None,
        description="Content fingerprint of the Bifrost SDK used for the active app build.",
    )
    sdk_contract_version: int | None = Field(
        default=None,
        description="SDK/server contract version used for the active app build.",
    )
    sdk_binding_api_major: int | None = Field(
        default=None,
        description="Hosted SDK public API major selected by the active app binding; null for a bundled SDK.",
    )
    sdk_built_at: datetime | None = Field(
        default=None,
        description="When the active app build's SDK provenance was recorded.",
    )
    sdk_status: ApplicationSdkStatus = Field(
        default="unknown",
        description="Derived status of the active app SDK relative to this server.",
    )
    sdk_source_available: bool = Field(
        default=False,
        description="Cheap capability hint for whether source is expected to be recoverable.",
    )

    @field_serializer("created_at", "updated_at", "published_at", "sdk_built_at")
    def serialize_dt(self, dt: datetime | None) -> str | None:
        return dt.isoformat() if dt else None


class ApplicationListResponse(BaseModel):
    """Response for listing applications."""

    applications: list[ApplicationPublic]
    total: int


class ApplicationConnectionRequirementStatus(BaseModel):
    name: str
    kind: ApplicationConnectionKind
    needs_admin_setup: bool


class ApplicationConnectionRequirementsResponse(BaseModel):
    organization_id: UUID | None
    requirements: list[ApplicationConnectionRequirementStatus] = Field(default_factory=list)


class ApplicationSdkUpdateBatchRequest(BaseModel):
    """Request to enqueue SDK updates for a selected set of Apps.

    When omitted, the server evaluates every visible App in the caller's scope.
    """

    application_ids: list[UUID] | None = None


class ApplicationSdkUpdateAccepted(BaseModel):
    """One App SDK update operation accepted by the platform-job system."""

    application_id: UUID
    job_id: UUID
    status: str
    reused: bool = False
    notification_id: UUID | None = None


class ApplicationSdkUpdateSkipped(BaseModel):
    """One App skipped by a batch SDK update request."""

    application_id: UUID
    reason: str


class ApplicationSdkUpdateBatchResponse(BaseModel):
    """Batch SDK update enqueue result."""

    accepted: list[ApplicationSdkUpdateAccepted] = Field(default_factory=list)
    skipped: list[ApplicationSdkUpdateSkipped] = Field(default_factory=list)


# ==================== DEFINITION MODELS ====================


class ApplicationDefinition(BaseModel):
    """Application definition (the complete app structure)."""

    model_config = ConfigDict(from_attributes=True)

    definition: dict[str, Any] | None = Field(
        default=None,
        description="Complete application definition (pages, components, etc.)",
    )
    version: int = Field(description="Version number of this definition")
    is_live: bool = Field(description="Whether this is the live or draft version")


class ApplicationDraftSave(BaseModel):
    """Input for saving a draft definition."""

    definition: dict[str, Any] = Field(
        ...,
        description="Complete application definition to save as draft",
    )


class ApplicationPublishRequest(BaseModel):
    """Request to publish draft to live."""

    message: str | None = Field(
        default=None,
        max_length=500,
        description="Optional publish message for version history",
    )


class ApplicationRollbackRequest(BaseModel):
    """Request to rollback to a previous version."""

    version_id: UUID = Field(
        ...,
        description="UUID of the version to rollback to",
    )


# ==================== VERSION HISTORY MODELS ====================


class VersionHistoryEntry(BaseModel):
    """A single entry in the version history."""

    version: int
    definition: dict[str, Any]
    published_at: datetime
    published_by: str | None
    message: str | None

    @field_serializer("published_at")
    def serialize_dt(self, dt: datetime) -> str:
        return dt.isoformat()


class VersionHistoryResponse(BaseModel):
    """Response for version history endpoint."""

    history: list[VersionHistoryEntry]


# ==================== APP FILE MODELS ====================


class AppFileBase(BaseModel):
    """Shared code file fields."""

    path: str = Field(
        min_length=1,
        max_length=500,
        description="File path within the app (e.g., 'pages/clients/[id]', 'components/Button')",
    )


class AppFileCreate(AppFileBase):
    """Input for creating a code file."""

    source: str = Field(
        default="",
        description="Original source code",
    )


class AppFileUpdate(BaseModel):
    """Input for updating a code file."""

    source: str | None = Field(
        default=None,
        description="Updated source code",
    )
    compiled: str | None = Field(
        default=None,
        description="Compiled output",
    )
    create_only: bool = Field(
        default=False,
        description="Create the file only when its path does not already exist",
    )


class AppFileMoveRequest(BaseModel):
    """Move one app source file without replacing its destination."""

    source_path: str = Field(min_length=1, max_length=500)
    destination_path: str = Field(min_length=1, max_length=500)


class AppFileResponse(AppFileBase):
    """Full code file response."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    app_version_id: UUID = Field(description="ID of the version this file belongs to")
    source: str = Field(description="Original source code")
    compiled: str | None = Field(default=None, description="Compiled output")
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_dt(self, dt: datetime) -> str:
        return dt.isoformat()


class AppFileListResponse(BaseModel):
    """Response for listing code files."""

    files: list[AppFileResponse]
    total: int


# ==================== SIMPLE FILE MODELS (S3-backed) ====================


class SimpleFileResponse(BaseModel):
    """Single file response for S3-backed app files."""

    path: str = Field(description="Relative file path within the app (e.g., 'pages/index.tsx')")
    source: str = Field(description="File source content")
    compiled: str | None = Field(default=None, description="Pre-compiled JavaScript output")


class SimpleFileListResponse(BaseModel):
    """Response for listing S3-backed app files."""

    files: list[SimpleFileResponse]
    total: int


class RenderFileResponse(BaseModel):
    """Single compiled file for rendering (no source)."""

    path: str = Field(description="Relative file path within the app")
    code: str = Field(description="Compiled JavaScript ready for execution")


class AppRenderResponse(BaseModel):
    """All compiled files needed to render an application."""

    files: list[RenderFileResponse]
    total: int
    dependencies: dict[str, str] = Field(
        default_factory=dict,
        description="npm dependencies {name: version} for esm.sh loading",
    )
    styles: dict[str, str] = Field(
        default_factory=dict,
        description="CSS files {path: content} for style injection",
    )


# ==================== EMBED SECRET MODELS ====================


_SIGNED_FIELD_BY_LEGACY_SCHEME: dict[str, str | None] = {
    "shopify": None,
    "halopsa": "agent_id",
}

_SIGNED_FIELD_DESCRIPTION = (
    "Query field the signature covers. Null signs all fields: hex HMAC-SHA256 "
    "over every query parameter except 'hmac'. A field name signs only that "
    "field's raw value with base64 HMAC-SHA256; other query values are untrusted."
)
_LEGACY_SCHEME_DESCRIPTION = (
    "Deprecated: use signed_field. 'shopify' signs all fields; 'halopsa' signs "
    "only agent_id."
)


def _validate_signed_field(value: str | None) -> str | None:
    if value is None:
        return None
    if value != value.strip():
        raise ValueError("signed_field must not have leading or trailing whitespace")
    if value == "hmac":
        raise ValueError("signed_field cannot be 'hmac'")
    return value


class _EmbedSigningInput(BaseModel):
    """Signed-field input shared by create and update, with legacy scheme mapping."""

    signed_field: str | None = Field(
        default=None, min_length=1, max_length=255, description=_SIGNED_FIELD_DESCRIPTION
    )
    hmac_scheme: EmbedHmacScheme | None = Field(
        default=None,
        description=_LEGACY_SCHEME_DESCRIPTION,
        json_schema_extra={"deprecated": True},
    )

    _check_signed_field = field_validator("signed_field")(_validate_signed_field)

    @model_validator(mode="after")
    def _apply_legacy_scheme(self):
        if self.hmac_scheme is None:
            return self
        legacy_field = _SIGNED_FIELD_BY_LEGACY_SCHEME[self.hmac_scheme]
        if "signed_field" in self.model_fields_set and self.signed_field != legacy_field:
            raise ValueError("hmac_scheme conflicts with signed_field; send only signed_field")
        self.signed_field = legacy_field
        return self


class EmbedSecretCreate(_EmbedSigningInput):
    """Request to create an embed secret for an app or form."""

    name: str = Field(..., max_length=255, description="Label for this secret (e.g., 'Halo Production')")
    secret: str | None = Field(default=None, description="Shared secret. If omitted, one is auto-generated.")


class EmbedSecretResponse(BaseModel):
    """Embed secret metadata (never includes the raw secret after creation)."""

    id: str
    name: str
    is_active: bool
    signed_field: str | None = Field(description=_SIGNED_FIELD_DESCRIPTION)
    created_at: datetime

    @computed_field(
        description=_LEGACY_SCHEME_DESCRIPTION, json_schema_extra={"deprecated": True}
    )
    @property
    def hmac_scheme(self) -> EmbedHmacScheme:
        return "shopify" if self.signed_field is None else "halopsa"

    @field_serializer("created_at")
    def serialize_dt(self, dt: datetime) -> str:
        return dt.isoformat()


class EmbedSecretCreatedResponse(EmbedSecretResponse):
    """Response when creating an embed secret — includes raw secret shown once."""

    raw_secret: str


class EmbedSecretUpdate(_EmbedSigningInput):
    """Request to update an embed secret.

    ``signed_field`` changes the signing only when present; an explicit null
    switches the secret to All Fields.
    """

    is_active: bool | None = None
    name: str | None = Field(default=None, max_length=255)


# ==================== IMPORT MODELS ====================
# Applications use file sync (like forms/agents), not a dedicated import endpoint


class ApplicationReplaceRequest(BaseModel):
    """Input for repointing an application's source directory.

    Mutation-only surface. See ``POST /api/applications/{id}/replace``.
    """

    repo_path: str = Field(
        min_length=1,
        max_length=500,
        description="Workspace-relative path to the new source directory (e.g. apps/my-app-v2).",
    )
    force: bool = Field(
        default=False,
        description=(
            "Bypass the uniqueness, nesting, and source-exists checks. "
            "Use when repointing before files are pushed."
        ),
    )


class ApplicationSwapSlugsRequest(BaseModel):
    """Atomically exchange two applications' slugs (v1→v2 migration cutover).

    The slug is the public URL handle (``/apps/{slug}``). A migration scaffolds
    the v2 app under a temporary slug, then this swap gives it the v1 app's slug
    (so bookmarks/links survive) and parks the v1 app under the temp slug — both
    in ONE transaction holding the slug advisory lock, so there is no observable
    window where the live slug is unowned and no race with a same-slug deploy.
    See ``POST /api/applications/swap-slugs``.
    """

    app_a: UUID = Field(description="First application id.")
    app_b: UUID = Field(description="Second application id; its slug is exchanged with app_a's.")
