"""
Scheduling contract models for Bifrost.
"""

from pydantic import BaseModel, Field


# ==================== CRON VALIDATION ====================


class CronValidationRequest(BaseModel):
    """Request model for CRON validation"""
    expression: str = Field(..., description="CRON expression to validate")
    timezone: str = Field(
        default="UTC",
        description="Timezone used to evaluate the CRON expression",
    )


class CronValidationResponse(BaseModel):
    """Response model for CRON validation"""
    valid: bool = Field(..., description="Whether the CRON expression is valid")
    human_readable: str = Field(..., description="Human-readable description")
    next_runs: list[str] | None = Field(default=None, description="Next 5 execution times (ISO format)")
    interval_seconds: int | None = Field(default=None, description="Seconds between executions")
    warning: str | None = Field(default=None, description="Warning message for too-frequent schedules")
    error: str | None = Field(default=None, description="Error message for invalid expressions")
