"""The engine token a workflow child installs as its SDK credentials must
never appear in the execution's stored output.

worker.py installs the pre-minted engine token as this process's
BIFROST_ACCESS_TOKEN/BIFROST_REFRESH_TOKEN env vars (see
_set_process_engine_credentials) and hands the same value to the engine via
ExecutionRequest.engine_token. execute() registers it as a dynamic secret on
the ExecutionContext at creation time - the same mechanism SDK modules use
for config/integration secrets - so _scrub_outputs redacts it like any
other secret from the result, logs, variables and error message.
"""

import json
from io import StringIO
import logging

import pytest

from src.models.enums import ExecutionStatus
from src.sdk.context import Caller, Organization
from src.services.execution.engine import ExecutionRequest, _RuntimeLogSanitizingFormatter, execute

_ENGINE_TOKEN = "eng-secret-jwt-abcdefghijklmnop"


def _caller():
    return Caller(
        user_id="00000000-0000-0000-0000-000000000001",
        email="engine@bifrost.internal",
        name="Bifrost Engine",
    )


def _org():
    return Organization(
        id="22222222-2222-4222-8222-222222222222",
        name="Acme",
        is_active=True,
    )


def _request(func, **overrides):
    args = {
        "execution_id": "11111111-1111-4111-8111-111111111111",
        "caller": _caller(),
        "organization": _org(),
        "func": func,
        "name": "engine_token_workflow",
        "engine_token": _ENGINE_TOKEN,
    }
    args.update(overrides)
    return ExecutionRequest(**args)


async def test_engine_token_redacted_from_result():
    async def uses_engine_token():
        import os
        return {"token": os.environ.get("BIFROST_ACCESS_TOKEN", _ENGINE_TOKEN)}

    result = await execute(_request(uses_engine_token))
    assert result.status == ExecutionStatus.SUCCESS
    assert result.result["token"] == "[REDACTED]"


async def test_data_provider_caches_its_scrubbed_result(monkeypatch):
    from unittest.mock import AsyncMock

    from src.services.execution import engine

    read_cache = AsyncMock(return_value=None)
    write_cache = AsyncMock(return_value="2026-12-08T00:00:00+00:00")
    monkeypatch.setattr(engine, "_read_runtime_data_provider_cache", read_cache)
    monkeypatch.setattr(engine, "_write_runtime_data_provider_cache", write_cache)

    async def provider():
        return [{"label": f"example {_ENGINE_TOKEN}"}]

    result = await execute(_request(provider, tags=["data_provider"]))

    assert result.status == ExecutionStatus.SUCCESS
    assert result.result == [{"label": "example [REDACTED]"}]
    write_cache.assert_awaited_once_with({}, result.result)
    assert result.cache_expires_at == "2026-12-08T00:00:00+00:00"


async def test_circular_result_that_cannot_be_redacted_fails_as_serialization_error():
    async def workflow():
        result = []
        result.append(result)
        return result

    result = await execute(_request(workflow))

    assert result.status == ExecutionStatus.FAILED
    assert result.error_type == "SerializationError"
    assert "circular reference" in (result.error_message or "")


async def test_engine_token_redacted_from_logs():

    async def uses_engine_token():
        logging.getLogger(__name__).info("using token %s", _ENGINE_TOKEN)
        return "ok"

    result = await execute(_request(uses_engine_token))
    assert result.status == ExecutionStatus.SUCCESS
    assert result.logs, "expected the log line to be captured"
    assert _ENGINE_TOKEN not in json.dumps(result.logs)


async def test_engine_token_redacted_from_error_message():
    async def uses_engine_token():
        raise RuntimeError(f"auth failed for {_ENGINE_TOKEN}")

    result = await execute(_request(uses_engine_token))
    assert result.status == ExecutionStatus.FAILED
    assert _ENGINE_TOKEN not in (result.error_message or "")


