"""Contract models for CLI watch sessions."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class WatchSessionRequest(BaseModel):
    """Request to manage a CLI watch session."""
    action: Literal["start", "stop", "heartbeat"]
    prefix: str
    session_id: str | None = None
