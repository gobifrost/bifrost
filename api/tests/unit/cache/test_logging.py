"""
Unit tests for the unified log streaming module.

Tests the Redis Stream-based logging that replaces the old sync Postgres approach.
"""

import json
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from bifrost import _logging
from bifrost._logging import (
    LogFlushReceipt,
    append_log_to_stream_async,
    publish_log_to_pubsub_async,
    acknowledge_staged_logs,
    read_logs_from_stream,
    recover_terminal_execution_logs,
    flush_logs_to_postgres,
)
from src.core.cache.keys import TTL_EXECUTION_LOGS


def _async_log_pipeline(redis: AsyncMock, entry_id: str) -> MagicMock:
    pipeline = MagicMock()
    pipeline.execute = AsyncMock(return_value=[entry_id, True])
    redis.pipeline = MagicMock()
    redis.pipeline.return_value.__aenter__.return_value = pipeline
    return pipeline


class TestAsyncLogFunctions:
    """Tests for async log functions."""

    @pytest.mark.asyncio
    async def test_append_log_to_stream_async_success(self):
        """Async version successfully appends to stream."""
        exec_id = str(uuid4())

        with patch("src.core.cache.get_redis") as mock_get_redis:
            mock_redis = AsyncMock()
            pipeline = _async_log_pipeline(mock_redis, "async-entry-id")
            mock_get_redis.return_value.__aenter__.return_value = mock_redis

            entry_id = await append_log_to_stream_async(
                execution_id=exec_id,
                level="INFO",
                message="Async log message",
            )

            assert entry_id == "async-entry-id"
            pipeline.execute.assert_awaited_once_with(raise_on_error=False)
            pipeline.expire.assert_called_once_with(
                f"bifrost:logs:{exec_id}", TTL_EXECUTION_LOGS
            )
            mock_redis.delete.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("metadata", "stored"), [({"key": "value"}, {"key": "value"}), (None, {})]
    )
    async def test_append_log_to_stream_async_normalizes_the_entry(self, metadata, stored):
        """UUIDs become strings, levels are uppercase and metadata is always JSON."""
        exec_id = uuid4()

        with patch("src.core.cache.get_redis") as mock_get_redis:
            mock_redis = AsyncMock()
            pipeline = _async_log_pipeline(mock_redis, "async-entry-id")
            mock_get_redis.return_value.__aenter__.return_value = mock_redis

            await append_log_to_stream_async(exec_id, "warning", "Low disk", metadata)

        stream_key, entry = pipeline.xadd.call_args.args
        assert stream_key == f"bifrost:logs:{exec_id}"
        assert entry["execution_id"] == str(exec_id)
        assert entry["level"] == "WARNING"
        assert entry["message"] == "Low disk"
        assert json.loads(entry["metadata"]) == stored

    @pytest.mark.asyncio
    async def test_publish_log_to_pubsub_async_sends_the_execution_log_message(self):
        """Live viewers receive the log on the execution's channel."""
        exec_id = str(uuid4())

        with patch("src.core.cache.get_redis") as mock_get_redis:
            mock_redis = AsyncMock()
            mock_get_redis.return_value.__aenter__.return_value = mock_redis

            await publish_log_to_pubsub_async(exec_id, "info", "Test message", {"key": "value"})

        channel, payload = mock_redis.publish.await_args.args
        message = json.loads(payload)
        assert channel == f"bifrost:execution:{exec_id}"
        timestamp = message.pop("timestamp")
        assert timestamp
        assert message == {
            "type": "execution_log",
            "executionId": exec_id,
            "level": "INFO",
            "message": "Test message",
            "metadata": {"key": "value"},
        }

    @pytest.mark.asyncio
    async def test_publish_log_to_pubsub_async_swallows_redis_errors(self):
        """A live-delivery failure must not fail the log write."""
        with patch("src.core.cache.get_redis") as mock_get_redis:
            mock_redis = AsyncMock()
            mock_redis.publish.side_effect = Exception("Publish failed")
            mock_get_redis.return_value.__aenter__.return_value = mock_redis

            await publish_log_to_pubsub_async("exec-123", "INFO", "Message")

        mock_redis.publish.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_append_log_to_stream_async_handles_error(self):
        """Async version returns None on error."""
        with patch("src.core.cache.get_redis") as mock_get_redis:
            mock_redis = AsyncMock()
            pipeline = _async_log_pipeline(mock_redis, "unused")
            pipeline.execute.side_effect = Exception("Async error")
            mock_get_redis.return_value.__aenter__.return_value = mock_redis

            entry_id = await append_log_to_stream_async(
                execution_id="exec-123",
                level="INFO",
                message="Message",
            )

            assert entry_id is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cleanup_result", [0, 1])
    @pytest.mark.parametrize(
        "expiry_result", [False, RuntimeError("expiry failed")]
    )
    async def test_append_log_to_stream_async_conditionally_deletes_unbounded_stream(
        self, cleanup_result, expiry_result
    ):
        """Async expiry recovery preserves bounded or concurrently repaired streams."""
        exec_id = "exec-123"

        with patch("src.core.cache.get_redis") as mock_get_redis:
            mock_redis = AsyncMock()
            mock_redis.eval.return_value = cleanup_result
            pipeline = _async_log_pipeline(mock_redis, "async-entry-id")
            pipeline.execute.return_value = ["async-entry-id", expiry_result]
            mock_get_redis.return_value.__aenter__.return_value = mock_redis

            entry_id = await append_log_to_stream_async(
                execution_id=exec_id,
                level="INFO",
                message="Message",
            )

            assert entry_id is None
            mock_redis.eval.assert_awaited_once_with(
                _logging._DELETE_UNBOUNDED_STREAM_SCRIPT,
                1,
                f"bifrost:logs:{exec_id}",
            )
            mock_redis.delete.assert_not_awaited()


