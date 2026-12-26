"""
Event Repository

Database operations for the event system:
- Event sources (webhook, schedule, topic)
- Event subscriptions (link sources to workflows)
- Events (immutable log of received events)
- Event deliveries (tracking delivery to each workflow)
"""

from datetime import datetime, timedelta, timezone
from typing import Sequence
from uuid import UUID

from sqlalchemy import Select, bindparam, case, func, select
from sqlalchemy.orm import joinedload, selectinload

from src.models.enums import (
    LIVE_EXECUTION_STATUSES,
    EventDeliveryStatus,
    EventSourceType,
    EventStatus,
)
from src.models.orm.agent_runs import AgentRun
from src.models.orm.executions import Execution
from src.models.orm.events import (
    Event,
    EventDelivery,
    EventSource,
    EventSubscription,
    WebhookSource,
)
from src.models.orm.solutions import Solution
from src.repositories.base import BaseRepository


# Every completed run looks for topic sources, so these are built once.
_ACTIVE_TOPIC_SOURCE = select(EventSource).where(
    EventSource.source_type == EventSourceType.TOPIC,
    EventSource.event_type == bindparam("topic"),
    EventSource.is_active.is_(True),
)
_WORKSPACE_TOPIC_SOURCE = _ACTIVE_TOPIC_SOURCE.where(EventSource.solution_id.is_(None))
_ORGANIZATION = bindparam("organization", type_=EventSource.__table__.c.organization_id.type)
_SOLUTION_PLATFORM_TOPIC_SOURCES = (
    _ACTIVE_TOPIC_SOURCE.join(Solution, Solution.id == EventSource.solution_id)
    .where(
        EventSource.organization_id.is_not_distinct_from(_ORGANIZATION),
        Solution.organization_id.is_not_distinct_from(_ORGANIZATION),
        Solution.status == "active",
        EventSource.subscriptions.any(
            EventSubscription.platform_topic_authorized.is_(True)
            & EventSubscription.is_active.is_(True)
        ),
    )
    .order_by(EventSource.id)
)


