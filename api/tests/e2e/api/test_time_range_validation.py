from uuid import uuid4

import pytest


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("path", "bounds"),
    [
        (f"/api/events/sources/{uuid4()}/events", ("since", "until")),
        ("/api/executions/logs", ("start_date", "end_date")),
        ("/api/audit", ("start_date", "end_date")),
        ("/api/agent-runs", ("start_date", "end_date")),
    ],
    ids=["events", "execution-logs", "audit", "agent-runs"],
)
def test_malformed_time_range_returns_422(e2e_client, platform_admin, path, bounds):
    for bound in bounds:
        response = e2e_client.get(
            path,
            headers=platform_admin.headers,
            params={bound: "not-a-date"},
        )
        assert response.status_code == 422, response.text
        body = response.json()
        assert body["error"] == "validation_error"
        assert body["message"].startswith(f"query.{bound}:"), body
