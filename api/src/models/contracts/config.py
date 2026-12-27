"""
Configuration contract models for Bifrost.
"""

from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from src.models.enums import ConfigType

if TYPE_CHECKING:
    pass


# ==================== CONFIG MODELS ====================


class ConfigResponse(BaseModel):
    """Configuration entity response (global or org-specific)"""
    id: UUID | None = Field(default=None, description="Config UUID")
    key: str
    value: Any = Field(..., description="Config value. For SECRET type, this will be '[SECRET]' in list responses.")
    type: ConfigType = ConfigType.STRING
    scope: Literal["GLOBAL", "org"] = Field(
        default="org", description="GLOBAL for MSP-wide or 'org' for org-specific")
    org_id: str | None = Field(
        default=None, description="Organization ID (only for org-specific config)")
    integration_id: str | None = Field(
        default=None, description="Integration ID (if config is managed by an integration)")
    integration_name: str | None = Field(
        default=None, description="Integration name (if config is managed by an integration)")
    description: str | None = None
    required: bool = False
    position: int = 0
    updated_at: datetime | None = None
    updated_by: str | None = None


class SetConfigRequest(BaseModel):
    """Request model for setting config"""
    key: str = Field(..., pattern=r"^[a-zA-Z0-9_]+$")
    value: str = Field(..., description="Config value. For SECRET type, this will be encrypted before storage.")
    type: ConfigType
    description: str | None = Field(default=None, description="Optional description of this config entry")
    organization_id: UUID | None = Field(default=None, description="Organization ID. Null for global config.")


class UpdateConfigRequest(BaseModel):
    """Request model for updating an existing config by ID.

    All fields are optional. For SECRET type configs, omitting value (or sending
    empty string) preserves the existing encrypted value.
    """
    key: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_]+$")
    value: str | None = Field(default=None, description="Config value. For SECRET type, leave empty to keep existing value.")
    type: ConfigType | None = Field(default=None)
    description: str | None = Field(default=None, description="Optional description of this config entry")
    organization_id: UUID | None = Field(default=None, description="Organization ID. Null for global config.")


# CRUD Pattern Models for Config
class ConfigBase(BaseModel):
    """Shared config fields."""
    key: str = Field(max_length=255)
    value: dict
    config_type: ConfigType = Field(default=ConfigType.STRING)
    description: str | None = Field(default=None)


class ConfigCreate(ConfigBase):
    """Input for creating a config."""
    organization_id: UUID | None = None


class ConfigUpdate(BaseModel):
    """Input for updating a config."""
    value: dict | None = None
    config_type: ConfigType | None = None
    description: str | None = None
