"""
Event processing services for the Bifrost event system.
"""

from uuid import UUID, uuid4

from src.services.events.processor import (
    EventProcessor,
    QueuedDeliveries,
    resolve_webhook_source,
    update_delivery_from_execution,
)


async def emit_event(
    topic: str,
    data: dict,
    *,
    organization_id: UUID | None = None,
    solution_id: UUID | None = None,
    triggered_by: str | None = None,
    platform_broadcast: bool = False,
) -> tuple[UUID, int]:
    """Emit a topic event and return (event_id, subscribers_notified).

    Opens its own DB session and commits, so callers don't need to manage
    transactions. Safe to call from within a request handler that has its
    own open session.
    """
    from src.core.database import get_session_factory

    session_factory = get_session_factory()
    async with session_factory() as db:
        processor = EventProcessor(db)
        if platform_broadcast:
            emissions = await processor.emit_platform_topic(
                topic=topic, data=data, organization_id=organization_id, triggered_by=triggered_by
            )
        else:
            emissions = [await processor.emit_topic(
                topic=topic,
                data=data,
                organization_id=organization_id,
                solution_id=solution_id,
                triggered_by=triggered_by,
            )]
        queued: list[QueuedDeliveries] = []
        if any(count for _, count in emissions):
            try:
                async with db.begin_nested():
                    for event_id, count in emissions:
                        if count:
                            queued.append(await processor.queue_event_deliveries(event_id))
            except Exception:
                # Preserve pending deliveries so the existing reconciler can recover.
                await db.commit()
                raise
        await db.commit()
        for batch in queued:
            await batch.hand_off()
        return (
            emissions[0][0] if emissions else uuid4(),
            sum(count for _, count in emissions),
        )



__all__ = [
    "EventProcessor",
    "emit_event",
    "resolve_webhook_source",
    "update_delivery_from_execution",
]
