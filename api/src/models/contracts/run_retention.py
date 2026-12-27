"""Contracts for run and event retention settings."""

from datetime import date, datetime
from typing import Self

from pydantic import BaseModel, Field, model_validator

from src.models.contracts.platform_jobs import PlatformJobPublic

_DAYS_DESCRIPTION = "Days a finished run or event is kept; null keeps them forever."


class RunRetentionSettingsUpdate(BaseModel):
    days: int | None = Field(..., ge=30, le=3650, description=_DAYS_DESCRIPTION)
    payload_days: int | None = Field(default=None, ge=1, le=3650)
    archive_follow_retention: bool = True
    archive_days: int | None = Field(default=None, ge=30, le=3650)

    @model_validator(mode="after")
    def check_windows(self) -> Self:
        if self.days is not None and self.payload_days is not None and self.payload_days >= self.days:
            raise ValueError("Archive payloads before the run expires.")
        if self.archive_follow_retention and self.archive_days is not None:
            raise ValueError("Choose either run expiry or a separate archive duration.")
        if self.archive_days is not None and (self.days is None or self.archive_days < self.days):
            raise ValueError("Archived payloads must remain available for the life of the run.")
        return self


class RunPayloadExportRequest(BaseModel):
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def check_dates(self) -> Self:
        if not 0 <= (self.end_date - self.start_date).days < 366:
            raise ValueError("Choose an ordered date range of up to 366 days.")
        return self


class RunRetentionSettings(RunRetentionSettingsUpdate):
    days: int | None = Field(default=30, ge=30, le=3650, description=_DAYS_DESCRIPTION)


class RunRetentionInfo(BaseModel):
    days: int | None
    oldest_finished_run: datetime | None
    rolled_up_runs: int
    rolled_up_through: date | None


class RunRetentionStatus(BaseModel):
    settings: RunRetentionSettings
    info: RunRetentionInfo
    last_run: PlatformJobPublic | None


class RunRetentionRunRequest(BaseModel):
    dry_run: bool = False


class RunRetentionPreview(BaseModel):
    days: int | None
    cutoff: datetime | None
    workflow_runs: int
    agent_runs: int
    events: int
    payloads_to_archive: int = 0
    payload_bytes: int = 0
    archived_payloads_to_expire: int = 0


class RunRetentionPublic(BaseModel):
    days: int | None
