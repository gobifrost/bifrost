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


class WorkloadIdentityPublic(WorkloadIdentityCreate):
    id: str


class MountedWorkloadIdentity(BaseModel):
    file: str
    issuer: str | None
    subject: str | None
    client_id_hint: str | None
    token_endpoint_hint: str | None
