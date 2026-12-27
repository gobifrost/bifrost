"""Platform broadcasts reach authorized Solution subscriptions in their own scope."""

from uuid import uuid4

import pytest
from sqlalchemy import insert, select

from src.models.enums import EventSourceType
from src.models.orm.events import Event, EventDelivery, EventSource, EventSubscription
from src.models.orm.organizations import Organization
from src.models.orm.solutions import Solution
from src.models.orm.workflows import Workflow
from src.services.events.processor import EventProcessor

pytestmark = pytest.mark.e2e


async def test_platform_broadcast_dispatches_only_to_authorized_same_scope_targets(db_session):
    topic = "workflow.retry_exhausted"
    org = Organization(name="Primary event scope", created_by="test")
    outside = Organization(name="Other event scope", created_by="test")
    db_session.add_all([org, outside])
    await db_session.flush()

    async def subscribe(label, owner_org, *, authorized=True):
        solution = Solution(
            slug=f"event-{uuid4().hex}", name=label, organization_id=owner_org
        )
        db_session.add(solution)
        await db_session.flush()
        source_id, target_id = uuid4(), uuid4()
        await db_session.execute(insert(EventSource).values(
            id=source_id, name=label, event_type=topic, source_type=EventSourceType.TOPIC,
            organization_id=owner_org, solution_id=solution.id, created_by="test",
        ))
        await db_session.execute(insert(Workflow).values(
            id=target_id, name=label, path=f"workflows/{label}.py", function_name="handle",
            organization_id=owner_org, solution_id=solution.id,
        ))
        await db_session.execute(insert(EventSubscription).values(
            event_source_id=source_id, workflow_id=target_id, solution_id=solution.id,
            created_by="test", platform_topic_authorized=authorized,
        ))
        return source_id, target_id

    source_id, target_id = await subscribe("allowed", org.id)
    await subscribe("other-organization", outside.id)
    await subscribe("global", None)
    await subscribe("legacy", org.id, authorized=False)
    processor = EventProcessor(db_session)

    async def dispatch():
        return await processor.emit_platform_topic(
            topic=topic, data={"kind": "test"},
            organization_id=org.id, triggered_by=None,
        )

    [(event_id, count)] = await dispatch()
    assert count == 1
    event = await db_session.get(Event, event_id)
    assert event is not None
    assert event.event_source_id == source_id
    assert event.organization_id == org.id
    delivery = await db_session.scalar(
        select(EventDelivery).where(EventDelivery.event_id == event_id)
    )
    assert delivery is not None and delivery.workflow_id == target_id

    workspace = EventSource(
        name="Manually connected", event_type=topic, source_type=EventSourceType.TOPIC,
        created_by="test",
    )
    db_session.add(workspace)
    await db_session.flush()
    db_session.add(EventSubscription(
        event_source_id=workspace.id, workflow_id=target_id, created_by="test",
    ))
    await db_session.flush()

    [(event_id, count)] = await dispatch()
    assert count == 1
    event = await db_session.get(Event, event_id)
    assert event is not None and event.event_source_id == workspace.id