class TestPersistenceBoundary:
    """Execution children must not acquire Redis or database persistence paths."""

    @pytest.mark.asyncio
    async def test_persistence_and_recovery_entrypoints_require_server_process(self):
        receipt = LogFlushReceipt(
            execution_id=str(uuid4()),
            stream_key="bifrost:logs:test",
            entry_ids=("1-0",),
        )
        with patch(
            "bifrost._logging._require_server_process",
            side_effect=RuntimeError("Direct log storage access is unavailable in execution children"),
        ):
            with pytest.raises(RuntimeError, match="execution children"):
                await acknowledge_staged_logs(receipt)
            with pytest.raises(RuntimeError, match="execution children"):
                await flush_logs_to_postgres(receipt.execution_id)
            with pytest.raises(RuntimeError, match="execution children"):
                await recover_terminal_execution_logs()

    @pytest.mark.asyncio
    async def test_read_logs_from_stream_success(self):
        """Successfully reads logs from stream."""
        exec_id = str(uuid4())

        with patch("src.core.cache.get_redis") as mock_get_redis:
            mock_redis = AsyncMock()
            mock_redis.xrange.return_value = [
                ("1234-0", {
                    "execution_id": exec_id,
                    "level": "INFO",
                    "message": "First log",
                    "metadata": "{}",
                    "timestamp": "2025-01-01T00:00:00",
                }),
                ("1234-1", {
                    "execution_id": exec_id,
                    "level": "ERROR",
                    "message": "Second log",
                    "metadata": '{"error": true}',
                    "timestamp": "2025-01-01T00:00:01",
                }),
            ]
            mock_get_redis.return_value.__aenter__.return_value = mock_redis

            logs = await read_logs_from_stream(exec_id)

            assert len(logs) == 2
            assert logs[0].id == "1234-0"
            assert logs[0].level == "INFO"
            assert logs[0].message == "First log"
            assert logs[1].level == "ERROR"
            assert logs[1].metadata == {"error": True}

    @pytest.mark.asyncio
    async def test_read_logs_from_stream_empty(self):
        """Returns empty list when no logs."""
        with patch("src.core.cache.get_redis") as mock_get_redis:
            mock_redis = AsyncMock()
            mock_redis.xrange.return_value = []
            mock_get_redis.return_value.__aenter__.return_value = mock_redis

            logs = await read_logs_from_stream("exec-123")

            assert logs == []


class TestFlushLogsToPostgres:
    """Tests for flush_logs_to_postgres function."""

    @pytest.mark.asyncio
    async def test_flush_logs_returns_zero_when_no_entries(self):
        """Returns 0 when stream is empty."""
        exec_id = str(uuid4())  # Use valid UUID

        with patch("src.core.cache.get_redis") as mock_get_redis:
            mock_redis = AsyncMock()
            mock_redis.xrange.return_value = []
            mock_get_redis.return_value.__aenter__.return_value = mock_redis

            count = await flush_logs_to_postgres(exec_id)

            assert count == 0

    @pytest.mark.asyncio
    async def test_flush_logs_persists_entries(self):
        """The owned wrapper commits before it acknowledges its receipt."""
        exec_id = str(uuid4())
        receipt = LogFlushReceipt(exec_id, f"bifrost:logs:{exec_id}", ("1234-0", "1234-1"))
        mock_db = MagicMock()
        mock_db.commit = AsyncMock()
        with (
            patch("src.core.database.get_session_factory") as mock_session_factory,
            patch("bifrost._logging.stage_logs_to_postgres", AsyncMock(return_value=receipt)),
            patch("bifrost._logging.acknowledge_staged_logs", new_callable=AsyncMock) as acknowledge,
        ):
            mock_session_factory.return_value.return_value.__aenter__.return_value = mock_db
            count = await flush_logs_to_postgres(exec_id)

        assert count == 2
        mock_db.commit.assert_awaited_once()
        acknowledge.assert_awaited_once_with(receipt)
