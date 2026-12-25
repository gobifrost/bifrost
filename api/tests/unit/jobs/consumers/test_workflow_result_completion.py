"""The execution completion callback shares one result across its transports."""

import json
from multiprocessing import Pipe
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest

from src.core import workflow_result
from src.core.redis_client import RedisClient
from src.jobs.consumers import workflow_execution
from src.jobs.consumers.workflow_execution import WorkflowExecutionConsumer
from src.models.enums import ExecutionStatus
from src.services.execution.template_process import _RecvQueue, _send_child_result


@pytest.fixture
def completion(monkeypatch):
    session = AsyncMock()
    session.execute.return_value.one_or_none = MagicMock(
        return_value=MagicMock(workflow_id=None)
    )
    context = MagicMock()
    context.__aenter__.return_value = session
    monkeypatch.setattr("src.core.database.get_session_factory", lambda: MagicMock(return_value=context))
    monkeypatch.setattr(
        WorkflowExecutionConsumer, "_read_persisted_completion_timing",
        AsyncMock(return_value=(None, None)),
    )
    monkeypatch.setattr(WorkflowExecutionConsumer, "_record_completion_metrics", AsyncMock())
    monkeypatch.setattr("bifrost._logging.stage_logs_to_postgres", AsyncMock(return_value=MagicMock(count=0)))
    monkeypatch.setattr("bifrost._logging.acknowledge_staged_logs", AsyncMock())
    monkeypatch.setattr("bifrost._logging.flush_logs_to_postgres", AsyncMock())
    monkeypatch.setattr("src.core.cache.cleanup_execution_cache", AsyncMock())
    monkeypatch.setattr("src.services.events.builtins.emit_workflow_failure_events", AsyncMock())
    monkeypatch.setattr(workflow_execution, "publish_history_update", AsyncMock())
    monkeypatch.setattr(workflow_execution, "publish_execution_update", notification := AsyncMock())

    wire = AsyncMock()
    wire.get.return_value = json.dumps({"workflow_name": "test"})
    redis = RedisClient()
    redis._redis = wire
    monkeypatch.setattr(workflow_execution, "get_redis_client", lambda: redis)
    return WorkflowExecutionConsumer(pool=MagicMock()), session, wire, notification


def _written(session) -> dict:
    """The columns the completion's update wrote."""
    _statement, parameters = session.execute.await_args.args
    written = {name.removeprefix("new_"): value for name, value in parameters.items() if name.startswith("new_")}
    if "result" in written:
        written["result"] = json.loads(written["result"])
    return written


class NulResult:
    def __str__(self):
        return "private\x00result"


@pytest.mark.parametrize("frame", [b"[]", b"{", b'{"success": NaN}', b'{"success": "true"}'])
def test_child_pipe_rejects_invalid_frames(frame):
    read_end, write_end = Pipe(duplex=False)
    with read_end, write_end:
        write_end.send_bytes(frame)
        result = _RecvQueue(read_end).get(timeout=1)

    assert result["success"] is False
    assert result["error_type"] == "SerializationError"


def test_child_encoding_scrubs_registered_values_in_object_text():
    from bifrost._context import capture_worker_secrets, register_secret

    secret = "example-fixture-value"

    class ResultWithText:
        def __str__(self):
            return f"label: {secret}"

    read_end, write_end = Pipe(duplex=False)
    with read_end, write_end, capture_worker_secrets():
        with capture_worker_secrets():
            register_secret(secret)
        assert _send_child_result(write_end, {"success": True, "result": ResultWithText()})
        result = _RecvQueue(read_end).get(timeout=1)

    assert result["result"] == "label: [REDACTED]"


def _cycle():
    result = []
    result.append(result)
    return result


@pytest.mark.parametrize("sync", [False, True], ids=["async", "sync"])
@pytest.mark.parametrize(
    ("value", "problem"),
    [
        ({"nested": [float("nan")]}, "non-finite number"),
        (float("inf"), "non-finite number"),
        (-float("inf"), "non-finite number"),
        ({float("inf"): "private"}, "non-finite number"),
        ({"private\x00key": 42}, "NUL character"),
        ("private\x00result", "NUL character"),
        ("\\private\\\x00result", "NUL character"),
        (NulResult(), "NUL character"),
        ({"nested": ["\ud800"]}, "unpaired Unicode surrogate"),
        ({"\\\udc00": 42}, "unpaired Unicode surrogate"),
        (r"\ud800" + "\udc00", "unpaired Unicode surrogate"),
        (_cycle(), "circular reference"),
    ],
    ids=["nan", "inf", "negative-inf", "inf-key", "nul-key", "nul-value",
         "nul-after-backslash", "nul-stringified", "high-surrogate", "low-surrogate-key",
         "escaped-high-before-low-surrogate", "cycle"],
)
async def test_unstorable_result_completes_as_failure(completion, value, problem, sync):
    consumer, session, wire, notification = completion
    execution_id = str(uuid4())

    await consumer._handle_result(
        {"execution_id": execution_id, "success": True, "result": value, "sync": sync}
    )

    session.execute.assert_awaited_once()
    session.commit.assert_awaited_once()
    written = _written(session)
    assert written["status"] == ExecutionStatus.FAILED.value
    assert "result" not in written
    error = written["error_message"]
    assert problem in error
    assert "private" not in error
    notification.assert_awaited_once_with(
        execution_id, "Failed", {"error": error, "errorType": "SerializationError"}
    )
    if sync:
        wire.rpush.assert_awaited_once()
        reply = json.loads(wire.rpush.await_args.args[1])
        assert reply == {
            "status": "Failed", "result": None, "error": error,
            "error_type": "SerializationError", "duration_ms": 0,
        }
    else:
        wire.rpush.assert_not_awaited()


