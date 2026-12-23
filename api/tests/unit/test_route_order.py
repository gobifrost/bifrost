"""Routes match in registration order, so a late route costs more CPU per call."""

from src.main import app

WORKER_ROUTES = [
    "/api/files/read",
    "/api/sdk/modules-resolve",
    "/api/sdk/config/get",
    "/api/tables/{table_id}/documents/query",
    "/api/tables/{table_id}/documents/upsert",
]


def test_routes_workers_call_on_every_run_are_matched_first():
    paths = [getattr(route, "path", None) for route in app.routes]
    first_other_route = paths.index("/api/home")

    assert [p for p in WORKER_ROUTES if paths.index(p) > first_other_route] == []
