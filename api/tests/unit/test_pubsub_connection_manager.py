from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.core.pubsub import ConnectionManager, service_channel_for_log


@pytest.mark.asyncio
async def test_publish_to_redis_uses_per_call_connections():
    manager = ConnectionManager()
    clients = []

    def fake_get_redis():
        client = MagicMock()
        client.pipeline.return_value.execute = AsyncMock()
        clients.append(client)

        @asynccontextmanager
        async def context():
            yield client

        return context()

    with patch("src.core.pubsub.get_redis", side_effect=fake_get_redis):
        assert await manager._publish_to_redis(["execution:one"], {"type": "one"})
        assert await manager._publish_to_redis(["execution:two"], {"type": "two"})

    assert len(clients) == 2
    assert clients[0] is not clients[1]
    for client, channel in zip(clients, ("one", "two")):
        pipeline = client.pipeline.return_value
        pipeline.publish.assert_called_once_with(f"bifrost:execution:{channel}", f'{{"type": "{channel}"}}')
        pipeline.execute.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_a_history_update_reaches_both_channels_in_one_round_trip(monkeypatch):
    from src.core import pubsub

    client = MagicMock()
    pipeline = client.pipeline.return_value
    pipeline.execute = AsyncMock()

    @asynccontextmanager
    async def redis():
        yield client

    monkeypatch.setattr(pubsub, "get_redis", redis)
    await pubsub.publish_history_update(
        execution_id="run", status="Success", executed_by="user", executed_by_name="Dev", workflow_name="wf",
    )

    channels, payloads = zip(*(call.args for call in pipeline.publish.call_args_list))
    assert channels == ("bifrost:history:user:user", "bifrost:history:GLOBAL")
    assert payloads[0] == payloads[1]
    pipeline.execute.assert_awaited_once_with()


@pytest.mark.asyncio
async def test_a_message_is_delivered_locally_on_every_channel_without_redis(monkeypatch):
    from src.core import pubsub

    manager = ConnectionManager()
    monkeypatch.setattr(manager, "_send_local", local := AsyncMock())
    monkeypatch.setattr(pubsub, "get_redis", MagicMock(side_effect=ConnectionError("redis is down")))

    await manager.broadcast_to(["one", "two"], {"type": "update"})

    assert [call.args for call in local.await_args_list] == [
        ("one", {"type": "update"}), ("two", {"type": "update"}),
    ]


def test_service_channel_for_log_bridges_attempt_streams():
    service_id = str(uuid4())
    attempt_id = str(uuid4())
    assert (
        service_channel_for_log(
            f"service-logs:{attempt_id}",
            {
                "type": "service_log",
                "service_id": service_id,
                "attempt_id": attempt_id,
                "level": "INFO",
                "message": "hi",
            },
        )
        == f"service:{service_id}"
    )


def test_service_channel_for_log_ignores_everything_else():
    assert service_channel_for_log("execution:abc", {"type": "x"}) is None
    assert service_channel_for_log("service:abc", {"type": "x"}) is None
    assert (
        service_channel_for_log("service-logs:abc", {"type": "service_log"})
        is None
    )
    assert service_channel_for_log("service-logs:abc", None) is None
    assert service_channel_for_log("service-logs:abc", "junk") is None


@pytest.mark.asyncio
async def test_delivery_dispatcher_guards_each_message_before_send():
    manager = ConnectionManager()
    websocket = AsyncMock()
    websocket._delivery_dispatcher = AsyncMock()
    manager.connections["service:one"] = {websocket}

    await manager._send_local("service:one", {"type": "service_log"})

    websocket._delivery_dispatcher.assert_awaited_once_with(
        "service:one", {"type": "service_log"}
    )
    websocket.send_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_bridge_delivers_locally_without_republish():
    """One instance fans out to its own subscribers exactly once.

    Re-publishing the bridge (broadcast) would duplicate every line once
    per API instance; the original pubsub message already reaches every
    instance, so local delivery is sufficient and exact.
    """
    from unittest.mock import AsyncMock

    manager = ConnectionManager()
    manager._send_local = AsyncMock()  # type: ignore[method-assign]
    with patch.object(
        ConnectionManager, "broadcast", new=AsyncMock()
    ) as broadcast:
        await manager._bridge_service_log(
            "service-logs:att-1",
            {"type": "service_log", "service_id": "svc-1"},
        )
        manager._send_local.assert_awaited_once_with(
            "service:svc-1",
            {"type": "service_log", "service_id": "svc-1"},
        )
        broadcast.assert_not_called()

        await manager._bridge_service_log("execution:abc", {"type": "x"})
        assert manager._send_local.await_count == 1


@pytest.mark.asyncio
async def test_websocket_listener_skips_executor_wake_hints(caplog):
    """Executor wake-ups share the bifrost:* namespace but are not WebSocket frames."""
    import logging
    from types import SimpleNamespace

    from src.core.redis_reconnect import ResilientPubSubListener
    from src.services.work_dispatch import POOL_WAKE_CHANNEL

    manager = ConnectionManager()
    with (
        patch("src.core.pubsub.get_settings", return_value=SimpleNamespace(redis_url="redis://unused")),
        patch.object(ResilientPubSubListener, "start", AsyncMock()),
        patch.object(manager, "_send_local", AsyncMock()) as send_local,
        caplog.at_level(logging.WARNING),
    ):
        await manager._init_redis()
        assert manager._pubsub_listener is not None
        await manager._pubsub_listener._handle_message(
            {"type": "pmessage", "pattern": b"bifrost:*", "channel": POOL_WAKE_CHANNEL.encode(), "data": b"workflow"}
        )

    send_local.assert_not_called()
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
