"""Read-only reporting SDK facade.

Each operation uses the same authorized HTTP route as the Reporting UI.  In a
workflow it travels through the worker's private SDK socket, never direct SQL.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal
from uuid import UUID

from .client import get_client, raise_for_status_with_detail

ReportName = Literal["overview", "ai", "workflows", "storage", "activity", "reconciliation"]


def _query_params(values: dict[str, Any]) -> dict[str, str]:
    params: dict[str, str] = {}
    for name, value in values.items():
        if value is None:
            continue
        if name == "group_by" and isinstance(value, (list, tuple)):
            value = ",".join(value)
        if isinstance(value, date):
            value = value.isoformat()
        elif isinstance(value, UUID):
            value = str(value)
        elif isinstance(value, bool):
            value = str(value).lower()
        else:
            value = str(value)
        params[name] = value
    return params


class reports:
    """On-demand organization-scoped reporting operations."""

    @staticmethod
    async def _explore(report: ReportName, **query: Any) -> dict[str, Any]:
        response = await get_client().engine_request(
            "GET", f"/api/reports/explore/{report}", params=_query_params(query)
        )
        raise_for_status_with_detail(response)
        return response.json()

    @staticmethod
    async def overview(**query: Any) -> dict[str, Any]:
        """Return period totals, daily trends, and organization hotspots."""
        return await reports._explore("overview", **query)

    @staticmethod
    async def ai(**query: Any) -> dict[str, Any]:
        """Return AI calls, token and cost reporting groups."""
        return await reports._explore("ai", **query)

    @staticmethod
    async def workflows(**query: Any) -> dict[str, Any]:
        """Return aggregated workflow resource and execution-range metrics."""
        return await reports._explore("workflows", **query)

    @staticmethod
    async def storage(**query: Any) -> dict[str, Any]:
        """Return storage snapshots and observed storage activity."""
        return await reports._explore("storage", **query)

    @staticmethod
    async def activity(**query: Any) -> dict[str, Any]:
        """Return resource activity and observation coverage."""
        return await reports._explore("activity", **query)

    @staticmethod
    async def reconciliation(**query: Any) -> dict[str, Any]:
        """Return operator-only storage reconciliation findings."""
        return await reports._explore("reconciliation", **query)


__all__ = ["reports"]
