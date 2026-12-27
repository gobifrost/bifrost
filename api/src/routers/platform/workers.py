"""
Platform Workers Router

API endpoints for managing process pools, viewing queue status, and handling
stuck executions. Each endpoint requires the matching global Platform permission.

The on-demand model uses ProcessPoolManager with one-shot workers, which
only ever report two states in their heartbeat:
- BUSY: Process currently executing its single workload
- KILLED: Process was terminated (pending removal)
"""

import json
import logging
from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import case
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import WorkerInstance, WorkerInstanceListQuery, WorkerInstancePage

from src.core.auth import CurrentActiveUser
from src.core.database import get_db
from src.core.db_deps import DbSession
from src.core.log_safety import log_safe
from src.models.contracts.platform import (
    PoolsListResponse,
    PoolSummary,
    QueueItem,
    QueueStatusResponse,
    RecycleAllRequest,
    RecycleAllResponse,
    WorkerMetricPoint,
    WorkerMetricsResponse,
)
from src.services.authorization.enforce import authorize_operation
from src.services.authorization.evaluator import GLOBAL
from src.services.worker_pool.inventory import (
    StaticWorkerDrainUnavailable,
    drain_static_worker,
    list_worker_instances,
)

logger = logging.getLogger(__name__)

WORKER_METRICS_OPERATION = "GET /api/platform/workers/metrics"
WORKER_INSTANCES_OPERATION = "GET /api/platform/workers/instances"
WORKER_DRAIN_OPERATION = "POST /api/platform/workers/{worker_id}/drain"
WORKERS_LIST_OPERATION = "GET /api/platform/workers"
WORKER_RECYCLE_ALL_OPERATION = "POST /api/platform/workers/{worker_id}/recycle-all"
PLATFORM_QUEUE_OPERATION = "GET /api/platform/queue"
_PLATFORM_OPERATION_BY_ROUTE = {
    WORKER_METRICS_OPERATION: WORKER_METRICS_OPERATION,
    WORKER_INSTANCES_OPERATION: WORKER_INSTANCES_OPERATION,
    WORKER_DRAIN_OPERATION: WORKER_DRAIN_OPERATION,
    WORKERS_LIST_OPERATION: WORKERS_LIST_OPERATION,
    WORKER_RECYCLE_ALL_OPERATION: WORKER_RECYCLE_ALL_OPERATION,
    PLATFORM_QUEUE_OPERATION: PLATFORM_QUEUE_OPERATION,
}


async def _authorize_platform_operation(
    request: Request,
    db: DbSession,
    user: CurrentActiveUser,
) -> None:
    operation = _PLATFORM_OPERATION_BY_ROUTE[
        f"{request.method} {request.scope['route'].path}"
    ]
    await authorize_operation(db, user, operation, GLOBAL)


router = APIRouter(
    prefix="/api/platform/workers",
    tags=["Platform Admin - Workers"],
    dependencies=[Depends(_authorize_platform_operation)],
)


_redis: aioredis.Redis | None = None


async def _get_redis() -> aioredis.Redis:
    """Get Redis client for worker data."""
    global _redis
    if _redis is None:
        from src.config import get_settings
        settings = get_settings()
        _redis = aioredis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=5.0,
        )
    return _redis


@router.get("/instances", response_model=WorkerInstancePage)
async def get_worker_instances(
    db: DbSession,
    query: Annotated[WorkerInstanceListQuery, Query()],
) -> WorkerInstancePage:
    """List active and retained terminal execution worker instances."""
    return await list_worker_instances(db, query)


@router.post("/{worker_id}/drain", response_model=WorkerInstance)
async def drain_worker_instance(
    worker_id: UUID,
    db: DbSession,
) -> WorkerInstance:
    """Request a graceful handoff for one remotely owned static worker."""
    try:
        worker = await drain_static_worker(db, worker_id)
    except StaticWorkerDrainUnavailable as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if worker is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Static worker not found")
    return worker


