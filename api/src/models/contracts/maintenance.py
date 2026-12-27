"""
Maintenance Models

Pydantic models for workspace maintenance operations.
"""

from pydantic import BaseModel, Field


class ReimportJobResponse(BaseModel):
    """Response from a reimport request."""

    status: str = Field(description="Job status: queued")
    job_id: str = Field(description="Job ID for polling via GET /api/jobs/{job_id}")


class DocsIndexResponse(BaseModel):
    """Response from documentation indexing operation."""

    status: str = Field(
        description="Operation status: complete, skipped, failed"
    )
    files_indexed: int = Field(
        default=0,
        description="Number of documentation files that were indexed (new or changed)",
    )
    files_unchanged: int = Field(
        default=0,
        description="Number of files skipped because content was unchanged",
    )
    files_deleted: int = Field(
        default=0,
        description="Number of orphaned documents removed",
    )
    duration_ms: int = Field(
        default=0,
        description="Time taken to complete indexing in milliseconds",
    )
    message: str | None = Field(
        default=None,
        description="Human-readable status message or error description",
    )


class OrphanedEntity(BaseModel):
    """An entity that references a file no longer in the workspace."""

    entity_type: str = Field(description="Entity type: 'workflow', 'form', or 'agent'")
    entity_id: str = Field(description="Entity UUID")
    entity_name: str = Field(description="Entity display name")
    path: str = Field(description="File path that no longer exists")


class CleanupOrphanedResponse(BaseModel):
    """Response from orphaned entity cleanup."""

    success: bool = Field(description="Whether cleanup completed successfully")
    cleaned: list[OrphanedEntity] = Field(default_factory=list, description="Entities that were deactivated")
    count: int = Field(default=0, description="Total number of entities cleaned up")


class PreflightIssueResponse(BaseModel):
    """A single preflight validation issue."""

    level: str = Field(description="Issue level: 'error' or 'warning'")
    category: str = Field(description="Issue category")
    detail: str = Field(description="Human-readable description")
    path: str | None = Field(default=None, description="File path if applicable")


class PreflightResponse(BaseModel):
    """Response from on-demand preflight validation."""

    valid: bool = Field(description="True if no errors found")
    issues: list[PreflightIssueResponse] = Field(
        default_factory=list, description="Blocking issues"
    )
    warnings: list[PreflightIssueResponse] = Field(
        default_factory=list, description="Non-blocking warnings"
    )