class EventSourceRepository(BaseRepository[EventSource]):
    """Repository for event source operations."""

    model = EventSource

    async def get_by_id_with_details(self, source_id: UUID) -> EventSource | None:
        """Get event source with webhook and schedule details loaded."""
        result = await self.session.execute(
            select(EventSource)
            .options(
                joinedload(EventSource.webhook_source).joinedload(
                    WebhookSource.integration
                ),
                joinedload(EventSource.schedule_source),
                joinedload(EventSource.organization),
                selectinload(EventSource.subscriptions),
            )
            .where(EventSource.id == source_id)
        )
        return result.unique().scalar_one_or_none()

    async def get_all_sources(
        self,
        source_type: EventSourceType | None = None,
        active_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[EventSource]:
        """Get all event sources (no org filter)."""
        stmt = (
            select(EventSource)
            .options(
                joinedload(EventSource.webhook_source),
                joinedload(EventSource.schedule_source),
                joinedload(EventSource.organization),
            )
        )

        if active_only:
            stmt = stmt.where(EventSource.is_active.is_(True))
        if source_type:
            stmt = stmt.where(EventSource.source_type == source_type)

        stmt = stmt.order_by(EventSource.name).limit(limit).offset(offset)

        result = await self.session.execute(stmt)
        return result.unique().scalars().all()

    async def count_all_sources(
        self,
        source_type: EventSourceType | None = None,
        active_only: bool = False,
    ) -> int:
        """Count all event sources (no org filter)."""
        stmt = select(func.count(EventSource.id))

        if active_only:
            stmt = stmt.where(EventSource.is_active.is_(True))
        if source_type:
            stmt = stmt.where(EventSource.source_type == source_type)

        result = await self.session.execute(stmt)
        return result.scalar() or 0

    async def get_by_organization(
        self,
        organization_id: UUID | None,
        source_type: EventSourceType | None = None,
        include_global: bool = True,
        active_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[EventSource]:
        """
        Get event sources for an organization.

        Args:
            organization_id: Organization ID (None for global only)
            source_type: Filter by source type
            include_global: Include global sources in results
            active_only: If True, only return active sources
            limit: Max results
            offset: Skip results
        """
        stmt = (
            select(EventSource)
            .options(
                joinedload(EventSource.webhook_source),
                joinedload(EventSource.schedule_source),
                joinedload(EventSource.organization),
            )
        )

        if active_only:
            stmt = stmt.where(EventSource.is_active.is_(True))

        if organization_id and include_global:
            stmt = stmt.where(
                (EventSource.organization_id == organization_id)
                | (EventSource.organization_id.is_(None))
            )
        elif organization_id:
            stmt = stmt.where(EventSource.organization_id == organization_id)
        else:
            stmt = stmt.where(EventSource.organization_id.is_(None))

        if source_type:
            stmt = stmt.where(EventSource.source_type == source_type)

        stmt = stmt.order_by(EventSource.name).limit(limit).offset(offset)

        result = await self.session.execute(stmt)
        return result.unique().scalars().all()

    async def count_by_organization(
        self,
        organization_id: UUID | None,
        source_type: EventSourceType | None = None,
        include_global: bool = True,
        active_only: bool = False,
    ) -> int:
        """Count event sources for an organization."""
        stmt = select(func.count(EventSource.id))

        if active_only:
            stmt = stmt.where(EventSource.is_active.is_(True))

        if organization_id and include_global:
            stmt = stmt.where(
                (EventSource.organization_id == organization_id)
                | (EventSource.organization_id.is_(None))
            )
        elif organization_id:
            stmt = stmt.where(EventSource.organization_id == organization_id)
        else:
            stmt = stmt.where(EventSource.organization_id.is_(None))

        if source_type:
            stmt = stmt.where(EventSource.source_type == source_type)

        result = await self.session.execute(stmt)
        return result.scalar() or 0

    async def get_by_topic(
        self, topic: str, *, solution_id: UUID | None = None
    ) -> EventSource | None:
        """Get an active topic EventSource by event_type.

        Solution callers resolve their own install first, then _repo sources.
        Loose callers must not accidentally select a solution-managed row.
        """
        stmt = _WORKSPACE_TOPIC_SOURCE
        if solution_id is not None:
            stmt = _ACTIVE_TOPIC_SOURCE.where(
                (EventSource.solution_id == solution_id)
                | (EventSource.solution_id.is_(None))
            ).order_by(
                case((EventSource.solution_id == solution_id, 0), else_=1)
            )

        result = await self.session.execute(stmt, {"topic": topic})
        return result.unique().scalar_one_or_none()

    async def get_solution_platform_topic_sources(
        self, topic: str, *, organization_id: UUID | None
    ) -> list[EventSource]:
        """Find active, same-scope installs authorized to receive platform topics."""
        result = await self.session.execute(
            _SOLUTION_PLATFORM_TOPIC_SOURCES, {"topic": topic, "organization": organization_id}
        )
        return list(result.unique().scalars().all())

    async def get_distinct_topic_types(self) -> list[str]:
        """Return distinct event_type values for all active topic sources."""
        result = await self.session.execute(
            select(EventSource.event_type)
            .where(EventSource.source_type == EventSourceType.TOPIC)
            .where(EventSource.event_type.isnot(None))
            .distinct()
            .order_by(EventSource.event_type)
        )
        return [row[0] for row in result.all()]


class WebhookSourceRepository(BaseRepository[WebhookSource]):
    """Repository for webhook source operations."""

    model = WebhookSource

    async def get_by_event_source_id(self, event_source_id: UUID) -> WebhookSource | None:
        """Get webhook source by event source ID (for routing incoming webhooks)."""
        result = await self.session.execute(
            select(WebhookSource)
            .options(
                joinedload(WebhookSource.event_source).options(
                    selectinload(EventSource.subscriptions).joinedload(
                        EventSubscription.workflow
                    ),
                    joinedload(EventSource.organization),
                ),
                joinedload(WebhookSource.integration),
            )
            .where(WebhookSource.event_source_id == event_source_id)
        )
        return result.unique().scalar_one_or_none()

    async def get_expiring_soon(
        self,
        within_hours: int = 48,
    ) -> Sequence[WebhookSource]:
        """Get webhook sources expiring within the specified hours."""
        expiry_threshold = datetime.now(timezone.utc) + timedelta(hours=within_hours)

        result = await self.session.execute(
            select(WebhookSource)
            .options(
                joinedload(WebhookSource.event_source),
                joinedload(WebhookSource.integration),
            )
            .where(WebhookSource.expires_at.isnot(None))
            .where(WebhookSource.expires_at <= expiry_threshold)
            .join(EventSource)
            .where(EventSource.is_active.is_(True))
        )
        return result.unique().scalars().all()


class EventSubscriptionRepository(BaseRepository[EventSubscription]):
    """Repository for event subscription operations."""

    model = EventSubscription

    async def get_by_source(
        self,
        source_id: UUID,
        active_only: bool = True,
    ) -> Sequence[EventSubscription]:
        """Get subscriptions for an event source."""
        stmt = (
            select(EventSubscription)
            .options(joinedload(EventSubscription.workflow, innerjoin=False))
            .where(EventSubscription.event_source_id == source_id)
        )

        if active_only:
            stmt = stmt.where(EventSubscription.is_active.is_(True))

        result = await self.session.execute(stmt)
        return result.unique().scalars().all()

    async def get_active_for_event(
        self,
        source_id: UUID,
        event_type: str | None = None,
    ) -> Sequence[EventSubscription]:
        """
        Get active subscriptions that match an event.

        Args:
            source_id: Event source ID
            event_type: Optional event type for filtering
        """
        stmt = (
            select(EventSubscription)
            .options(joinedload(EventSubscription.workflow), joinedload(EventSubscription.agent))
            .where(EventSubscription.event_source_id == source_id)
            .where(EventSubscription.is_active.is_(True))
        )

        # Filter by event type:
        # - Subscriptions with no event_type filter (NULL) match all events
        # - Subscriptions with event_type filter only match events of that type
        # - Events with no type only match subscriptions with no filter
        if event_type:
            # Event has a type: match subscriptions with no filter OR matching filter
            stmt = stmt.where(
                (EventSubscription.event_type.is_(None))
                | (EventSubscription.event_type == event_type)
            )
        else:
            # Event has no type: only match subscriptions with no filter
            stmt = stmt.where(EventSubscription.event_type.is_(None))

        result = await self.session.execute(stmt)
        return result.unique().scalars().all()

    async def count_active_by_sources(self, source_ids: Sequence[UUID]) -> dict[UUID, int]:
        """Count active subscriptions for the visible page of sources."""
        stmt = (
            select(EventSubscription.event_source_id, func.count())
            .where(
                EventSubscription.event_source_id.in_(source_ids),
                EventSubscription.is_active.is_(True),
            )
            .group_by(EventSubscription.event_source_id)
        )
        return {source_id: count for source_id, count in (await self.session.execute(stmt)).tuples()}

    async def count_by_source(self, source_id: UUID, active_only: bool = True) -> int:
        """Count subscriptions for an event source."""
        stmt = select(func.count(EventSubscription.id)).where(
            EventSubscription.event_source_id == source_id
        )
        if active_only:
            stmt = stmt.where(EventSubscription.is_active.is_(True))

        result = await self.session.execute(stmt)
        return result.scalar() or 0


class EventRepository(BaseRepository[Event]):
    """Repository for event log operations."""

    model = Event

    async def get_by_id(self, event_id: UUID) -> Event | None:
        """Get event by ID with event_source and schedule_source loaded."""
        result = await self.session.execute(
            select(Event)
            .options(
                joinedload(Event.event_source).joinedload(
                    EventSource.schedule_source
                ),
            )
            .where(Event.id == event_id)
        )
        return result.unique().scalar_one_or_none()

    async def get_by_source(
        self,
        source_id: UUID,
        status: EventStatus | None = None,
        event_type: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[Event]:
        """Get events for an event source, ordered by received_at desc."""
        stmt = (
            select(Event)
            .where(Event.event_source_id == source_id)
        )

        # Apply filters
        if status:
            stmt = stmt.where(Event.status == status)
        if event_type:
            stmt = stmt.where(Event.event_type == event_type)
        if since:
            stmt = stmt.where(Event.received_at >= since)
        if until:
            stmt = stmt.where(Event.received_at <= until)

        stmt = stmt.order_by(Event.received_at.desc()).limit(limit).offset(offset)

        result = await self.session.execute(stmt)
        return result.scalars().all()

    async def count_recent_by_sources(
        self, source_ids: Sequence[UUID], *, since: datetime
    ) -> dict[UUID, int]:
        """Count events at or after a shared cutoff for the visible page of sources."""
        stmt = (
            select(Event.event_source_id, func.count())
            .where(Event.event_source_id.in_(source_ids), Event.received_at >= since)
            .group_by(Event.event_source_id)
        )
        return {source_id: count for source_id, count in (await self.session.execute(stmt)).tuples()}

    async def count_by_source(
        self,
        source_id: UUID,
        status: EventStatus | None = None,
        event_type: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> int:
        """Count events for an event source."""
        stmt = select(func.count(Event.id)).where(Event.event_source_id == source_id)

        # Apply filters
        if status:
            stmt = stmt.where(Event.status == status)
        if event_type:
            stmt = stmt.where(Event.event_type == event_type)
        if since:
            stmt = stmt.where(Event.received_at >= since)
        if until:
            stmt = stmt.where(Event.received_at <= until)

        result = await self.session.execute(stmt)
        return result.scalar() or 0


class EventDeliveryRepository(BaseRepository[EventDelivery]):
    """Repository for event delivery tracking."""

    model = EventDelivery

    async def get_by_event(
        self,
        event_id: UUID,
    ) -> Sequence[EventDelivery]:
        """Get deliveries for an event."""
        result = await self.session.execute(
            select(EventDelivery)
            .options(
                joinedload(EventDelivery.workflow),
                joinedload(EventDelivery.execution),
                joinedload(EventDelivery.subscription),
            )
            .where(EventDelivery.event_id == event_id)
            .order_by(EventDelivery.created_at)
        )
        return result.unique().scalars().all()

    async def get_by_subscription(
        self,
        subscription_id: UUID,
        limit: int = 100,
        offset: int = 0,
    ) -> Sequence[EventDelivery]:
        """Get deliveries for a subscription."""
        result = await self.session.execute(
            select(EventDelivery)
            .options(
                joinedload(EventDelivery.event),
                joinedload(EventDelivery.execution),
            )
            .where(EventDelivery.event_subscription_id == subscription_id)
            .order_by(EventDelivery.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return result.unique().scalars().all()

    async def count_by_subscription(
        self,
        subscription_id: UUID,
        status: EventDeliveryStatus | None = None,
    ) -> int:
        """Count deliveries for a subscription."""
        stmt = select(func.count(EventDelivery.id)).where(
            EventDelivery.event_subscription_id == subscription_id
        )
        if status:
            stmt = stmt.where(EventDelivery.status == status)

        result = await self.session.execute(stmt)
        return result.scalar() or 0

    async def update_status(
        self,
        delivery_id: UUID,
        status: EventDeliveryStatus,
        execution_id: UUID | None = None,
        error_message: str | None = None,
    ) -> EventDelivery | None:
        """Update delivery status."""
        delivery = await self.get_by_id(delivery_id)
        if not delivery:
            return None

        delivery.status = status
        delivery.attempt_count += 1

        if execution_id:
            delivery.execution_id = execution_id

        if error_message:
            delivery.error_message = error_message

        if status in (EventDeliveryStatus.SUCCESS, EventDeliveryStatus.FAILED):
            delivery.completed_at = datetime.now(timezone.utc)

        await self.session.flush()
        await self.session.refresh(delivery)
        return delivery

    async def _complete_owned_delivery(
        self,
        statement: Select[tuple[EventDelivery]],
        status: EventDeliveryStatus,
        error_message: str | None,
    ) -> EventDelivery | None:
        """Persist one canonical run outcome while holding its delivery row."""
        result = await self.session.execute(
            statement.options(
                joinedload(EventDelivery.event),
                joinedload(EventDelivery.subscription),
            )
            .execution_options(populate_existing=True)
            .with_for_update(of=EventDelivery)
        )
        delivery = result.unique().scalar_one_or_none()
        if delivery is None:
            return None

        # A retried delivery points at a new run, and therefore does not match
        # this query. Repeated callbacks for the current run are no-ops once
        # that same terminal outcome has been recorded.
        if delivery.status == status and delivery.attempt_count > 0:
            return None

        delivery.status = status
        delivery.completed_at = datetime.now(timezone.utc)
        delivery.attempt_count += 1
        delivery.error_message = error_message
        await self.session.flush()
        return delivery

    async def complete_from_execution(
        self,
        execution_id: UUID,
        status: EventDeliveryStatus,
        error_message: str | None = None,
    ) -> EventDelivery | None:
        """Record an execution outcome if it still owns its delivery."""
        return await self._complete_owned_delivery(
            select(EventDelivery).where(EventDelivery.execution_id == execution_id),
            status,
            error_message,
        )

    async def complete_from_agent_run(
        self,
        delivery_id: UUID,
        agent_run_id: UUID,
        status: EventDeliveryStatus,
        error_message: str | None = None,
    ) -> EventDelivery | None:
        """Record an agent outcome if it still owns its delivery."""
        return await self._complete_owned_delivery(
            select(EventDelivery).where(
                EventDelivery.id == delivery_id,
                EventDelivery.agent_run_id == agent_run_id,
            ),
            status,
            error_message,
        )

    async def get_pending_for_retry(self, limit: int = 100) -> Sequence[EventDelivery]:
        """Get failed deliveries pending retry (for future use)."""
        result = await self.session.execute(
            select(EventDelivery)
            .options(
                joinedload(EventDelivery.event),
                joinedload(EventDelivery.subscription),
            )
            .where(EventDelivery.status == EventDeliveryStatus.FAILED)
            .where(EventDelivery.next_retry_at.isnot(None))
            .where(EventDelivery.next_retry_at <= datetime.now(timezone.utc))
            .limit(limit)
        )
        return result.unique().scalars().all()

    async def update_event_status(self, event_id: UUID) -> None:
        """
        Update event status based on delivery statuses.

        Sets event to:
        - COMPLETED if all deliveries reached a non-failed terminal status
        - FAILED if any delivery failed
        - PROCESSING if any delivery is pending
        """
        event = await self.session.get(Event, event_id)
        if not event:
            return

        # Count deliveries by status
        count_result = await self.session.execute(
            select(EventDelivery.status, func.count(EventDelivery.id))
            .where(EventDelivery.event_id == event_id)
            .group_by(EventDelivery.status)
        )
        status_counts = dict(count_result.all())

        pending = status_counts.get(EventDeliveryStatus.PENDING, 0)
        queued = status_counts.get(EventDeliveryStatus.QUEUED, 0)
        failed = status_counts.get(EventDeliveryStatus.FAILED, 0)
        success = status_counts.get(EventDeliveryStatus.SUCCESS, 0)
        skipped = status_counts.get(EventDeliveryStatus.SKIPPED, 0)

        if pending > 0 or queued > 0:
            event.status = EventStatus.PROCESSING
        elif failed > 0:
            event.status = EventStatus.FAILED
        elif success > 0 or skipped > 0:
            event.status = EventStatus.COMPLETED
        # else: keep current status

        await self.session.flush()

    async def get_stuck_deliveries(self, timeout_minutes: int) -> Sequence[EventDelivery]:
        """
        Get unowned deliveries stuck in PENDING or QUEUED status past timeout.

        A delivery is considered stuck if it's been in PENDING or QUEUED status
        for longer than timeout_minutes without an active run. This catches:
        - PENDING: Processor crashed before staging the run
        - QUEUED: The run is missing or its terminal callback was missed

        Args:
            timeout_minutes: Minutes after which a delivery is considered stuck

        Returns:
            List of stuck EventDelivery records
        """
        cutoff = datetime.now(timezone.utc) - timedelta(minutes=timeout_minutes)
        active_execution = (
            select(Execution.id)
            .where(
                Execution.id == EventDelivery.execution_id,
                Execution.status.in_(LIVE_EXECUTION_STATUSES),
            )
            .exists()
        )
        active_agent_run = (
            select(AgentRun.id)
            .where(
                AgentRun.id == EventDelivery.agent_run_id,
                AgentRun.status.in_(("queued", "running", "cancelling")),
            )
            .exists()
        )

        result = await self.session.execute(
            select(EventDelivery)
            .options(
                joinedload(EventDelivery.event),
                joinedload(EventDelivery.workflow),
                joinedload(EventDelivery.execution),
                joinedload(EventDelivery.agent_run),
            )
            .where(
                EventDelivery.status.in_([
                    EventDeliveryStatus.PENDING,
                    EventDeliveryStatus.QUEUED,
                ])
            )
            .where(
                func.coalesce(
                    EventDelivery.attempt_started_at,
                    EventDelivery.created_at,
                )
                < cutoff
            )
            .where(~active_execution, ~active_agent_run)
            # The cleanup transaction owns the delivery while it reconciles a
            # terminal callback or times out an unowned delivery. Locking only
            # this table is valid with the eager relationship joins above.
            .with_for_update(of=EventDelivery, skip_locked=True)
        )
        return result.unique().scalars().all()