async def test_needs_reauth_keeps_recovery_metadata_through_the_engine():
    from bifrost._errors import NeedsReauthError

    metadata = {
        "reauth_url": "/me/connections/integration/abc/connect",
        "connection_id": "integration:abc",
        "reason": "reconnect",
    }

    async def needs_reauth():
        raise NeedsReauthError("Reconnect HaloPSA before running this workflow.", metadata)

    result = await execute(_request(needs_reauth))

    assert result.status == ExecutionStatus.FAILED
    assert result.error_type == "needs_reauth"
    assert result.details == metadata


@pytest.mark.parametrize("format_secret", [str, repr], ids=["plain", "escaped"])
def test_multiline_secret_is_redacted_from_formatted_log_records(format_secret):
    secret = "fixture-first-line\nfixture-second-line"
    record = logging.LogRecord(
        __name__, logging.INFO, __file__, 1, "fixture credential: %s", (format_secret(secret),), None,
    )
    formatter = _RuntimeLogSanitizingFormatter(logging.Formatter(), lambda: {secret})

    formatted = formatter.format(record)

    assert formatted == f"fixture credential: {format_secret('[REDACTED]')}"


@pytest.mark.parametrize("error_type", [RuntimeError, TypeError])
@pytest.mark.parametrize("format_secret", [str, repr], ids=["plain", "escaped"])
async def test_multiline_secret_is_redacted_from_tracebacks_and_errors(error_type, format_secret):
    secret = "fixture-first-line\nfixture-second-line"

    async def fails():
        credential = format_secret(secret)
        raise error_type(f"fixture failed with {credential}")

    stream = StringIO()
    console = logging.StreamHandler(stream)
    root = logging.getLogger()
    root.addHandler(console)
    try:
        result = await execute(_request(fails, engine_token=secret))
    finally:
        root.removeHandler(console)

    assert result.status == ExecutionStatus.FAILED
    assert "[REDACTED]" in (result.error_message or "")
    for fragment in secret.splitlines():
        assert fragment not in json.dumps(result.logs)
        assert fragment not in stream.getvalue()


@pytest.mark.parametrize("error_type", [RuntimeError, TypeError])
async def test_unknown_header_credential_is_redacted_from_failed_workflow_outputs(error_type):
    """Both wrapped workflow errors and the outer error path scrub their sinks."""
    async def fails_with_header():
        raise error_type("Authorization: Bearer workflow-exception-secret")

    stream = StringIO()
    console = logging.StreamHandler(stream)
    console.setFormatter(logging.Formatter("[worker] %(levelname)s - %(message)s"))
    root = logging.getLogger()
    root.addHandler(console)
    try:
        result = await execute(_request(fails_with_header, engine_token=None))
    finally:
        root.removeHandler(console)

    assert result.status == ExecutionStatus.FAILED
    assert result.error_type == error_type.__name__
    assert "workflow-exception-secret" not in (result.error_message or "")
    assert "workflow-exception-secret" not in json.dumps(result.logs)
    assert "workflow-exception-secret" not in stream.getvalue()
    assert "[REDACTED]" in (result.error_message or "")


async def test_engine_token_redacted_from_variables():
    async def holds_token_in_local():
        captured_token = _ENGINE_TOKEN  # traced as a local variable
        return "ok" if captured_token else "missing"

    result = await execute(_request(holds_token_in_local))
    assert result.status == ExecutionStatus.SUCCESS
    assert _ENGINE_TOKEN not in json.dumps(result.variables or {})


