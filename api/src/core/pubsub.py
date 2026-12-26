"""
WebSocket PubSub Infrastructure

Provides real-time updates for:
- Execution status changes
- Log streaming
- System notifications

Uses Redis pub/sub for scalability across multiple API instances.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

if TYPE_CHECKING:
    from fastapi import WebSocket

    from src.core.workflow_result import EncodedWorkflowResult
    from src.models.contracts.agents import ChatStreamChunk
    from src.models.orm.agent_runs import AgentRun
    from src.services.execution.queue_tracker import QueuePositionRefresher

from src.config import get_settings
from src.core.cache.keys import (
    chat_run_events_stream_key,
    chat_run_events_version_key,
)
from src.core.cache.redis_client import get_redis
from src.core.log_safety import log_safe
from src.core.redis_reconnect import ResilientPubSubListener

logger = logging.getLogger(__name__)


# Reader preparation only. Keep publishers on the bare wire format so old
# replicas remain compatible during direct upgrades and rollback. Enabling
# envelope writers requires a separately verified rollout.
ENVELOPE_VERSION = 1


def _unwrap_envelope(data: Any) -> tuple[Any, str | None]:
    """Split (payload, origin). Pre-envelope messages return (data, None).

    All three keys are required: an application payload that happens to
    contain a "payload" key must never be mistaken for an envelope.
    """
    if (
        isinstance(data, dict)
        and data.get("v") == ENVELOPE_VERSION
        and isinstance(data.get("origin"), str)
        and "payload" in data
    ):
        return data["payload"], data["origin"]
    return data, None


def service_channel_for_log(channel: str, data: Any) -> str | None:
    """Service-wide channel for an attempt-scoped log pubsub message.

    Children publish to ``service-logs:{attempt_id}``; the Services UI
    subscribes per service (``service:{service_id}``), so the API fans
    each line out to its service channel. Returns None for anything that
    is not a service log line (no bridge, no re-publish).
    """
    if not channel.startswith("service-logs:"):
        return None
    if not isinstance(data, dict):
        return None
    service_id = data.get("service_id")
    if not service_id:
        return None
    return f"service:{service_id}"


_PUBLISH_CHAT_RUN_EVENT_SCRIPT = """
local sequence = redis.call('INCR', KEYS[2])
local envelope = cjson.decode(ARGV[1])
envelope['sequence'] = sequence
local encoded = cjson.encode(envelope)
redis.call(
    'XADD', KEYS[1], 'MAXLEN', '~', ARGV[2], '*',
    'event', encoded,
    'sequence', tostring(sequence),
    'kind', ARGV[3],
    'status', ARGV[4],
    'occurred_at', ARGV[5]
)
redis.call('EXPIRE', KEYS[1], ARGV[6])
redis.call('EXPIRE', KEYS[2], ARGV[6])
redis.call('PUBLISH', ARGV[7], encoded)
return encoded
"""


@dataclass
class ConnectionManager:
    """
    Manages WebSocket connections and Redis pub/sub subscriptions.

    Channels:
    - execution:{execution_id} - Execution status updates and logs
    - user:{user_id} - User-specific notifications
    - system - System-wide broadcasts
    """

    # Active WebSocket connections per channel
    connections: dict[str, set[WebSocket]] = field(default_factory=dict)
    # Resilient pub/sub listener for receiving messages
    _pubsub_listener: ResilientPubSubListener | None = None
    _queue_refresher: QueuePositionRefresher | None = field(default=None, init=False)

    def request_queue_position_refresh(self, *, announce: bool = False) -> None:
        """Coalesce advisory queue work outside admission and delivery paths."""
        if not announce and not any(
            sockets for channel, sockets in self.connections.items()
            if channel.startswith("execution:")
        ):
            return
        if self._queue_refresher is None:
            from src.services.execution.queue_tracker import QueuePositionRefresher

            self._queue_refresher = QueuePositionRefresher(self)
        self._queue_refresher.request(announce=announce)

    async def connect(self, websocket: WebSocket, channels: list[str]) -> None:
        """
        Accept WebSocket connection and subscribe to channels.

        Args:
            websocket: FastAPI WebSocket connection
            channels: List of channels to subscribe to
        """
        if getattr(websocket, "_delivery_dispatcher", None) is None:
            raise RuntimeError("WebSocket connection lacks delivery authorization")
        await websocket.accept()

        # Ensure Redis listener is running for cross-container messages
        # This fixes a race condition where the scheduler publishes progress
        # before the API's Redis listener is started
        if not self._pubsub_listener or not self._pubsub_listener.is_healthy():
            await self._init_redis()

        for channel in channels:
            if channel not in self.connections:
                self.connections[channel] = set()
            self.connections[channel].add(websocket)
            logger.debug(f"WebSocket connected to channel: {log_safe(channel)}")
        self.request_queue_position_refresh()

    def disconnect(self, websocket: WebSocket) -> None:
        """Remove WebSocket from all channels."""
        for channel, sockets in list(self.connections.items()):
            sockets.discard(websocket)
            if not sockets:
                del self.connections[channel]
        logger.debug("WebSocket disconnected")

    async def broadcast(self, channel: str, message: dict[str, Any]) -> None:
        """
        Broadcast message to all connections on a channel.
        Publishes to Redis for cross-instance delivery (including this instance).

        Args:
            channel: Channel name
            message: Message payload
        """
        await self.broadcast_to([channel], message)

    async def broadcast_to(self, channels: list[str], message: dict[str, Any]) -> None:
        """``broadcast`` one message on several channels, in one Redis round trip."""
        # Publish to Redis - the Redis listener will deliver to local connections
        # This avoids double-delivery (once here, once from Redis listener)
        published = await self._publish_to_redis(channels, message)

        # Only send locally if Redis is unavailable (fallback mode)
        if not published:
            for channel in channels:
                await self._send_local(channel, message)

    async def _bridge_service_log(self, channel: str, data: Any) -> None:
        """Fan one attempt-scoped log line out to its service channel.

        Delivered locally only: EVERY API instance pattern-receives the
        original pubsub message, so each instance serves its own
        subscribers exactly once with no extra Redis hop. (Re-publishing
        here would duplicate every line once per API instance.) A
        different channel name means bridged lines never re-bridge.
        """
        service_channel = service_channel_for_log(channel, data)
        if service_channel is not None:
            await self._send_local(service_channel, data)

    async def _send_local(self, channel: str, message: dict[str, Any]) -> None:
        """Send message to local WebSocket connections.

        For policy-filtered channels (`table:` and `files:`), the connection
        MUST have a per-message dispatcher attached by the websocket router.
        The dispatcher receives the raw message and decides what, if anything,
        to deliver to the client.
        """
        if channel not in self.connections:
            return

        dead_connections = set()
        for websocket in tuple(self.connections[channel]):
            try:
                dispatcher = getattr(websocket, "_delivery_dispatcher", None)
                if dispatcher is None:
                    raise RuntimeError("WebSocket connection lacks delivery authorization")
                await dispatcher(channel, message)
            except Exception:
                dead_connections.add(websocket)

        # Clean up dead connections
        for ws in dead_connections:
            self.disconnect(ws)

    async def _publish_to_redis(self, channels: list[str], message: dict[str, Any]) -> bool:
        """
        Publish message to Redis pub/sub on each channel.

        Returns:
            bool: True if successfully published, False otherwise
        """
        try:
            async with get_redis() as r:
                # Keep the existing wire contract until all readers can unwrap.
                payload = json.dumps(message)
                pipeline = r.pipeline(transaction=False)
                for channel in channels:
                    pipeline.publish(f"bifrost:{channel}", payload)
                await pipeline.execute()
            return True
        except Exception as e:
            logger.warning(f"Failed to publish to Redis: {e}")
            return False

    async def _init_redis(self) -> None:
        """Initialize the Redis listener."""
        settings = get_settings()
        try:
            if self._pubsub_listener:
                await self._pubsub_listener.stop()

            # Create resilient listener for receiving messages
            async def on_message(channel: str, data: dict) -> None:
                # Strip "bifrost:" prefix from channel
                local_channel = channel.replace("bifrost:", "")
                # Read envelopes without changing delivery semantics. Origin
                # suppression and local-first delivery are separate work.
                payload, _origin = _unwrap_envelope(data)
                if local_channel == "queue:positions":
                    self.request_queue_position_refresh()
                    return
                await self._send_local(local_channel, payload)
                await self._bridge_service_log(local_channel, payload)

            from src.services.work_dispatch import POOL_WAKE_CHANNEL

            self._pubsub_listener = ResilientPubSubListener(
                redis_url=settings.redis_url,
                patterns=["bifrost:*"],
                # Executor wake-ups are bare family names for the workers, not
                # WebSocket frames; decoding them would only log a warning.
                ignored_channels=frozenset({POOL_WAKE_CHANNEL}),
                on_message=on_message,
            )
            await self._pubsub_listener.start()
            logger.info("Redis pub/sub initialized (with auto-reconnect)")
        except Exception as e:
            logger.warning(f"Failed to connect to Redis: {e}")
            self._pubsub_listener = None

    async def close(self) -> None:
        """Clean up connections."""
        if self._pubsub_listener:
            await self._pubsub_listener.stop()
        if self._queue_refresher:
            await self._queue_refresher.close()
            self._queue_refresher = None


# Global connection manager instance
manager = ConnectionManager()


# Convenience functions for common pubsub operations

# Results up to this size ride on the terminal `execution_update` frame so a
# subscriber can settle without a follow-up GET. Larger results are omitted
# (the frame has no `result` key) and are read from the execution endpoint.
INLINE_EXECUTION_RESULT_MAX_BYTES = 64 * 1024


def inline_execution_result(result: EncodedWorkflowResult | None) -> dict[str, Any]:
    """Include a small result in the terminal frame in its persisted form."""
    if result is None:
        return {"result": None}
    # The encoder escapes non-ASCII characters, so length is the byte count.
    if len(result.json_text) > INLINE_EXECUTION_RESULT_MAX_BYTES:
        return {}
    return {"result": result.value}


async def publish_execution_update(
    execution_id: str | UUID,
    status: str,
    data: dict[str, Any] | None = None
) -> None:
    """
    Publish execution status update.

    Args:
        execution_id: Execution ID
        status: New status (Pending, Running, Success, Failed, etc.)
        data: Additional data (result, error, logs, etc.)
    """
    message = {
        "type": "execution_update",
        "executionId": str(execution_id),
        "status": status,
        **(data or {})
    }
    await manager.broadcast(f"execution:{execution_id}", message)


async def publish_execution_log(
    execution_id: str | UUID,
    level: str,
    message: str,
    data: dict[str, Any] | None = None
) -> None:
    """
    Publish execution log entry (async version).

    Args:
        execution_id: Execution ID
        level: Log level (debug, info, warning, error)
        message: Log message
        data: Additional log data
    """
    log_entry = {
        "type": "execution_log",
        "executionId": str(execution_id),
        "level": level,
        "message": message,
        "data": data
    }
    await manager.broadcast(f"execution:{execution_id}", log_entry)


async def publish_history_update(
    execution_id: str | UUID,
    status: str,
    executed_by: str | UUID | None,
    executed_by_name: str,
    workflow_name: str,
    org_id: str | UUID | None = None,
    started_at: Any = None,
    completed_at: Any = None,
    duration_ms: int | None = None,
) -> None:
    """
    Publish execution update to history channels.

    Broadcasts to:
    - history:user:{executed_by} - for the user who ran the execution
    - history:GLOBAL - for platform admins watching all executions

    Args:
        execution_id: Execution ID
        status: Execution status (Pending, Running, Success, Failed, etc.)
        executed_by: User ID who ran the execution
        executed_by_name: Display name of the user
        workflow_name: Name of the workflow
        org_id: Organization ID (if org-scoped)
        started_at: When the execution started
        completed_at: When the execution completed
        duration_ms: Execution duration in milliseconds
    """

    message = {
        "type": "history_update",
        "execution_id": str(execution_id),
        "workflow_name": workflow_name,
        "status": status,
        "executed_by": str(executed_by),
        "executed_by_name": executed_by_name,
        "org_id": str(org_id) if org_id else None,
        "started_at": started_at.isoformat() if isinstance(started_at, datetime) else started_at,
        "completed_at": completed_at.isoformat() if isinstance(completed_at, datetime) else completed_at,
        "duration_ms": duration_ms,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    # Always publish to user's channel and global admin channel
    await manager.broadcast_to([f"history:user:{executed_by}", "history:GLOBAL"], message)


# =============================================================================
# Agent Run Pub/Sub
# =============================================================================


async def publish_agent_run_update(
    run: "AgentRun",
    agent_name: str,
) -> None:
    """
    Publish agent run status update.

    Broadcasts to:
    - agent-run:{run_id} - for the detail page
    - agent-runs - for the list page
    """
    message = {
        "type": "agent_run_update",
        "run_id": str(run.id),
        "agent_id": str(run.agent_id) if run.agent_id else None,
        "agent_name": agent_name,
        "status": run.status,
        "trigger_type": run.trigger_type,
        "iterations_used": run.iterations_used or 0,
        "tokens_used": run.tokens_used or 0,
        "duration_ms": run.duration_ms,
        "error": run.error,
        "org_id": str(run.org_id) if run.org_id else None,
        "started_at": run.started_at.isoformat() if isinstance(run.started_at, datetime) else run.started_at,
        "completed_at": run.completed_at.isoformat() if isinstance(run.completed_at, datetime) else run.completed_at,
        "summary_status": getattr(run, "summary_status", None),
        "summary_error": getattr(run, "summary_error", None),
        "asked": getattr(run, "asked", None),
        "did": getattr(run, "did", None),
        "confidence": float(run.confidence) if run.confidence is not None else None,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await manager.broadcast(f"agent-run:{run.id}", message)
    await manager.broadcast("agent-runs", message)


async def publish_summary_backfill_update(
    job_id: str | UUID,
    payload: dict[str, Any],
) -> None:
    """Broadcast a summary backfill job progress update.

    Broadcasts to ``summary-backfill:{job_id}``. Platform admins only
    (enforced in the websocket router's channel whitelist).
    """
    message = {
        "type": "summary_backfill_update",
        "job_id": str(job_id),
        **payload,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await manager.broadcast(f"summary-backfill:{job_id}", message)


async def publish_agent_run_step(
    run_id: str | UUID,
    step: dict[str, Any],
) -> None:
    """
    Publish a new agent run step (for live detail page updates).

    Broadcasts to agent-run:{run_id} channel.
    """
    message = {
        "type": "agent_run_step",
        "run_id": str(run_id),
        "step": step,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await manager.broadcast(f"agent-run:{run_id}", message)


def serialize_chat_stream_chunk(chunk: ChatStreamChunk) -> dict[str, Any]:
    """Serialize a sparse chunk without altering nested contract payloads."""
    payload = chunk.model_dump(mode="json")
    return {
        field: value
        for field, value in payload.items()
        if value is not None or field in chunk.model_fields_set
    }


async def publish_chat_run_event(
    conversation_id: str | UUID,
    run_id: str | UUID,
    kind: str,
    status: str,
    payload: ChatStreamChunk,
) -> dict[str, Any]:
    """Publish a versioned, replayable chat run event."""
    from uuid import uuid4

    from src.services.chat_errors import public_chat_error_message

    event_id = uuid4()
    occurred_at = datetime.now(timezone.utc)
    conversation_id_str = str(conversation_id)
    run_id_str = str(run_id)
    chunk = payload
    if chunk.type == "error":
        chunk = chunk.model_copy(
            update={"error": public_chat_error_message(chunk.run_status or status)}
        )
    envelope: dict[str, Any] = {
        "type": "chat_run_event",
        "protocol_version": 1,
        "event_id": str(event_id),
        "sequence": 0,
        "conversation_id": conversation_id_str,
        "run_id": run_id_str,
        "occurred_at": occurred_at.isoformat(),
        "kind": kind,
        "status": status,
        "payload": serialize_chat_stream_chunk(chunk),
    }

    stream_key = chat_run_events_stream_key(conversation_id_str)
    version_key = chat_run_events_version_key(conversation_id_str)

    async with get_redis() as redis:
        encoded = await redis.eval(  # type: ignore[misc]
            _PUBLISH_CHAT_RUN_EVENT_SCRIPT,
            2,
            stream_key,
            version_key,
            json.dumps(envelope),
            "20000",
            kind,
            status,
            occurred_at.isoformat(),
            "86400",
            f"bifrost:chat:{conversation_id_str}",
        )

    if isinstance(encoded, bytes):
        encoded = encoded.decode()
    return json.loads(encoded)


async def replay_chat_run_events(
    conversation_id: str | UUID,
    *,
    after_sequence: int | None = None,
    limit: int = 200,
) -> list[dict[str, Any]]:
    """Replay retained chat run events from the Redis stream."""
    from src.services.chat_errors import public_chat_error_message

    conversation_id_str = str(conversation_id)
    stream_key = chat_run_events_stream_key(conversation_id_str)
    events: list[dict[str, Any]] = []
    async with get_redis() as redis:
        entries = await redis.xrange(stream_key, min="-", max="+")
    for _entry_id, data in entries:
        raw = data.get("event")
        if not raw:
            continue
        event = json.loads(raw)
        payload = event.get("payload")
        if isinstance(payload, dict) and payload.get("type") == "error":
            event["payload"] = {
                **payload,
                "error": public_chat_error_message(
                    payload.get("run_status") or event.get("status")
                ),
            }
        sequence = int(event.get("sequence") or data.get("sequence") or 0)
        if after_sequence is not None and sequence <= after_sequence:
            continue
        events.append(event)
    events.sort(key=lambda item: int(item.get("sequence") or 0))
    if len(events) > limit:
        events = events[-limit:]
    return events


async def publish_user_notification(
    user_id: str | UUID,
    notification_type: str,
    title: str,
    message: str,
    data: dict[str, Any] | None = None
) -> None:
    """
    Publish user notification.

    Args:
        user_id: User ID
        notification_type: Type (info, success, warning, error)
        title: Notification title
        message: Notification message
        data: Additional data
    """
    notification = {
        "type": "notification",
        "notificationType": notification_type,
        "title": title,
        "message": message,
        **(data or {})
    }
    await manager.broadcast(f"user:{user_id}", notification)


# =============================================================================
# App Builder Pub/Sub
# =============================================================================
# These functions enable real-time updates for App Builder applications.
# - Draft mode viewers see changes instantly when MCP/editor makes modifications
# - Published app users see a "New Version Available" indicator when republished


async def publish_app_draft_update(
    app_id: str,
    user_id: str,
    user_name: str,
    entity_type: str,  # 'page' | 'component' | 'app'
    entity_id: str,
    page_id: str | None = None,
) -> None:
    """
    Broadcast draft changes to app:draft:{app_id} channel.

    Notifies draft mode viewers when pages, components, or app settings
    are modified by MCP tools or the visual editor.

    Args:
        app_id: Application ID
        user_id: User who made the change
        user_name: Display name of the user
        entity_type: Type of entity changed ('page', 'component', 'app')
        entity_id: ID of the changed entity
        page_id: Page ID (for component changes)
    """

    channel = f"app:draft:{app_id}"
    message = {
        "type": "app_draft_update",
        "appId": app_id,
        "entityType": entity_type,
        "entityId": entity_id,
        "pageId": page_id,
        "userId": user_id,
        "userName": user_name,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await manager.broadcast(channel, message)


async def publish_app_code_file_update(
    app_id: str,
    user_id: str,
    user_name: str,
    path: str,
    source: str | None = None,
    compiled: str | None = None,
    action: str = "update",  # 'create', 'update', 'delete'
    bundle: dict | None = None,
    error: dict | None = None,
) -> None:
    """
    Broadcast code file changes with full content to app:draft:{app_id} channel.

    This specialized function includes the file content, enabling
    real-time preview updates without additional API calls.

    Args:
        app_id: Application ID
        user_id: User who made the change
        user_name: Display name of the user
        path: File path (e.g., 'pages/index', 'components/Button')
        source: Source code content (None for delete)
        compiled: Compiled JS content (None for delete or if not compiled)
        action: Type of change ('create', 'update', 'delete')
        bundle: Bundle manifest info after a successful rebuild.
            Shape: {"entry": str, "css": str | None, "duration_ms": int}.
            Clients use this as a signal to reload the bundle entry.
        error: Bundle build failure info.
            Shape: {"messages": [{"text", "file", "line", "column"}]}.
            Clients show this as a banner over the last-good bundle.
    """

    channel = f"app:draft:{app_id}"
    message = {
        "type": "app_code_file_update",
        "appId": app_id,
        "action": action,
        "path": path,
        "source": source,
        "compiled": compiled,
        "bundle": bundle,
        "error": error,
        "userId": user_id,
        "userName": user_name,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await manager.broadcast(channel, message)


async def publish_app_published(
    app_id: str,
    user_id: str,
    user_name: str,
    new_version_id: str,
) -> None:
    """
    Broadcast publish event to app:live:{app_id} channel.

    Notifies live app viewers that a new version has been published,
    allowing them to see a "New Version Available" indicator.

    Args:
        app_id: Application ID
        user_id: User who published the app
        user_name: Display name of the user
        new_version_id: ID of the newly published version
    """

    channel = f"app:live:{app_id}"
    message = {
        "type": "app_published",
        "appId": app_id,
        "newVersionId": new_version_id,
        "userId": user_id,
        "userName": user_name,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await manager.broadcast(channel, message)


# =============================================================================
# Worker Monitoring Pub/Sub
# =============================================================================
# These functions enable real-time monitoring of worker processes.
# - Heartbeats: Periodic updates with process state, memory, executions
# - Events: Lifecycle events (online, offline, state changes)


async def publish_worker_heartbeat(heartbeat: dict[str, Any]) -> None:
    """
    Publish worker heartbeat to platform_workers channel and store in Redis.

    Contains detailed state about worker processes and their executions.
    Published every heartbeat interval (default 10s).

    The heartbeat is both:
    1. Broadcast to WebSocket subscribers for real-time updates
    2. Stored in Redis for API queries (with TTL)

    Args:
        heartbeat: Dict with worker_id, timestamp, processes, queue info
    """
    # Broadcast to WebSocket subscribers
    await manager.broadcast("platform_workers", heartbeat)

    # Store in Redis for API queries
    worker_id = heartbeat.get("worker_id")
    if worker_id:
        try:
            from src.core.redis_client import get_redis_client

            redis_client = get_redis_client()
            heartbeat_key = f"bifrost:pool:{worker_id}:heartbeat"
            # Store with TTL slightly longer than heartbeat interval
            await redis_client.setex(heartbeat_key, 60, json.dumps(heartbeat))
        except Exception as e:
            logger.warning(f"Failed to store heartbeat in Redis: {e}")


async def publish_worker_event(event: dict[str, Any]) -> None:
    """
    Publish worker lifecycle event to platform_workers channel.

    Events include:
    - worker_online: Worker registered and ready
    - worker_offline: Worker shutting down gracefully
    - process_state_changed: Worker process state changed
    - execution_stuck: Execution marked as stuck

    Args:
        event: Dict with type, worker_id, and event-specific data
    """
    await manager.broadcast("platform_workers", event)


async def publish_pool_config_changed(
    worker_id: str,
    old_min: int,
    old_max: int,
    new_min: int,
    new_max: int,
) -> None:
    """
    Publish pool configuration change event to platform_workers channel.

    Sent when min/max workers are updated via API or command.

    Args:
        worker_id: Worker/pool ID that was reconfigured
        old_min: Previous minimum workers
        old_max: Previous maximum workers
        new_min: New minimum workers
        new_max: New maximum workers
    """

    message = {
        "type": "pool_config_changed",
        "worker_id": worker_id,
        "old_min": old_min,
        "old_max": old_max,
        "new_min": new_min,
        "new_max": new_max,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await manager.broadcast("platform_workers", message)


async def publish_pool_scaling(
    worker_id: str,
    action: str,
    processes_affected: int,
) -> None:
    """
    Publish pool scaling event to platform_workers channel.

    Sent when the pool scales up or down, or when processes are recycled.

    Args:
        worker_id: Worker/pool ID that is scaling
        action: Scaling action ('scale_up', 'scale_down', 'recycle_all')
        processes_affected: Number of processes affected by this action
    """

    message = {
        "type": "pool_scaling",
        "worker_id": worker_id,
        "action": action,
        "processes_affected": processes_affected,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await manager.broadcast("platform_workers", message)


async def publish_pool_progress(
    worker_id: str,
    action: str,
    current: int,
    total: int,
    message: str,
) -> None:
    """
    Publish real-time pool operation progress to platform_workers channel.

    Provides granular progress updates during pool operations like:
    - Scaling up: "Spawning process 3 of 4..."
    - Scaling down: "Terminating process 2 of 3..."
    - Recycling: "Recycling process 1 of 5..."

    Args:
        worker_id: Worker/pool ID performing the operation
        action: Operation type ('scale_up', 'scale_down', 'recycle_all')
        current: Current process number (1-indexed)
        total: Total processes to be affected
        message: Human-readable progress message
    """

    payload = {
        "type": "pool_progress",
        "worker_id": worker_id,
        "action": action,
        "current": current,
        "total": total,
        "message": message,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    await manager.broadcast("platform_workers", payload)


# =============================================================================
# File Activity Broadcast (CLI push/watch awareness)
# =============================================================================


async def publish_file_activity(
    user_id: str,
    user_name: str,
    activity_type: str,  # "file_push" | "file_delete" | "watch_start" | "watch_stop"
    prefix: str = "",
    file_count: int = 0,
    is_watch: bool = False,
    paths: list[str] | None = None,
    session_id: str | None = None,
) -> None:
    """Broadcast file activity to admin-only file-activity channel."""
    payload: dict = {
        "type": activity_type,
        "user_id": user_id,
        "user_name": user_name,
        "prefix": prefix,
        "file_count": file_count,
        "is_watch": is_watch,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if paths is not None:
        payload["paths"] = paths
    if session_id is not None:
        payload["session_id"] = session_id
    await manager.broadcast("file-activity", payload)


# =============================================================================
# Table Pub/Sub
# =============================================================================


class _Publisher:
    """Thin publish helper that delegates to the global ConnectionManager.

    Exists so callers (and tests) have a stable seam — `pubsub.publisher.publish`
    — for emitting channel messages, independent of the concrete transport.
    """

    async def publish(self, channel: str, payload: dict[str, Any]) -> None:
        await manager.broadcast(channel, payload)


publisher = _Publisher()


async def publish_document_change(
    table_id: str,
    action: Literal["insert", "update", "delete"],
    old_row: dict | None,
    new_row: dict | None,
) -> None:
    """Emit a document-change event with both pre/post row states.

    Subscribers compare old_row and new_row visibility to compute the
    four-way (still-visible / became-visible / no-longer-visible / still-hidden)
    fanout decision.
    """
    payload = {
        "type": "document_change",
        "table_id": table_id,
        "action": action,
        "old_row": old_row,
        "new_row": new_row,
    }
    channel = f"table:{table_id}"
    await publisher.publish(channel, payload=payload)


async def publish_policy_changed(table_id: str) -> None:
    """Notify subscribers that the table's policies were edited.

    The websocket layer re-runs subscription authorization on each message
    of this type and may emit subscription_revoked.
    """
    channel = f"table:{table_id}"
    await publisher.publish(channel, payload={"type": "policy_changed", "table_id": table_id})


async def publish_table_invalidated(table_id: str) -> None:
    """Notify subscribers to reload table-backed views after a batch mutation."""
    channel = f"table:{table_id}"
    await publisher.publish(
        channel,
        payload={"type": "table_invalidated", "table_id": table_id},
    )


# =============================================================================
# File Pub/Sub
# =============================================================================


def _file_channel(location: str, scope: str | None) -> str:
    # Normalize: None and the storage string "global" both map to "GLOBAL" so
    # workspace publish callers (which carry effective_scope="global" from
    # _storage_scope(None)) land on the same channel as workspace WebSocket
    # subscribers (which pass scope=None from _file_org_and_scope's workspace arm).
    scope_segment = scope if (scope and scope != "global") else "GLOBAL"
    return f"files:{location}:{scope_segment}"


async def publish_file_change(
    *,
    location: str,
    scope: str | None,
    path: str,
    action: Literal["write", "delete", "upload"],
) -> None:
    """Emit a policy-filtered file-change event for SDK file browsers."""
    payload = {
        "type": "file_change",
        "location": location,
        "scope": scope,
        "path": path,
        "action": action,
    }
    await publisher.publish(_file_channel(location, scope), payload=payload)


async def publish_file_policy_changed(
    *,
    location: str,
    scope: str | None,
    path: str,
) -> None:
    """Notify file subscribers that a policy prefix changed."""
    payload = {
        "type": "file_policy_changed",
        "location": location,
        "scope": scope,
        "path": path,
    }
    await publisher.publish(_file_channel(location, scope), payload=payload)
