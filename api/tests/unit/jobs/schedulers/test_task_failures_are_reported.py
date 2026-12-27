"""A scheduled task that fails must raise, or its run is recorded as completed."""
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.jobs.schedulers import (
    event_cleanup,
    execution_cleanup,
    knowledge_storage_refresh,
    metrics_refresh,
    worker_metrics_cleanup,
    worker_metrics_sampling,
)


@pytest.mark.parametrize(
    ("module", "dependency", "task"),
    [
        (event_cleanup, "get_db_context", event_cleanup.cleanup_stuck_events),
        (execution_cleanup, "get_session_factory", execution_cleanup.cleanup_stuck_executions),
        (knowledge_storage_refresh, "get_session_factory", knowledge_storage_refresh.refresh_knowledge_storage_daily),
        (metrics_refresh, "get_session_factory", metrics_refresh.refresh_metrics_snapshot),
        (worker_metrics_cleanup, "get_session_factory", worker_metrics_cleanup.cleanup_old_worker_metrics),
        (worker_metrics_sampling, "get_redis_client", worker_metrics_sampling.sample_worker_metrics),
    ],
)
async def test_a_failing_task_raises(monkeypatch, module, dependency, task) -> None:
    monkeypatch.setattr(module, dependency, MagicMock(side_effect=RuntimeError("database is down")))
    monkeypatch.setattr("bifrost._logging.recover_terminal_execution_logs", AsyncMock(return_value={}))

    with pytest.raises(RuntimeError, match="database is down"):
        await task()