async def test_worker_scope_scrubs_thread_secrets_before_and_during_execution(monkeypatch):
    from threading import Thread

    from bifrost._context import collect_worker_secrets, register_secret
    from src.services.execution.virtual_import import get_virtual_finder, remove_virtual_import_hook

    # Importing the child entry point installs a process-wide workspace finder.
    # This test replaces run_execution and must leave the parent import path intact.
    prior_finder = get_virtual_finder()
    from src.services.execution import simple_worker, worker

    if prior_finder is None:
        remove_virtual_import_hook()

    startup_secret = "startup-fixture-value"
    execution_secret = "execution-fixture-value"

    def register_from_thread(value):
        thread = Thread(target=register_secret, args=(value,))
        thread.start()
        thread.join()

    async def run(_execution_id, _context):
        register_from_thread(startup_secret)
        logging.getLogger(__name__).info("startup: %s", startup_secret)

        async def emits_thread_value():
            register_from_thread(execution_secret)
            logging.getLogger(__name__).info("execution: %s", execution_secret)
            return execution_secret

        result = await execute(_request(emits_thread_value))
        return {"status": result.status.value, "result": result.result}

    monkeypatch.setattr(worker, "run_execution", run)
    stream = StringIO()
    console = logging.StreamHandler(stream)
    root = logging.getLogger()
    root.addHandler(console)
    try:
        envelope = await simple_worker._execute_async("test-execution", "test-worker", {})
    finally:
        root.removeHandler(console)

    assert envelope["result"] == "[REDACTED]"
    assert "startup: [REDACTED]" in stream.getvalue()
    assert "execution: [REDACTED]" in stream.getvalue()
    assert not collect_worker_secrets()


async def test_no_engine_token_means_no_secret_registered():
    """A request without a pre-minted token (e.g. direct engine.execute()
    tests) must not register an empty string as a secret."""
    async def clean():
        return "ok"

    result = await execute(_request(clean, engine_token=None))
    assert result.status == ExecutionStatus.SUCCESS
    assert result.result == "ok"


async def test_a_token_refreshed_while_the_workflow_loads_is_redacted(monkeypatch):
    """An epoch change between dispatch and the child's module fetch: the
    fetch is challenged and refreshes before the execution context exists.
    The refreshed token must still be redacted from the run's output."""
    import httpx

    import bifrost.client as client_mod
    from bifrost._context import clear_execution_context

    api = "http://api.loading.test"
    refreshed = "refreshed-while-loading-abcdefghijk"
    monkeypatch.setenv("BIFROST_API_URL", api)
    monkeypatch.setenv("BIFROST_ACCESS_TOKEN", _ENGINE_TOKEN)
    monkeypatch.setenv("BIFROST_REFRESH_TOKEN", "run-refresh-token-abcdefghijklmnop")
    client_mod._reset_refresh_coordinators_for_tests()
    clear_execution_context()
    # The run's log delivery builds and caches an SDK client from these
    # process credentials; never leave it behind for later tests.
    monkeypatch.setattr(client_mod._thread_local, "bifrost_client", None, raising=False)

    class RefreshEndpoint:
        def __init__(self, *, base_url, timeout):
            assert base_url == api

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, path, *, json):
            return httpx.Response(
                200,
                json={"access_token": refreshed, "refresh_token": json["refresh_token"], "expires_in": 3600},
                request=httpx.Request("POST", f"{api}{path}"),
            )

    with monkeypatch.context() as patched:
        patched.setattr(client_mod.httpx, "AsyncClient", RefreshEndpoint)
        # The cold module fetch refreshes synchronously, before execute()
        # creates the execution context.
        assert client_mod._refresh_connection_access_token_sync(api, _ENGINE_TOKEN) == refreshed

    async def logs_its_current_token():
        import os

        token = os.environ["BIFROST_ACCESS_TOKEN"]
        logging.getLogger(__name__).info("current token %s", token)
        return {"token": token}

    result = await execute(_request(logs_its_current_token))
    client_mod._reset_refresh_coordinators_for_tests()

    assert result.status == ExecutionStatus.SUCCESS
    assert result.result["token"] == "[REDACTED]"
    assert result.logs
    assert refreshed not in json.dumps(result.logs)


