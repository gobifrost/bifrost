"""R2a-2 Part 2 (post-review rework): the workflow-operation-usage Redis
counter increment.

Previously a synthetic per-route FastAPI dependency; now inline in the
request-context middleware (src/core/app_wiring.py), read from
``request.scope["route"]`` when the response starts — routing has
necessarily happened by then. The broken-stream case exercises both the
worker socket and the main HTTP app, including its CSRF and embed middleware.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from src.core.app_wiring import _record_workflow_operation_usage
from src.core.principal import UserPrincipal
from tests.helpers.runtime_tokens import legacy_engine_token
from src.models.contracts.workflow_permissions import WorkflowPermissionMode
from src.services.authorization.context import AuthorizationContext
from src.services.authorization.explain import Powers, RunUser
from src.services.authorization.runtime import RuntimeAuthority
from src.services.execution.worker_sdk_http import build_worker_sdk_app


def _fake_redis():
    pipe = MagicMock()
    pipe.execute = AsyncMock()
    conn = MagicMock()
    conn.pipeline.return_value = pipe
    client = MagicMock()
    client._get_redis = AsyncMock(return_value=conn)
    return client, pipe


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


def _session_factory():
    return _Session


def _install_runtime_principal(
    monkeypatch: pytest.MonkeyPatch, execution_id: UUID, workflow_id: UUID
) -> None:
    """Install the durable workflow fact resolved for an engine token."""
    actor_id, run_user_id = uuid4(), uuid4()
    context = AuthorizationContext(
        user_id=run_user_id,
        home_organization_id=None,
        base_role_id=uuid4(),
        is_external=False,
        base_permissions=frozenset(),
    )
    authority = RuntimeAuthority(
        kind="workflow_execution",
        credential_id=execution_id,
        run_user=RunUser(run_user_id, context, None, is_active=True),
        powers=Powers(WorkflowPermissionMode.FULL, ()),
        acting_user_id=actor_id,
        organization_id=None,
        workflow_id=workflow_id,
        started_by_user_id=run_user_id,
        root_execution_id=execution_id,
    )
    principal = UserPrincipal(
        user_id=actor_id,
        email="workflow-engine@example.test",
        organization_id=None,
        is_verified=True,
        engine_execution_id=str(execution_id),
        run_user_id=run_user_id,
        started_by_user_id=run_user_id,
        root_execution_id=execution_id,
        workflow_id=workflow_id,
        runtime_authority=authority,
    )
    resolver = AsyncMock(return_value=principal)
    monkeypatch.setattr("src.core.database.get_session_factory", _session_factory)
    monkeypatch.setattr(
        "src.services.authorization.runtime_auth.load_runtime_principal", resolver
    )


class TestWorkflowOperationUsageMiddleware:
    @pytest.mark.asyncio
    async def test_catalogued_route_uses_operation_id_as_key(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        app = build_worker_sdk_app()

        @app.get(
            "/__test__/wf-usage-catalogued",
            operation_id="__test__.wf_usage_catalogued",
        )
        async def _catalogued():
            return {"ok": True}

        workflow_id = uuid4()
        execution_id = uuid4()
        token, _ = legacy_engine_token(execution_id=str(execution_id), timeout_seconds=300)
        _install_runtime_principal(monkeypatch, execution_id, workflow_id)

        fake_redis_client, pipe = _fake_redis()
        transport = httpx.ASGITransport(app=app)
        with patch(
            "src.core.redis_client.get_redis_client", return_value=fake_redis_client
        ):
            async with httpx.AsyncClient(
                transport=transport, base_url="http://bifrost-engine"
            ) as client:
                response = await client.get(
                    "/__test__/wf-usage-catalogued",
                    headers={"Authorization": f"Bearer {token}"},
                )
        assert response.status_code == 200, response.text

        pipe.hincrby.assert_called_once()
        (key, field, amount), _ = pipe.hincrby.call_args
        assert key.startswith("bifrost:wf_usage:")
        assert field == f"{workflow_id}|__test__.wf_usage_catalogued"
        assert amount == 1
        pipe.expire.assert_called_once_with(key, 60 * 60 * 24 * 3)

    @pytest.mark.asyncio
    async def test_uncatalogued_route_uses_method_and_path_template(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        app = build_worker_sdk_app()

        @app.get("/__test__/wf-usage-uncatalogued/{item_id}")
        async def _uncatalogued(item_id: str):
            return {"ok": True, "item_id": item_id}

        workflow_id = uuid4()
        execution_id = uuid4()
        token, _ = legacy_engine_token(execution_id=str(execution_id), timeout_seconds=300)
        _install_runtime_principal(monkeypatch, execution_id, workflow_id)

        fake_redis_client, pipe = _fake_redis()
        transport = httpx.ASGITransport(app=app)
        with patch(
            "src.core.redis_client.get_redis_client", return_value=fake_redis_client
        ):
            async with httpx.AsyncClient(
                transport=transport, base_url="http://bifrost-engine"
            ) as client:
                response = await client.get(
                    "/__test__/wf-usage-uncatalogued/abc123",
                    headers={"Authorization": f"Bearer {token}"},
                )
        assert response.status_code == 200, response.text

        (_key, field, _amount), _ = pipe.hincrby.call_args
        assert field == f"{workflow_id}|GET /__test__/wf-usage-uncatalogued/{{item_id}}"

    @pytest.mark.asyncio
    async def test_counter_and_lifetime_are_written_in_one_transaction(self):
        client, pipe = _fake_redis()
        with patch("src.core.redis_client.get_redis_client", return_value=client):
            await _record_workflow_operation_usage(str(uuid4()), "sdk.get_config")
        client._get_redis.return_value.pipeline.assert_called_once_with(transaction=True)
        pipe.hincrby.assert_called_once()
        pipe.expire.assert_called_once_with(pipe.hincrby.call_args.args[0], 60 * 60 * 24 * 3)
        pipe.execute.assert_awaited_once_with()

    @pytest.mark.asyncio
    async def test_no_engine_workflow_id_skips_increment_entirely(self):
        app = build_worker_sdk_app()

        @app.get("/__test__/wf-usage-no-claim")
        async def _no_claim():
            return {"ok": True}

        transport = httpx.ASGITransport(app=app)
        with patch("src.core.redis_client.get_redis_client") as get_redis:
            async with httpx.AsyncClient(
                transport=transport, base_url="http://bifrost-engine"
            ) as client:
                response = await client.get("/__test__/wf-usage-no-claim")
        assert response.status_code == 200, response.text
        get_redis.assert_not_called()

    @pytest.mark.asyncio
    async def test_redis_failure_does_not_fail_the_request(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """A Redis outage must never fail (or slow) the request it tags."""
        app = build_worker_sdk_app()

        @app.get("/__test__/wf-usage-redis-down")
        async def _redis_down():
            return {"ok": True}

        execution_id = uuid4()
        token, _ = legacy_engine_token(execution_id=str(execution_id), timeout_seconds=300)
        _install_runtime_principal(monkeypatch, execution_id, uuid4())

        transport = httpx.ASGITransport(app=app)
        with patch(
            "src.core.redis_client.get_redis_client",
            side_effect=RuntimeError("redis is down"),
        ):
            async with httpx.AsyncClient(
                transport=transport, base_url="http://bifrost-engine"
            ) as client:
                response = await client.get(
                    "/__test__/wf-usage-redis-down",
                    headers={"Authorization": f"Bearer {token}"},
                )
        assert response.status_code == 200, response.text

    @pytest.mark.asyncio
    async def test_a_refused_credential_counts_no_operation(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        app = build_worker_sdk_app()

        @app.get("/__test__/wf-usage-refused")
        async def _refused():
            raise HTTPException(status_code=401, detail="Not authenticated")

        execution_id = uuid4()
        token, _ = legacy_engine_token(execution_id=str(execution_id), timeout_seconds=300)
        _install_runtime_principal(monkeypatch, execution_id, uuid4())

        fake_redis_client, pipe = _fake_redis()
        transport = httpx.ASGITransport(app=app)
        with patch(
            "src.core.redis_client.get_redis_client", return_value=fake_redis_client
        ):
            async with httpx.AsyncClient(
                transport=transport, base_url="http://bifrost-engine"
            ) as client:
                response = await client.get(
                    "/__test__/wf-usage-refused",
                    headers={"Authorization": f"Bearer {token}"},
                )
        assert response.status_code == 401, response.text
        pipe.hincrby.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("main_app", [False, True], ids=["worker", "main"])
    async def test_a_response_that_fails_after_starting_is_still_counted(
        self, monkeypatch: pytest.MonkeyPatch, main_app: bool
    ):
        """The operation ran once its response started, even if the body
        then fails or the client goes away."""
        if main_app:
            from src.main import create_app

            # Leave the test route reachable past the main app's root MCP mount.
            with patch("src.main._get_mcp_asgi_app", return_value=None):
                app = create_app()
        else:
            app = build_worker_sdk_app()

        @app.get("/__test__/wf-usage-broken-stream")
        async def _broken_stream():
            async def body():
                yield b"partial"
                raise RuntimeError("stream broke")

            return StreamingResponse(body())

        execution_id = uuid4()
        token, _ = legacy_engine_token(execution_id=str(execution_id), timeout_seconds=300)
        _install_runtime_principal(monkeypatch, execution_id, uuid4())

        fake_redis_client, pipe = _fake_redis()
        transport = httpx.ASGITransport(app=app)
        with patch(
            "src.core.redis_client.get_redis_client", return_value=fake_redis_client
        ):
            async with httpx.AsyncClient(
                transport=transport, base_url="http://bifrost-engine"
            ) as client:
                with pytest.raises(RuntimeError, match="stream broke"):
                    await client.get(
                        "/__test__/wf-usage-broken-stream",
                        headers={"Authorization": f"Bearer {token}"},
                    )
        pipe.hincrby.assert_called_once()