@router.get(
    "/metrics",
    response_model=WorkerMetricsResponse,
    summary="Get worker metrics time-series",
    description="Returns time-series memory data for the aggregate chart. "
    "Downsampled for longer ranges.",
)
async def get_worker_metrics(
    _user: CurrentActiveUser,
    db: AsyncSession = Depends(get_db, scope="function"),
    range: str = Query(
        default="1h",
        pattern=r"^(1h|6h|24h|7d)$",
        description="Time range: 1h, 6h, 24h, 7d",
    ),
) -> WorkerMetricsResponse:
    """Get worker metrics for the diagnostics memory chart."""
    from datetime import timedelta

    from sqlalchemy import func, select, text

    from src.models.orm.worker_metric import WorkerMetric

    # Parse range
    range_map = {
        "1h": timedelta(hours=1),
        "6h": timedelta(hours=6),
        "24h": timedelta(hours=24),
        "7d": timedelta(days=7),
    }
    delta = range_map[range]
    cutoff = datetime.now(timezone.utc) - delta

    # Bucket sizes: 1h=1min, 6h=5min, 24h=1hr, 7d=30min
    bucket_interval = {"1h": "1 minute", "6h": "5 minutes", "24h": "1 hour", "7d": "30 minutes"}[range]
    epoch = datetime(2000, 1, 1, tzinfo=timezone.utc)

    # Format group labels: 1h/6h/24h → "HH:MM", 7d → "Mon D"
    group_formats = {"1h": "%H:%M", "6h": "%H:%M", "24h": "%H:%M", "7d": "%b %-d"}
    group_fmt = group_formats[range]

    bucket_ts = func.date_bin(
        text(f"'{bucket_interval}'::interval"),
        WorkerMetric.timestamp,
        epoch,
    ).label("bucket_ts")

    stmt = (
        select(
            bucket_ts,
            WorkerMetric.worker_id,
            case(
                (func.min(WorkerMetric.memory_current) < 0, -1),
                else_=func.avg(WorkerMetric.memory_current),
            ).label("avg_memory_current"),
            func.max(WorkerMetric.memory_max).label("memory_max"),
            func.round(func.avg(WorkerMetric.fork_count)).label("avg_fork_count"),
            func.round(func.avg(WorkerMetric.busy_count)).label("avg_busy_count"),
            func.round(func.avg(WorkerMetric.idle_count)).label("avg_idle_count"),
        )
        .where(WorkerMetric.timestamp >= cutoff)
        .group_by(bucket_ts, WorkerMetric.worker_id)
        .order_by(bucket_ts)
    )
    result = await db.execute(stmt)
    rows = result.all()

    points = [
        WorkerMetricPoint(
            group=row.bucket_ts.strftime(group_fmt),
            bucket_start=row.bucket_ts,
            worker_id=row.worker_id,
            memory_current=int(row.avg_memory_current),
            memory_max=int(row.memory_max) if row.memory_max is not None else -1,
            fork_count=int(row.avg_fork_count),
            busy_count=int(row.avg_busy_count),
            idle_count=int(row.avg_idle_count),
        )
        for row in rows
    ]

    return WorkerMetricsResponse(range=range, points=points)


@router.get(
    "",
    response_model=PoolsListResponse,
    summary="List all process pools",
    description="Get a list of all registered process pools and their current status",
)
async def list_pools(
    _user: CurrentActiveUser,
) -> PoolsListResponse:
    """
    List all registered process pools from Redis.

    Returns pools with their current state including pool size,
    idle/busy counts, and last heartbeat time.
    """
    r = await _get_redis()

    # Find all pool registration keys
    # Pools register with pattern: bifrost:pool:{worker_id}
    cursor = 0
    pool_keys: list[str] = []

    while True:
        cursor, keys = await r.scan(cursor, match="bifrost:pool:*", count=100)
        pool_keys.extend(keys)
        if cursor == 0:
            break

    pools: list[PoolSummary] = []

    for key in pool_keys:
        # Extract worker_id from key (bifrost:pool:{worker_id})
        parts = key.split(":")
        if len(parts) != 3:
            continue
        worker_id = parts[2]

        # Get pool registration data
        data: dict[str, str] = await r.hgetall(key)  # type: ignore[assignment]

        # Get latest heartbeat from pubsub channel storage
        heartbeat_key = f"bifrost:pool:{worker_id}:heartbeat"
        heartbeat_data = await r.get(heartbeat_key)

        pool_info = PoolSummary(
            worker_id=worker_id,
            hostname=data.get("hostname"),
            status=data.get("status"),
            started_at=data.get("started_at"),
        )

        if heartbeat_data:
            try:
                hb = json.loads(heartbeat_data)
                pool_info.pool_size = hb.get("pool_size", 0)
                pool_info.idle_count = hb.get("idle_count", 0)
                pool_info.busy_count = hb.get("busy_count", 0)
                pool_info.last_heartbeat = hb.get("timestamp")
                pool_info.requirements_installed = hb.get("requirements_installed")
                pool_info.requirements_total = hb.get("requirements_total")
                pool_info.memory_current_bytes = hb.get("memory_current_bytes")
                pool_info.memory_max_bytes = hb.get("memory_max_bytes")
            except json.JSONDecodeError:
                logger.warning(f"Invalid heartbeat JSON for pool {log_safe(worker_id)}")

        pools.append(pool_info)

    return PoolsListResponse(pools=pools, total=len(pools))