@pytest.mark.parametrize("fail", [False, True])
async def test_runtime_context_snapshot_scrubs_registered_tokens_on_both_outcomes(fail):
    from bifrost._context import get_execution_context

    live = {}

    async def writes_runtime_snapshot():
        context = get_execution_context()
        context.parameters["auth"] = f"Bearer {_ENGINE_TOKEN}"
        context.parameters["count"] = 42
        context.startup = {"secret": _ENGINE_TOKEN}
        context.form_inputs["secret"] = _ENGINE_TOKEN
        context.embed["secret"] = _ENGINE_TOKEN
        live["context"] = context
        if fail:
            raise RuntimeError("controlled failure")
        return "ok"

    result = await execute(_request(writes_runtime_snapshot))

    assert result.status == (ExecutionStatus.FAILED if fail else ExecutionStatus.SUCCESS)
    assert result.execution_context is not None
    assert _ENGINE_TOKEN not in json.dumps(result.execution_context)
    assert result.execution_context["parameters"] == {"auth": "Bearer [REDACTED]", "count": 42}
    assert live["context"].parameters["auth"] == f"Bearer {_ENGINE_TOKEN}"


@pytest.mark.parametrize("fails", [False, True])
async def test_printed_output_is_redacted_before_streaming_and_retention(monkeypatch, fails):
    import sys

    from bifrost._context import get_execution_context
    from src.services.execution import engine

    original_streams = sys.stdout, sys.stderr
    sent = []
    secret = "multiline-first\nmultiline-second"

    def write_log(level, message):
        assert (sys.stdout, sys.stderr) == original_streams
        sent.append((level, message))

    monkeypatch.setattr(engine, "write_log", write_log)

    async def workflow():
        print(f"printed {secret}")
        print("Authorization: Bearer private-header", file=sys.stderr, end="")
        get_execution_context()._register_dynamic_secret(secret)
        if fails:
            raise RuntimeError("failed after printing")

    result = await execute(_request(workflow))
    assert result.status == (ExecutionStatus.FAILED if fails else ExecutionStatus.SUCCESS)
    assert sent == [("INFO", "printed [REDACTED]"), ("ERROR", "Authorization: [REDACTED]")]
    assert [(row["level"], row["message"]) for row in result.logs[:2]] == [
        (level.lower(), message) for level, message in sent
    ]


@pytest.mark.parametrize(
    "format_value",
    [json.dumps, lambda value: json.dumps(value, ensure_ascii=False), repr],
    ids=["json-ascii", "json-unicode", "dict-repr"],
)
async def test_printed_serialized_secret_is_redacted_before_streaming_and_retention(
    monkeypatch, format_value,
):
    from unittest.mock import Mock

    from bifrost._context import get_execution_context
    from src.services.execution import engine

    write_log = Mock()
    monkeypatch.setattr(engine, "write_log", write_log)
    secret = """clé-'part one"\npart two\x00"""

    async def workflow():
        get_execution_context()._register_dynamic_secret(secret)
        print(format_value({"credential": secret, "other": "kept"}))

    result = await execute(_request(workflow))
    expected = format_value({"credential": "[REDACTED]", "other": "kept"})

    assert result.status == ExecutionStatus.SUCCESS
    write_log.assert_called_once_with(level="INFO", message=expected)
    assert [row["message"] for row in result.logs] == [expected]


async def test_sdk_registers_magic_login_before_response_validation(monkeypatch):
    from importlib import import_module
    from unittest.mock import AsyncMock

    from httpx import Response

    from bifrost import users

    credential = "fake-credential-in-malformed-sdk-response"
    url = f"https://bifrost.invalid/auth/magic-link#token={credential}"
    client = AsyncMock()
    client.engine_request.return_value = Response(201, json={
        "link_id": "fake-link-id",
        "expires_at": url,
        "url": url,
    })
    monkeypatch.setattr(import_module("bifrost.users"), "get_client", lambda: client)

    async def workflow():
        return await users.create_magic_link("fake-user-id")

    result = await execute(_request(workflow, engine_token=None))
    assert result.status == ExecutionStatus.FAILED
    assert "expires_at" in (result.error_message or "")
    diagnostics = json.dumps({"error": result.error_message, "logs": result.logs})
    assert "input_value=" not in diagnostics
    assert "malformed-sdk-response" not in diagnostics