@pytest.mark.parametrize(
    ("field", "subject"),
    [("variables", "Captured workflow variables"), ("execution_context", "Workflow execution context")],
)
@pytest.mark.parametrize("through_child_pipe", [False, True])
async def test_unstorable_completion_metadata_completes_as_failure(completion, field, subject, through_child_pipe):
    consumer, session, wire, _notification = completion
    execution_id = str(uuid4())

    result = {
        "execution_id": execution_id,
        "success": True,
        "result": "valid",
        "sync": True,
        field: {"nested": [NulResult()]},
    }
    if through_child_pipe:
        read_end, write_end = Pipe(duplex=False)
        with read_end, write_end:
            assert not _send_child_result(write_end, result)
            result = _RecvQueue(read_end).get(timeout=1)
        result.update(execution_id=execution_id, sync=True)
    await consumer._handle_result(result)

    session.commit.assert_awaited_once()
    written = _written(session)
    assert written["status"] == "Failed"
    assert field not in written
    reply = json.loads(wire.rpush.await_args.args[1])
    assert reply["error_type"] == "SerializationError"
    assert reply["error"] == f"SerializationError: {subject} contains a NUL character."


@pytest.mark.parametrize("through_child_pipe", [False, True])
async def test_result_is_stringified_once_for_storage_and_delivery(completion, through_child_pipe):
    class ChangingResult:
        calls = 0

        def __str__(self):
            self.calls += 1
            return "<first>" if self.calls == 1 else "later\x00"

    consumer, session, wire, notification = completion
    execution_id = str(uuid4())
    value = ChangingResult()
    result = {"execution_id": execution_id, "success": True, "result": value, "sync": True}
    if through_child_pipe:
        read_end, write_end = Pipe(duplex=False)
        with read_end, write_end:
            assert _send_child_result(write_end, result)
            result = _RecvQueue(read_end).get(timeout=1)
    await consumer._handle_result(result)

    assert value.calls == 1
    written = _written(session)
    assert written["status"] == "Success"
    assert written["result"] == "<first>"
    assert written["result_type"] == "json"
    assert json.loads(wire.rpush.await_args.args[1])["result"] == "<first>"
    notification.assert_awaited_once_with(
        execution_id, "Success", {"duration_ms": 0, "result": "<first>"}
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [(r"\u0000", r"\u0000"), ("\ud83d\ude00", "😀")],
    ids=["literal-nul-escape", "surrogate-pair"],
)
async def test_storable_unicode_result_completes_successfully(completion, value, expected):
    consumer, session, wire, notification = completion
    execution_id = str(uuid4())

    await consumer._handle_result(
        {"execution_id": execution_id, "success": True, "result": value, "sync": True}
    )

    session.commit.assert_awaited_once()
    written = _written(session)
    assert written["status"] == "Success"
    assert written["result"] == expected
    assert json.loads(wire.rpush.await_args.args[1])["result"] == expected
    notification.assert_awaited_once_with(
        execution_id, "Success", {"duration_ms": 0, "result": expected}
    )


async def test_a_large_result_is_encoded_once_and_never_decoded(completion, monkeypatch):
    consumer, session, wire, _notification = completion
    counted = SimpleNamespace(dumps=Mock(wraps=json.dumps), loads=Mock(wraps=json.loads))
    monkeypatch.setattr(workflow_result, "json", counted)
    value = {"rows": ["é" * 100] * 2_000}

    await consumer._handle_result({"execution_id": str(uuid4()), "success": True, "result": value, "sync": True})

    assert [call.args[0] for call in counted.dumps.call_args_list] == [value]
    counted.loads.assert_not_called()
    assert _written(session)["result"] == value
    assert json.loads(wire.rpush.await_args.args[1])["result"] == value


@pytest.mark.parametrize("success", [True, False])
async def test_completion_can_be_replayed_after_its_owner_fence_refuses_the_write(
    completion, monkeypatch, success
):
    consumer, session, wire, notification = completion
    # The first completion saw an expired lease. A renewal visible to the
    # subsequent ACK check must not turn a refused write into a successful delivery.
    monkeypatch.setattr(
        "src.worker.remote.fencing.fence_remote_owner",
        AsyncMock(side_effect=[False, True]),
    )
    result = {"execution_id": str(uuid4()), "success": success, "result": "saved", "sync": True}

    with pytest.raises(ConnectionError, match="lost before writing the workflow result"):
        await consumer._handle_result(result)

    session.commit.assert_not_awaited()
    wire.rpush.assert_not_awaited()
    notification.assert_not_awaited()

    await consumer._handle_result(result)

    session.commit.assert_awaited_once()
    wire.rpush.assert_awaited_once()