@router.post(
    "/{worker_id}/recycle-all",
    response_model=RecycleAllResponse,
    summary="Recycle all processes",
    description="Mark all processes in a pool for graceful recycling",
)
async def recycle_all_processes(
    worker_id: str,
    user: CurrentActiveUser,
    request: RecycleAllRequest | None = None,
) -> RecycleAllResponse:
    """
    Trigger recycle of all processes in a pool.

    Idle processes are recycled immediately.
    Busy processes are marked for recycling after their current execution completes.

    This is useful for:
    - Memory cleanup after long-running operations
    - Picking up newly installed packages
    - Refreshing interpreter state
    """
    r = await _get_redis()

    # Check pool exists
    pool_key = f"bifrost:pool:{worker_id}"
    exists = await r.exists(pool_key)
    if not exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pool {worker_id} not found",
        )

    # Get current pool size from heartbeat
    heartbeat_key = f"bifrost:pool:{worker_id}:heartbeat"
    heartbeat_data = await r.get(heartbeat_key)
    processes_affected = 0

    if heartbeat_data:
        try:
            hb = json.loads(heartbeat_data)
            processes_affected = hb.get("pool_size", 0)
        except json.JSONDecodeError as e:
            # Corrupted heartbeat JSON — processes_affected stays 0, recycle proceeds
            logger.debug(f"invalid heartbeat JSON for worker {log_safe(worker_id)}: {log_safe(e)}")

    # Publish recycle_all command via Redis pub/sub
    command_channel = f"bifrost:pool:{worker_id}:commands"
    command = {
        "action": "recycle_all",
        "reason": request.reason if request else "Manual recycle from Diagnostics UI",
        "requested_by": str(user.user_id),
        "requested_at": datetime.now(timezone.utc).isoformat(),
    }

    await r.publish(command_channel, json.dumps(command))

    logger.info(
        f"Published recycle_all command for pool {log_safe(worker_id)} "
        f"({processes_affected} processes) by user {user.user_id}"
    )

    return RecycleAllResponse(
        success=True,
        message=f"Recycle request sent for all {processes_affected} processes",
        worker_id=worker_id,
        processes_affected=processes_affected,
    )


# =============================================================================
# Queue Status Endpoints
# =============================================================================


queue_router = APIRouter(
    prefix="/api/platform/queue",
    tags=["Platform Admin - Queue"],
    dependencies=[Depends(_authorize_platform_operation)],
)


@queue_router.get(
    "",
    response_model=QueueStatusResponse,
    summary="Get queue status",
    description="Get pending executions in the queue",
)
async def get_queue(
    _user: CurrentActiveUser,
    db: DbSession,
    limit: int = Query(50, ge=1, le=500, description="Maximum number of items"),
    offset: int = Query(0, ge=0, description="Number of items to skip"),
) -> QueueStatusResponse:
    """
    Get pending executions in the queue.

    Returns executions waiting to be picked up by a worker,
    ordered by queue position.
    """
    from src.services.execution.queue_tracker import get_queued_executions

    queued = await get_queued_executions(db)
    total = len(queued)

    items = [
        QueueItem(
            execution_id=str(entry.execution_id),
            position=position,
            queued_at=entry.queued_at.isoformat(),
        )
        for position, entry in enumerate(queued[offset : offset + limit], start=offset + 1)
    ]

    return QueueStatusResponse(total=total, items=items)
