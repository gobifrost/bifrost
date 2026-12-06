"""Workload identity settings. Token contents are never part of these contracts."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class WorkloadIdentityTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: UUID | Literal["GLOBAL"]
    kind: Literal["integration", "mcp"]


class WorkloadIdentityCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=128)
    file: str = Field(min_length=1, max_length=512)
    client_id: str = Field(min_length=1, max_length=255)
    token_endpoint: str = Field(min_length=1, max_length=500)
    scope: str = Field(default="", max_length=1024)
    resource_url: str | None = Field(default=None, max_length=2048)
    allowed_targets: list[WorkloadIdentityTarget] = Field(min_length=1, max_length=128)


class WorkloadIdentityUpdate(BaseModel):
    """Mutable workload identity fields.

    A bound identity may only change its display name; lifecycle enforcement
    belongs at the persistence boundary where current bindings are known.
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=128)
    file: str | None = Field(default=None, min_length=1, max_length=512)
    client_id: str | None = Field(default=None, min_length=1, max_length=255)
    token_endpoint: str | None = Field(default=None, min_length=1, max_length=500)
    scope: str | None = Field(default=None, max_length=1024)
    resource_url: str | None = Field(default=None, max_length=2048)
    allowed_targets: list[WorkloadIdentityTarget] | None = Field(
        default=None, min_length=1, max_length=128,
    )


class WorkloadIdentityDependency(BaseModel):
    """A bound connection the current caller is also allowed to inspect."""

    kind: Literal["integration", "mcp"]
    id: UUID
    name: str
    href: str


class WorkloadIdentityDependencies(BaseModel):
    """Safe binding counts plus links filtered by the caller's read reach."""

    integration_connections: int = Field(ge=0)
    mcp_connections: int = Field(ge=0)
    links: list[WorkloadIdentityDependency] = Field(default_factory=list)


class WorkloadIdentityPublic(WorkloadIdentityCreate):
    id: str
    dependencies: WorkloadIdentityDependencies = Field(
        default_factory=lambda: WorkloadIdentityDependencies(
            integration_connections=0, mcp_connections=0,
        )
    )


class MountedWorkloadIdentity(BaseModel):
    file: str
    issuer: str | None
    subject: str | None
    client_id_hint: str | None
    token_endpoint_hint: str | None
    audience: str | list[str] | None = None
