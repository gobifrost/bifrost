"""
Platform admin contracts for worker management API.

Provides Pydantic models for:
- Worker/pool registration and heartbeat data
- Process recycle requests
- Queue status tracking
- Stuck execution history
"""

from datetime import datetime

from pydantic import BaseModel, Field


# =============================================================================
# Worker/Pool Models
# =============================================================================


class PoolSummary(BaseModel):
    """Summary of a process pool for list endpoint."""

    worker_id: str = Field(..., description="Pool identifier (container hostname)")
    hostname: str | None = None
    status: str | None = Field(
        default=None,
        description="Pool status: online or offline"
    )
    started_at: str | None = None
    pool_size: int = Field(default=0, description="Total number of processes in pool")
    idle_count: int = Field(default=0, description="Number of idle processes")
    busy_count: int = Field(default=0, description="Number of busy processes")
    last_heartbeat: str | None = None
    requirements_installed: int | None = Field(
        default=None,
        description="Number of required packages (from requirements.txt) installed on this worker"
    )
    requirements_total: int | None = Field(
        default=None,
        description="Total number of required packages from requirements.txt"
    )
    memory_current_bytes: int | None = Field(
        default=None,
        description="Working-set memory of the worker container in bytes "
        "(cgroup memory.current - inactive_file, matches kubelet/kubectl top)"
    )
    memory_max_bytes: int | None = Field(
        default=None,
        description="Memory limit of the worker container in bytes (from cgroup, -1 if unlimited)"
    )


class PoolsListResponse(BaseModel):
    """Response for list pools endpoint."""

    pools: list[PoolSummary]
    total: int


class RecycleAllRequest(BaseModel):
    """Request to recycle all processes in a pool."""

    reason: str | None = Field(
        default=None,
        description="Reason for the recycle request (for audit logging)"
    )


class RecycleAllResponse(BaseModel):
    """Response from recycle-all request."""

    success: bool
    message: str
    worker_id: str
    processes_affected: int


# =============================================================================
# Queue Models
# =============================================================================


class QueueItem(BaseModel):
    """An item in the execution queue."""

    execution_id: str
    position: int
    queued_at: str | None = None


class QueueStatusResponse(BaseModel):
    """Response for queue status endpoint."""

    total: int
    items: list[QueueItem]


# =============================================================================
# Worker Metrics Models (Time-Series for Diagnostics Chart)
# =============================================================================


class WorkerMetricPoint(BaseModel):
    """A single time-series data point for the memory chart."""

    group: str = Field(..., description="Formatted time bucket label")
    bucket_start: datetime | None = Field(default=None, description="Exact UTC bucket start")
    worker_id: str = Field(..., description="Container/pool identifier")
    memory_current: int = Field(
        ...,
        description="Working-set memory in bytes (cgroup memory.current - inactive_file)",
    )
    memory_max: int = Field(..., description="cgroup memory.max in bytes")
    fork_count: int = Field(default=0)
    busy_count: int = Field(default=0)
    idle_count: int = Field(default=0)


class WorkerMetricsResponse(BaseModel):
    """Response for worker metrics time-series endpoint."""

    range: str = Field(..., description="Requested time range: 1h, 6h, 24h, 7d")
    points: list[WorkerMetricPoint] = Field(default_factory=list)

