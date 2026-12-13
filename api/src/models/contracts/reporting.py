"""On-demand, organization-scoped reporting queries and measured observations."""
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, model_validator

ReportName = Literal["overview", "ai", "workflows", "storage", "activity", "reconciliation"]


class ReportQuery(BaseModel):
    start_date: date | None = None
    end_date: date | None = None
    org_id: str | None = None
    source: Literal["all", "executions", "chat", "agents"] = "all"
    group_by: str = "resource,model"
    resource_id: str | None = None
    resource_type: Literal["app", "table", "knowledge_namespace", "file", "agent", "form", "workflow"] | None = None
    kind: Literal["tables", "knowledge", "files", "archives", "database"] | None = None
    coverage: Literal["observed", "unknown"] | None = None
    solution_id: UUID | None = None
    model: str | None = None
    provider: str | None = None
    agent_id: UUID | None = None
    workflow_id: UUID | None = None
    workflow: str | None = None
    initiator_id: str | None = None
    status: str | None = None
    sort: str | None = None
    inactive_days: int | None = Field(None, ge=1, le=366)
    include_unknown: bool = False
    page: int = Field(1, ge=1)
    page_size: int = Field(50, ge=1, le=100)

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if (self.start_date is None) != (self.end_date is None):
            raise ValueError("Provide both dates or neither.")
        if self.start_date and self.end_date:
            if self.inactive_days or not 0 <= (self.end_date - self.start_date).days < 366:
                raise ValueError("Choose up to 366 ordered days or a separate inactivity period.")
        return self


class ReportRow(BaseModel):
    organization_id: UUID | None = None
    organization: str = "Global"
    resource_type: str
    resource_id: str | None = None
    name: str
    solution_id: UUID | None = None
    model: str | None = None
    provider: str | None = None
    initiator: str | None = None
    initiator_id: str | None = None
    execution_identity: str | None = None
    ai_cost: Decimal | None = None
    provider_cost: Decimal | None = None
    calculated_cost: Decimal | None = None
    unpriced_calls: int = 0
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    messages: int = 0
    uses: int | None = None
    users: int | None = None
    failures: int | None = None
    cpu_seconds: float | None = None
    min_cpu_seconds: float | None = None
    max_cpu_seconds: float | None = None
    min_duration_ms: int | None = None
    max_duration_ms: int | None = None
    min_peak_memory_bytes: int | None = None
    max_peak_memory_bytes: int | None = None
    max_peak_cpu_cores: float | None = None
    max_peak_process_rss_bytes: int | None = None
    measured_cpu: int | None = None
    measured_memory: int | None = None
    measured_duration: int | None = None
    size_bytes: int | None = None
    average_bytes: float | None = None
    growth_bytes: int | None = None
    observed_days: int | None = None
    items: int | None = None
    documents: int | None = None
    index_bytes: int | None = None
    as_of: date | None = None
    reads: int | None = None
    writes: int | None = None
    searches: int | None = None
    matched: int | None = None
    last_read: datetime | None = None
    last_write: datetime | None = None
    last_used: datetime | None = None
    finding: str | None = None


class ReportPoint(BaseModel):
    day: date
    value: float


class UsageBreakdown(BaseModel):
    report: ReportName
    start_date: date
    end_date: date
    as_of: datetime
    rows: list[ReportRow]
    total_rows: int
    page: int
    page_size: int
    trends: list[ReportPoint] = Field(default_factory=list)
    ai_cost: Decimal | None = None
    cpu_seconds: float | None = None
    size_bytes: int | None = None
    sessions: int | None = None
    coverage: list[str] = Field(default_factory=list)
