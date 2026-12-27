"""CLI reporting commands preserve the API response shape under --json."""

from __future__ import annotations

import json

from click.testing import CliRunner

from bifrost import client as bifrost_client_module
from bifrost.commands.reports import reports_group


class _Response:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, object]:
        return {"report": "workflows", "rows": [], "page": 1, "page_size": 50, "total_rows": 0}


class _Client:
    async def get(self, path: str, *, params: dict[str, str]) -> _Response:
        assert path == "/api/reports/explore/workflows"
        assert params == {"start_date": "2026-12-01", "end_date": "2026-12-08", "sort": "max_memory"}
        return _Response()


def test_reports_cli_calls_explore_and_emits_unmodified_json(monkeypatch) -> None:
    client = _Client()
    monkeypatch.setattr(
        bifrost_client_module.BifrostClient,
        "get_instance",
        classmethod(lambda cls, require_auth=False: client),
    )

    result = CliRunner().invoke(
        reports_group,
        ["workflows", "--start-date", "2026-12-01", "--end-date", "2026-12-08", "--sort", "max_memory", "--json"],
        standalone_mode=False,
        catch_exceptions=False,
    )

    assert result.exit_code == 0
    assert json.loads(result.output) == {"page": 1, "page_size": 50, "report": "workflows", "rows": [], "total_rows": 0}
