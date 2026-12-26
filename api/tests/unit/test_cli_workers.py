"""Unit tests for the platform worker inventory CLI."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest import mock

import httpx
from click.testing import CliRunner

from bifrost import client as bifrost_client_module
from bifrost.commands.workers import workers_group


_INSTANCE_ID = "11111111-1111-1111-1111-111111111111"
_OTHER_INSTANCE_ID = "22222222-2222-2222-2222-222222222222"


def _instance(
    worker_id: str = _INSTANCE_ID,
    *,
    state: str = "ready",
    acknowledged_at: str | None = None,
) -> dict[str, Any]:
    return {
        "id": worker_id,
        "form": "static",
        "state": state,
        "capacity_scope": None,
        "capacity_resource_uid": None,
        "version": "v1.0.0",
        "created_at": "2026-12-17T12:00:00Z",
        "drain_acknowledged_at": acknowledged_at,
        "ended_at": "2026-12-17T12:01:00Z" if state == "retired" else None,
        "end_reason": "manual_drain" if state == "retired" else None,
    }


class _FakeClient:
    def __init__(self, responses: list[tuple[str, dict[str, Any]]]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def get(self, path: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        self.calls.append(("GET", path, dict(params or {})))
        return self._response("GET", path)

    async def post(self, path: str, *, json: dict[str, Any] | None = None) -> httpx.Response:
        self.calls.append(("POST", path, json))
        return self._response("POST", path)

    def _response(self, method: str, path: str) -> httpx.Response:
        expected_path, payload = self.responses.pop(0)
        assert path == expected_path
        return httpx.Response(
            200,
            json=payload,
            request=httpx.Request(method, f"https://bifrost.test{path}"),
        )


def _invoke(args: list[str], client: _FakeClient):
    with mock.patch.object(
        bifrost_client_module.BifrostClient,
        "get_instance",
        classmethod(lambda cls, require_auth=False: client),
    ):
        return CliRunner().invoke(
            workers_group, args, catch_exceptions=False
        )


class TestListWorkers:
    def test_list_pages_inventory_and_correlates_hostname(self) -> None:
        client = _FakeClient(
            [
                (
                    "/api/platform/workers/instances",
                    {
                        "items": [_instance()],
                        "next_cursor": {
                            "before_created_at": "2026-12-17T12:00:00Z",
                            "before_id": _INSTANCE_ID,
                        },
                    },
                ),
                (
                    "/api/platform/workers/instances",
                    {"items": [_instance(_OTHER_INSTANCE_ID)], "next_cursor": None},
                ),
                (
                    "/api/platform/workers",
                    {
                        "pools": [
                            {"worker_id": _INSTANCE_ID, "hostname": "worker-a"},
                            {"worker_id": "unrelated", "hostname": "worker-z"},
                        ],
                        "total": 2,
                    },
                ),
            ]
        )

        result = _invoke(["list", "--form", "static", "--json"], client)

        assert result.exit_code == 0, result.output
        assert [call[:2] for call in client.calls] == [
            ("GET", "/api/platform/workers/instances"),
            ("GET", "/api/platform/workers/instances"),
            ("GET", "/api/platform/workers"),
        ]
        assert client.calls[0][2] == {"form": "static"}
        assert client.calls[1][2] == {
            "form": "static",
            "before_created_at": "2026-12-17T12:00:00Z",
            "before_id": _INSTANCE_ID,
        }
        payload = json.loads(result.stdout)
        assert payload["items"][0]["hostname"] == "worker-a"
        assert payload["items"][1]["hostname"] is None


class TestDrainWorker:
    def test_drain_requires_a_uuid_before_sending_a_request(self) -> None:
        client = _FakeClient([])

        result = _invoke(["drain", "not-a-uuid"], client)

        assert result.exit_code == 2
        assert client.calls == []

    def test_drain_posts_no_body_and_emits_inventory_worker(self) -> None:
        worker = _instance(state="draining")
        client = _FakeClient(
            [(f"/api/platform/workers/{_INSTANCE_ID}/drain", worker)]
        )

        result = _invoke(["drain", _INSTANCE_ID, "--json"], client)

        assert result.exit_code == 0, result.output
        assert client.calls == [
            ("POST", f"/api/platform/workers/{_INSTANCE_ID}/drain", None)
        ]
        assert json.loads(result.stdout) == worker

    def test_drain_rejects_a_response_for_another_worker(self) -> None:
        client = _FakeClient(
            [
                (
                    f"/api/platform/workers/{_INSTANCE_ID}/drain",
                    _instance(_OTHER_INSTANCE_ID, state="draining"),
                )
            ]
        )

        result = _invoke(["drain", _INSTANCE_ID], client)

        assert result.exit_code == 1
        assert "not" in result.output

    def test_drain_rejects_a_non_draining_response(self) -> None:
        client = _FakeClient(
            [(f"/api/platform/workers/{_INSTANCE_ID}/drain", _instance(state="ready"))]
        )

        result = _invoke(["drain", _INSTANCE_ID], client)

        assert result.exit_code == 1
        assert "unexpected state" in result.output

    def test_drain_waits_for_acknowledged_retirement(self, monkeypatch) -> None:
        initial = _instance(state="draining")
        draining = _instance(state="draining")
        retired = _instance(
            state="retired", acknowledged_at="2026-12-17T12:00:02Z"
        )
        client = _FakeClient(
            [
                (f"/api/platform/workers/{_INSTANCE_ID}/drain", initial),
                ("/api/platform/workers/instances", {"items": [draining], "next_cursor": None}),
                ("/api/platform/workers/instances", {"items": [retired], "next_cursor": None}),
            ]
        )
        monkeypatch.setattr("bifrost.commands.workers.asyncio.sleep", mock.AsyncMock())

        result = _invoke(["drain", _INSTANCE_ID, "--wait", "--timeout", "5", "--json"], client)

        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout) == retired
        assert client.calls[1][2] == {"form": "static", "worker_id": _INSTANCE_ID}

    def test_drain_wait_rejects_non_static_response(self) -> None:
        external = {**_instance(state="draining"), "form": "external"}
        client = _FakeClient(
            [(f"/api/platform/workers/{_INSTANCE_ID}/drain", external)]
        )

        result = _invoke(["drain", _INSTANCE_ID, "--wait"], client)

        assert result.exit_code == 1
        assert "only for static" in result.output

    def test_drain_wait_fails_when_worker_returns_to_ready(self) -> None:
        client = _FakeClient(
            [
                (f"/api/platform/workers/{_INSTANCE_ID}/drain", _instance(state="draining")),
                (
                    "/api/platform/workers/instances",
                    {"items": [_instance(state="ready")], "next_cursor": None},
                ),
            ]
        )

        result = _invoke(["drain", _INSTANCE_ID, "--wait"], client)

        assert result.exit_code == 1
        assert "unexpected state 'ready'" in result.output

    def test_drain_wait_timeout_includes_inventory_request_time(self) -> None:
        client = _FakeClient(
            [
                (f"/api/platform/workers/{_INSTANCE_ID}/drain", _instance(state="draining")),
                (
                    "/api/platform/workers/instances",
                    {"items": [_instance(state="retired", acknowledged_at="2026-12-17T12:00:02Z")], "next_cursor": None},
                ),
            ]
        )
        async def never_responds(*_args, **_kwargs):
            await asyncio.Event().wait()

        with mock.patch.object(client, "get", side_effect=never_responds):
            result = _invoke(["drain", _INSTANCE_ID, "--wait", "--timeout", "0.1"], client)

        assert result.exit_code == 1
        assert "Timed out" in result.output

    def test_retirement_without_receipt_is_not_a_success(self) -> None:
        client = _FakeClient([
            (f"/api/platform/workers/{_INSTANCE_ID}/drain", _instance(state="draining")),
            ("/api/platform/workers/instances", {"items": [_instance(state="retired")]}),
        ])
        result = _invoke(["drain", _INSTANCE_ID, "--wait", "--json"], client)
        assert result.exit_code == 1
        assert "without a drain acknowledgement" in json.loads(result.stderr)["message"]

    def test_drain_wait_fails_when_worker_is_lost(self) -> None:
        client = _FakeClient(
            [
                (f"/api/platform/workers/{_INSTANCE_ID}/drain", _instance(state="draining")),
                (
                    "/api/platform/workers/instances",
                    {"items": [_instance(state="lost")], "next_cursor": None},
                ),
            ]
        )

        result = _invoke(["drain", _INSTANCE_ID, "--wait"], client)

        assert result.exit_code == 1
        assert "lost while draining" in result.output

    def test_drain_wait_fails_when_worker_disappears_from_inventory(self) -> None:
        client = _FakeClient(
            [
                (f"/api/platform/workers/{_INSTANCE_ID}/drain", _instance(state="draining")),
                ("/api/platform/workers/instances", {"items": [], "next_cursor": None}),
            ]
        )

        result = _invoke(["drain", _INSTANCE_ID, "--wait"], client)

        assert result.exit_code == 1
        assert "disappeared from worker inventory" in result.output


def test_maintenance_commands_use_the_active_generation() -> None:
    from bifrost.commands.maintenance import maintenance_group

    path = "/api/platform/maintenance"
    client = _FakeClient([
        (f"{path}/drain", {"generation": _INSTANCE_ID}),
        (f"{path}/status", {"ready_to_stop": True}),
        (f"{path}/resume/{_INSTANCE_ID}", {"draining": False}),
    ])
    with mock.patch.object(
        bifrost_client_module.BifrostClient, "get_instance",
        classmethod(lambda cls, require_auth=False: client),
    ):
        runner = CliRunner()
        for args in [["drain"], ["status"], ["resume", _INSTANCE_ID]]:
            result = runner.invoke(maintenance_group, ["--json", *args], catch_exceptions=False)
            assert result.exit_code == 0, result.output
            assert json.loads(result.output)
    assert [call[0] for call in client.calls] == ["POST", "GET", "POST"]
