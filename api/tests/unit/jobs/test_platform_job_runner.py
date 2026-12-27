"""Execution and diagnostics for durable platform jobs."""

import subprocess
import sys
import textwrap
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import BaseModel

from src.jobs.platform.base import PlatformJobDefinition, PlatformJobPolicy
from src.jobs.platform.runner import run_claimed_platform_job
from src.models.orm.platform_jobs import PlatformJob
from src.services.audit_context import current_actor


class _Payload(BaseModel):
    value: str


def test_runner_entrypoint_logs_job_id_on_unhandled_handler_failure():
    job_id, lease_token = uuid4(), uuid4()
    script = textwrap.dedent(
        """
        import runpy
        import sys
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock, Mock
        from uuid import UUID

        from pydantic import BaseModel

        from src.core import database
        from src.jobs.platform import registry
        from src.jobs.platform.base import PlatformJobDefinition, PlatformJobPolicy
        from src.models.orm.platform_jobs import PlatformJob
        from src.services import platform_jobs

        class Payload(BaseModel):
            pass

        job = PlatformJob(
            id=UUID(sys.argv[1]), status="running", job_type="test.failure",
            payload_version=1, payload={}, requested_by_user_id=sys.argv[1],
            requested_by_email="operator@example.com", requested_by_name="Operator",
        )
        definition = PlatformJobDefinition(
            job_type=job.job_type,
            payload_version=1,
            payload_model=Payload,
            handler=AsyncMock(side_effect=RuntimeError("unexpected job failure")),
            policy=PlatformJobPolicy(timeout_seconds=30),
        )

        @asynccontextmanager
        async def db_context():
            yield AsyncMock(execute=AsyncMock(
                return_value=Mock(scalar_one_or_none=Mock(return_value=job)),
            ))

        database.get_db_context = db_context
        database.init_db = AsyncMock()
        database.close_db = AsyncMock()
        registry.get_platform_job_definition = Mock(return_value=definition)
        platform_jobs.finish_platform_job = AsyncMock(return_value=True)

        runpy.run_module("src.jobs.platform.runner", run_name="__main__", alter_sys=True)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(job_id), str(lease_token)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "RuntimeError: unexpected job failure" in result.stderr
    assert f"Unhandled platform-job handler failure job_id={job_id}" in result.stderr


def _running_job(*, payload_version: int, payload: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        lease_token=uuid4(),
        status="running",
        job_type="application.sdk_update",
        payload_version=payload_version,
        payload=payload,
        encrypted_payload=None,
        organization_id=None,
        requested_by_user_id=str(uuid4()),
        requested_by_email="operator@example.com",
        requested_by_name="Operator",
        impersonated_by_user_id=None,
        impersonation_session_id=None,
        result=None,
    )


@pytest.mark.asyncio
async def test_runner_restores_requesting_actor_for_handler(monkeypatch) -> None:
    job_id = uuid4()
    lease_token = uuid4()
    organization_id = uuid4()
    user_id = uuid4()
    operator_id = uuid4()
    impersonation_session_id = uuid4()
    job = SimpleNamespace(
        id=job_id,
        lease_token=lease_token,
        status="running",
        job_type="test.actor",
        payload_version=1,
        payload={"value": "ok"},
        encrypted_payload=None,
        organization_id=organization_id,
        requested_by_user_id=str(user_id),
        requested_by_email="operator@example.com",
        requested_by_name="Operator",
        impersonated_by_user_id=operator_id,
        impersonation_session_id=impersonation_session_id,
        result=None,
    )
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db.execute.return_value = result

    @asynccontextmanager
    async def db_context():
        yield db

    async def handler(_context, _payload):
        actor = current_actor()
        assert actor is not None
        assert actor.user_id == user_id
        assert actor.organization_id == organization_id
        assert actor.email == "operator@example.com"
        assert actor.source == "platform_job"
        assert actor.impersonated_by_user_id == operator_id
        assert actor.impersonation_session_id == impersonation_session_id
        return {"ok": True}

    definition = PlatformJobDefinition(
        job_type="test.actor",
        payload_version=1,
        payload_model=_Payload,
        handler=handler,
        policy=PlatformJobPolicy(timeout_seconds=30),
    )
    finish = AsyncMock(return_value=True)
    monkeypatch.setattr("src.jobs.platform.runner.get_db_context", db_context)
    monkeypatch.setattr(
        "src.jobs.platform.runner.get_platform_job_definition",
        lambda _job_type: definition,
    )
    monkeypatch.setattr("src.jobs.platform.runner.finish_platform_job", finish)

    assert await run_claimed_platform_job(job_id, lease_token)
    assert current_actor() is None
    finish.assert_awaited_once_with(
        job_id, lease_token, status="succeeded", result={"ok": True}
    )


@pytest.mark.asyncio
async def test_old_sdk_update_runner_refuses_pinned_upgrade_payload(monkeypatch) -> None:
    """A pre-pinning worker must never silently ignore the new target fields."""
    from src.jobs.platform import runner

    job_id, lease_token = uuid4(), uuid4()
    job = SimpleNamespace(
        id=job_id, status="running", job_type="application.sdk_update",
        payload_version=2,
    )
    db = AsyncMock()
    db.execute.return_value = MagicMock()
    db.execute.return_value.scalar_one_or_none.return_value = job

    @asynccontextmanager
    async def context():
        yield db

    handler = AsyncMock(side_effect=AssertionError("old SDK handler executed"))
    monkeypatch.setattr(runner, "get_db_context", context)
    monkeypatch.setattr(runner, "get_platform_job_definition", lambda _kind: SimpleNamespace(
        handler=handler,
        payload_model_for_version=lambda _version: None,
    ))
    finish = AsyncMock(return_value=True)
    monkeypatch.setattr(runner, "finish_platform_job", finish)

    assert not await runner.run_claimed_platform_job(job_id, lease_token)
    handler.assert_not_awaited()
    assert finish.await_args.kwargs["error_code"] == "unsupported_payload_version"


@pytest.mark.asyncio
async def test_runner_dispatches_persisted_legacy_sdk_update_payload(
    db_session, monkeypatch
) -> None:
    from shared.models import ApplicationSdkUpdatePayloadV1
    from src.jobs.platform.application_sdk_update import ApplicationSdkUpdatePayload

    job_id, lease_token, application_id = uuid4(), uuid4(), uuid4()
    job = PlatformJob(
        id=job_id,
        job_type="application.sdk_update",
        payload_version=1,
        payload={"application_id": str(application_id)},
        requested_by_user_id=str(uuid4()),
        requested_by_email="operator@example.com",
        requested_by_name="Operator",
        title="Updating App SDK",
        status="running",
        lease_token=lease_token,
    )
    db_session.add(job)
    await db_session.flush()

    @asynccontextmanager
    async def db_context():
        yield db_session

    handled: list[ApplicationSdkUpdatePayloadV1] = []

    async def handler(_context, payload):
        handled.append(payload)
        return {"application_id": str(payload.application_id)}

    definition = PlatformJobDefinition(
        job_type="application.sdk_update",
        payload_version=2,
        payload_model=ApplicationSdkUpdatePayload,
        handler=handler,
        policy=PlatformJobPolicy(timeout_seconds=30),
        historical_payload_models={1: ApplicationSdkUpdatePayloadV1},
    )
    finish = AsyncMock(return_value=True)
    monkeypatch.setattr("src.jobs.platform.runner.get_db_context", db_context)
    monkeypatch.setattr(
        "src.jobs.platform.runner.get_platform_job_definition",
        lambda _job_type: definition,
    )
    monkeypatch.setattr("src.jobs.platform.runner.finish_platform_job", finish)

    assert await run_claimed_platform_job(job_id, lease_token)
    assert len(handled) == 1
    assert isinstance(handled[0], ApplicationSdkUpdatePayloadV1)
    assert handled[0].application_id == application_id
    finish.assert_awaited_once_with(
        job_id,
        lease_token,
        status="succeeded",
        result={"application_id": str(application_id)},
    )


@pytest.mark.asyncio
async def test_runner_rejects_automatic_fields_on_legacy_sdk_update_payload(
    monkeypatch,
) -> None:
    from shared.models import ApplicationSdkUpdatePayloadV1
    from src.jobs.platform import runner
    from src.jobs.platform.application_sdk_update import ApplicationSdkUpdatePayload

    job = _running_job(
        payload_version=1,
        payload={"application_id": str(uuid4()), "automatic_upgrade": True},
    )
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db.execute.return_value = result

    @asynccontextmanager
    async def db_context():
        yield db

    handler = AsyncMock()
    definition = PlatformJobDefinition(
        job_type="application.sdk_update",
        payload_version=2,
        payload_model=ApplicationSdkUpdatePayload,
        handler=handler,
        policy=PlatformJobPolicy(timeout_seconds=30),
        historical_payload_models={1: ApplicationSdkUpdatePayloadV1},
    )
    finish = AsyncMock(return_value=True)
    monkeypatch.setattr(runner, "get_db_context", db_context)
    monkeypatch.setattr(runner, "get_platform_job_definition", lambda _kind: definition)
    monkeypatch.setattr(runner, "finish_platform_job", finish)

    assert await runner.run_claimed_platform_job(job.id, job.lease_token)
    handler.assert_not_awaited()
    assert finish.await_args.kwargs["error_code"] == "invalid_payload"


@pytest.mark.asyncio
async def test_runner_uses_legacy_model_for_encrypted_sdk_update_payload(
    monkeypatch,
) -> None:
    from shared.models import ApplicationSdkUpdatePayloadV1
    from src.jobs.platform import runner
    from src.jobs.platform.application_sdk_update import ApplicationSdkUpdatePayload

    application_id = uuid4()
    job = _running_job(payload_version=1, payload={"protected": True})
    job.encrypted_payload = "encrypted"
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db.execute.return_value = result

    @asynccontextmanager
    async def db_context():
        yield db

    handled: list[ApplicationSdkUpdatePayloadV1] = []

    async def handler(_context, payload):
        handled.append(payload)
        return {}

    definition = PlatformJobDefinition(
        job_type="application.sdk_update",
        payload_version=2,
        payload_model=ApplicationSdkUpdatePayload,
        handler=handler,
        policy=PlatformJobPolicy(timeout_seconds=30),
        historical_payload_models={1: ApplicationSdkUpdatePayloadV1},
    )
    monkeypatch.setattr(runner, "get_db_context", db_context)
    monkeypatch.setattr(runner, "get_platform_job_definition", lambda _kind: definition)
    monkeypatch.setattr(
        "src.core.security.decrypt_secret",
        lambda _value: f'{{"application_id": "{application_id}"}}',
    )
    monkeypatch.setattr(runner, "finish_platform_job", AsyncMock(return_value=True))

    assert await runner.run_claimed_platform_job(job.id, job.lease_token)
    assert len(handled) == 1
    assert isinstance(handled[0], ApplicationSdkUpdatePayloadV1)
    assert handled[0].application_id == application_id


@pytest.mark.asyncio
async def test_runner_refuses_unknown_payload_version(monkeypatch) -> None:
    from shared.models import ApplicationSdkUpdatePayloadV1
    from src.jobs.platform import runner
    from src.jobs.platform.application_sdk_update import ApplicationSdkUpdatePayload

    job = _running_job(payload_version=99, payload={"application_id": str(uuid4())})
    db = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = job
    db.execute.return_value = result

    @asynccontextmanager
    async def db_context():
        yield db

    handler = AsyncMock(side_effect=AssertionError("handler executed"))
    definition = PlatformJobDefinition(
        job_type="application.sdk_update",
        payload_version=2,
        payload_model=ApplicationSdkUpdatePayload,
        handler=handler,
        policy=PlatformJobPolicy(timeout_seconds=30),
        historical_payload_models={1: ApplicationSdkUpdatePayloadV1},
    )
    finish = AsyncMock(return_value=True)
    monkeypatch.setattr(runner, "get_db_context", db_context)
    monkeypatch.setattr(runner, "get_platform_job_definition", lambda _kind: definition)
    monkeypatch.setattr(runner, "finish_platform_job", finish)

    assert not await runner.run_claimed_platform_job(job.id, job.lease_token)
    handler.assert_not_awaited()
    assert finish.await_args.kwargs["error_code"] == "unsupported_payload_version"


@pytest.mark.asyncio
async def test_runner_shares_storage_and_closes_it_before_the_database_when_a_job_fails(
    monkeypatch,
) -> None:
    from src.jobs.platform import runner

    events: list[str] = []
    monkeypatch.setattr(runner, "init_db", AsyncMock())
    monkeypatch.setattr(
        runner, "share_storage_clients", MagicMock(side_effect=lambda: events.append("share"))
    )
    monkeypatch.setattr(
        runner, "run_claimed_platform_job", AsyncMock(side_effect=RuntimeError("job failed"))
    )
    monkeypatch.setattr(
        runner, "close_shared_storage_clients", AsyncMock(side_effect=lambda: events.append("storage"))
    )
    monkeypatch.setattr(runner, "close_db", AsyncMock(side_effect=lambda: events.append("database")))

    with pytest.raises(RuntimeError, match="job failed"):
        await runner._main(str(uuid4()), str(uuid4()))

    assert events == ["share", "storage", "database"]
