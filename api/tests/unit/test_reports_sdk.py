"""SDK report queries use the worker-aware authorized HTTP transport."""

from __future__ import annotations

import importlib
from datetime import date
from uuid import UUID

import pytest

from bifrost import reports


class _Response:
    is_success = True

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return {"report": "ai", "rows": []}


class _Client:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    async def engine_request(self, method: str, path: str, *, params: dict[str, str]) -> _Response:
        self.calls.append((method, path, params))
        return _Response()


@pytest.mark.asyncio
async def test_sdk_forwards_report_query_as_get_params(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Client()
    reports_module = importlib.import_module("bifrost.reports")
    monkeypatch.setattr(reports_module, "get_client", lambda: client)
    workflow_id = UUID("12345678-1234-5678-1234-567812345678")

    result = await reports.ai(
        start_date=date(2026, 12, 1),
        end_date="2026-12-08",
        org_id="customer-org",
        group_by=["organization", "model"],
        workflow_id=workflow_id,
        include_unknown=False,
        page=2,
    )

    assert result == {"report": "ai", "rows": []}
    assert client.calls == [
        (
            "GET",
            "/api/reports/explore/ai",
            {
                "start_date": "2026-12-01",
                "end_date": "2026-12-08",
                "org_id": "customer-org",
                "group_by": "organization,model",
                "workflow_id": str(workflow_id),
                "include_unknown": "false",
                "page": "2",
            },
        )
    ]
