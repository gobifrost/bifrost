"""Private Chat schedules. Ownership and delivery are server-controlled."""

from datetime import date, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.services.cron_parser import get_schedule_zone


class RoutineRequest(BaseModel):
    """The model supplies timing and instructions. Chat supplies identity and time zone."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100)
    instructions: str = Field(min_length=1, max_length=4000)
    run_date: date | None = None
    cadence: Literal[
        "once",
        "hourly",
        "daily",
        "weekdays",
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    ]
    local_time: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")

    @model_validator(mode="after")
    def check_schedule(self) -> Self:
        if (self.cadence == "once") != (self.run_date is not None):
            raise ValueError("Specify a date only for a one-time routine.")
        if self.cadence == "hourly" and not self.local_time.startswith("00:"):
            raise ValueError("Specify the minute of each hour as 00:mm.")
        return self


class RoutineDefinition(RoutineRequest):
    agent_id: UUID | None = None
    timezone: str = Field(min_length=1, max_length=100)

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value: str) -> str:
        get_schedule_zone(value)
        return value


class RoutinePublic(RoutineDefinition):
    id: UUID
    conversation_id: UUID
    next_run_at: datetime | None
    last_run_id: UUID | None
    ended_at: datetime | None
    last_run_status: str | None = None


class RoutineList(BaseModel):
    routines: list[RoutinePublic]
    can_schedule: bool
    can_use_default: bool
    limit: int
