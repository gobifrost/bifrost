"""
Dashboard and metrics contract models for Bifrost.
"""

from datetime import datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    pass


# ==================== DASHBOARD MODELS ====================


class ExecutionStats(BaseModel):
    """Execution statistics for dashboard"""
    total_executions: int
    success_count: int
    failed_count: int
    running_count: int
    pending_count: int
    success_rate: float
    avg_duration_seconds: float


class RecentFailure(BaseModel):
    """Recent failed execution info"""
    execution_id: str
    workflow_name: str
    error_message: str | None
    started_at: str | None


class ROISnapshot(BaseModel):
    """ROI metrics snapshot."""
    total_time_saved: int = Field(description="Total time saved in minutes (24h)")
    total_value: float = Field(description="Total value generated (24h)")
    time_saved_unit: str = Field(description="Display label for time saved")
    value_unit: str = Field(description="Display label for value")


class DashboardMetricsResponse(BaseModel):
    """Dashboard metrics response"""
    workflow_count: int
    data_provider_count: int
    form_count: int
    execution_stats: ExecutionStats
    recent_failures: list[RecentFailure]
    roi_24h: ROISnapshot | None = None


class ExecutionTimeSeriesBucket(BaseModel):
    """One zero-filled execution chart bucket."""

    start: datetime
    success_count: int
    failed_count: int


class ExecutionTimeSeriesResponse(BaseModel):
    """Volume-independent execution outcomes for a dashboard chart window."""

    window: Literal["24h", "7d", "30d"]
    timezone: str
    buckets: list[ExecutionTimeSeriesBucket]
    success_count: int
    failed_count: int
    total_count: int
    success_rate: float | None


class WorkflowMetricsSummary(BaseModel):
    """Aggregated metrics for a single workflow."""
    workflow_name: str
    total_executions: int
    success_count: int
    failed_count: int
    success_rate: float
    avg_memory_bytes: int
    avg_duration_ms: int
    avg_cpu_seconds: float
    peak_memory_bytes: int
    max_duration_ms: int


class WorkflowMetricsResponse(BaseModel):
    """Response for workflow metrics aggregations."""
    workflows: list[WorkflowMetricsSummary]
    total_workflows: int
    sort_by: str
    days: int
