"""
Knowledge and memory reindex service.

Re-embeds stored knowledge and memories using the currently configured embedder. Runs as a durable platform job on any scheduler replica.

Progress + cancellation flow through the existing NotificationService /
WebSocket pipeline; the client subscribes to `notification:{user_id}` and
renders progress without polling.

Cancellation is best-effort: the scheduler checks
`bifrost:notification:{notification_id}:cancelled` between batches and bails
cleanly, leaving partial state. There's no rollback — partial state is the
deliberate trade-off the user agreed to when they confirmed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import func, literal, select, union_all, update

from src.core.database import get_db_context
from src.core.redis_client import get_redis_client
from src.models.contracts.notifications import (
    NotificationStatus,
    NotificationUpdate,
)
from src.models.orm.knowledge import KnowledgeStore
from src.models.orm.memory import MemoryEntry
from src.repositories.knowledge import KnowledgeRepository
from src.services.embeddings.factory import get_embedding_client
from src.services.notification_service import get_notification_service

logger = logging.getLogger(__name__)


# Embedding-API batch size — smaller than OpenAI's 2048 max but plenty large
# for round-trip efficiency. Progress notifications fire per-row, not per-batch,
# so this doesn't affect UI smoothness.
EMBED_BATCH_SIZE = 256


@dataclass(frozen=True)
class ReindexOutcome:
    status: Literal["succeeded", "failed", "cancelled"]
    processed: int
    total: int
    failed_batches: int


def _cancel_key(notification_id: str) -> str:
    return f"bifrost:notification:{notification_id}:cancelled"


async def is_cancelled(notification_id: str) -> bool:
    """Check the Redis cancellation flag set by DELETE /api/notifications/{id}."""
    redis_client = get_redis_client()
    if redis_client is None:
        return False
    try:
        value = await redis_client.get(_cancel_key(notification_id))
    except Exception as e:
        logger.warning(f"Failed to read cancel flag for {notification_id}: {e}")
        return False
    return value is not None


async def mark_cancelled(notification_id: str) -> None:
    """Set the Redis cancellation flag. Called from the notifications router."""
    redis_client = get_redis_client()
    if redis_client is None:
        return
    # 1-hour TTL matches ACTIVE_NOTIFICATION_TTL — flag dies with the notification.
    await redis_client.setex(_cancel_key(notification_id), 3600, "1")


async def clear_cancel_flag(notification_id: str) -> None:
    redis_client = get_redis_client()
    if redis_client is None:
        return
    try:
        await redis_client.delete(_cancel_key(notification_id))
    except Exception as e:
        logger.warning(f"Failed to clear cancel flag for {notification_id}: {e}")


async def run_reindex_for_group(
    db,
    embedder,
    *,
    namespace: str,
    organization_id,
    key: str,
) -> int:
    """
    Re-chunk and re-embed rows under (namespace, organization_id, key).

    Returns the number of chunks written. Cancellation and progress reporting
    are handled by the caller.
    """
    repo = KnowledgeRepository(db, org_id=organization_id, is_superuser=True)
    canonical = await repo.lock_document(namespace, key, organization_id)
    if canonical is None:
        return 0
    document = await repo.get_by_id(canonical.id)
    if document is None:
        return 0
    new_ids = await repo.replace_chunked(
        canonical.id,
        document.content,
        namespace,
        key,
        organization_id,
        organization_id,
        document.metadata,
        canonical.created_by,
        canonical.created_at,
        embedder,
    )
    return len(new_ids)


async def run_reindex(notification_id: str) -> ReindexOutcome:
    """
    Re-embed stored knowledge and memories using the saved embedding configuration.

    Pushes progress through NotificationService.update_notification (which
    broadcasts on the WebSocket notification:{user_id} channel). The caller
    is responsible for creating the notification first.

    Errors mid-job leave partial state and flip the notification to FAILED.
    Cancellation leaves partial state and flips it to CANCELLED.
    """
    notif_service = get_notification_service()
    await clear_cancel_flag(notification_id)

    processed = 0
    total = 0
    failed_batches = 0
    total_batches = 0

    try:
        async with get_db_context() as db:
            groups_result = await db.execute(
                select(
                    KnowledgeStore.namespace,
                    KnowledgeStore.organization_id,
                    KnowledgeStore.key,
                )
                .where(KnowledgeStore.key.is_not(None))
                .distinct()
            )
            groups = groups_result.all()

            standalone_result = await db.execute(
                union_all(
                    select(KnowledgeStore.id, KnowledgeStore.content, literal(False)).where(
                        KnowledgeStore.key.is_(None)
                    ),
                    select(MemoryEntry.id, MemoryEntry.content, literal(True)),
                )
            )
            standalone_rows = standalone_result.all()

            total = len(groups) + len(standalone_rows)

            await notif_service.update_notification(
                notification_id,
                NotificationUpdate(
                    status=NotificationStatus.RUNNING,
                    description=f"Re-embedding {total} stored documents and memories...",
                    percent=0.0 if total > 0 else 100.0,
                ),
            )

            if total == 0:
                await notif_service.update_notification(
                    notification_id,
                    NotificationUpdate(
                        status=NotificationStatus.COMPLETED,
                        description="No knowledge or memories to reindex.",
                        percent=100.0,
                        result={"processed": 0, "total": 0, "failed_batches": 0},
                    ),
                )
                return ReindexOutcome(
                    status="succeeded",
                    processed=0,
                    total=0,
                    failed_batches=0,
                )

            client = await get_embedding_client(db)

            total_batches = total

            for namespace, org_id, key in groups:
                if await is_cancelled(notification_id):
                    await notif_service.update_notification(
                        notification_id,
                        NotificationUpdate(
                            status=NotificationStatus.CANCELLED,
                            description=(
                                f"Cancelled after {processed}/{total} rows. "
                                "Partial state retained."
                            ),
                            result={
                                "processed": processed,
                                "total": total,
                                "failed_batches": failed_batches,
                                "total_batches": total_batches,
                                "cancelled": True,
                            },
                        ),
                    )
                    return ReindexOutcome(
                        status="cancelled",
                        processed=processed,
                        total=total,
                        failed_batches=failed_batches,
                    )

                try:
                    await run_reindex_for_group(
                        db,
                        client,
                        namespace=namespace,
                        organization_id=org_id,
                        key=key,
                    )
                    await db.commit()
                except Exception as e:
                    failed_batches += 1
                    logger.exception(f"Reindex group {namespace}/{org_id}/{key} failed: {e}")
                    await db.rollback()
                    await _push_progress(
                        notif_service, notification_id, processed, total
                    )
                    continue

                processed += 1
                await _push_progress(
                    notif_service, notification_id, processed, total
                )

            for row_id, content, is_memory in standalone_rows:
                if await is_cancelled(notification_id):
                    await notif_service.update_notification(
                        notification_id,
                        NotificationUpdate(
                            status=NotificationStatus.CANCELLED,
                            description=(
                                f"Cancelled after {processed}/{total} rows. "
                                "Partial state retained."
                            ),
                            result={
                                "processed": processed,
                                "total": total,
                                "failed_batches": failed_batches,
                                "total_batches": total_batches,
                                "cancelled": True,
                            },
                        ),
                    )
                    return ReindexOutcome(
                        status="cancelled",
                        processed=processed,
                        total=total,
                        failed_batches=failed_batches,
                    )

                try:
                    vector = await client.embed_single(content)
                    model = MemoryEntry if is_memory else KnowledgeStore
                    statement = update(model).where(model.id == row_id)
                    if is_memory:
                        statement = statement.values(updated_at=MemoryEntry.updated_at)
                    await db.execute(statement.values(embedding=vector))
                    await db.commit()
                except Exception as e:
                    failed_batches += 1
                    logger.exception(f"Reindex standalone row {row_id} failed: {e}")
                    await db.rollback()
                    await _push_progress(
                        notif_service, notification_id, processed, total
                    )
                    continue

                processed += 1
                await _push_progress(
                    notif_service, notification_id, processed, total
                )

            # Terminal status reflects the real outcome:
            #   all batches failed   → FAILED (no rows rewritten)
            #   some batches failed  → COMPLETED, partial-state message
            #   all batches succeeded → COMPLETED
            if failed_batches and failed_batches >= total_batches:
                await notif_service.update_notification(
                    notification_id,
                    NotificationUpdate(
                        status=NotificationStatus.FAILED,
                        error=(
                            f"All {failed_batches} batches failed; no rows were "
                            "re-embedded. Check scheduler logs and the embedding "
                            "configuration."
                        ),
                        description=f"Reindex failed: 0/{total} rows re-embedded.",
                        result={
                            "processed": processed,
                            "total": total,
                            "failed_batches": failed_batches,
                            "total_batches": total_batches,
                        },
                    ),
                )
                return ReindexOutcome(
                    status="failed",
                    processed=processed,
                    total=total,
                    failed_batches=failed_batches,
                )
            else:
                description = f"Reindexed {processed}/{total} stored documents and memories."
                if failed_batches:
                    description += (
                        f" ({failed_batches}/{total_batches} document(s) failed; "
                        f"{total - processed} kept their old embedding.)"
                    )
                await notif_service.update_notification(
                    notification_id,
                    NotificationUpdate(
                        status=NotificationStatus.COMPLETED,
                        description=description,
                        percent=100.0,
                        result={
                            "processed": processed,
                            "total": total,
                            "failed_batches": failed_batches,
                            "total_batches": total_batches,
                        },
                    ),
                )
                return ReindexOutcome(
                    status="succeeded",
                    processed=processed,
                    total=total,
                    failed_batches=failed_batches,
                )

    except Exception as e:
        logger.exception("Reindex job failed")
        await notif_service.update_notification(
            notification_id,
            NotificationUpdate(
                status=NotificationStatus.FAILED,
                error=str(e),
                description=f"Reindex failed after {processed}/{total} rows.",
                result={
                    "processed": processed,
                    "total": total,
                    "failed_batches": failed_batches,
                },
            ),
        )
        return ReindexOutcome(
            status="failed",
            processed=processed,
            total=total,
            failed_batches=failed_batches,
        )
    finally:
        await clear_cancel_flag(notification_id)


async def _push_progress(
    notif_service, notification_id: str, processed: int, total: int
) -> None:
    percent = (processed / total * 100.0) if total else 100.0
    await notif_service.update_notification(
        notification_id,
        NotificationUpdate(
            status=NotificationStatus.RUNNING,
            description=f"Re-embedded {processed}/{total} stored documents and memories...",
            percent=percent,
        ),
    )


async def count_embedding_rows(target_dim: int | None = None) -> int:
    """Count stored knowledge chunks and memories, optionally by dimension mismatch."""
    counts = []
    for table in (KnowledgeStore, MemoryEntry):
        count = select(func.count()).select_from(table)
        if target_dim is not None:
            count = count.where(func.vector_dims(table.embedding) != target_dim)
        counts.append(count.scalar_subquery())
    async with get_db_context() as db:
        return (await db.execute(select(counts[0] + counts[1]))).scalar_one()


__all__ = [
    "EMBED_BATCH_SIZE",
    "ReindexOutcome",
    "run_reindex",
    "run_reindex_for_group",
    "is_cancelled",
    "mark_cancelled",
    "clear_cancel_flag",
    "count_embedding_rows",
]
