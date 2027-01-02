"""Read successful recorded permission decisions for conversion proposals."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from src.models.contracts.permissions import parse_permission
from src.services.audit_access_rollups import recorded_permission_evidence


async def recorded_permission_requirements(
    db: AsyncSession, workflow_id: UUID, *, window_days: int
) -> list[str]:
    """Use successful recorded permission decisions, including elevated branches."""
    since = datetime.now(timezone.utc) - timedelta(days=window_days)
    candidates = await recorded_permission_evidence(db, workflow_id, since)
    permissions: list[str] = []
    for permission in candidates:
        # Exclude wildcard authority and stale or malformed audit facts.
        try:
            parse_permission(permission)
        except ValueError:
            continue
        permissions.append(permission)
    return sorted(permissions)
