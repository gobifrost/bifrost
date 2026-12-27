"""Real-DB original-Caller authorization coverage for Event management."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import event

from shared.builtin_roles import USER_ROLE_ID
from src.core.principal import UserPrincipal
from src.models.contracts.events import (
    DynamicValuesRequest,
    EventSourceUpdate,
    EventSubscriptionCreate,
    EventSubscriptionUpdate,
)
from src.models.enums import EventDeliveryStatus, EventSourceType
from src.models.orm.events import Event, EventDelivery, EventSource, EventSubscription
from src.models.orm.organizations import Organization
from src.models.orm.users import Role, RolePermission, User, UserRole, UserRoleBoundary
from src.models.orm.workflows import Workflow
from src.routers.events import (
    create_subscription,
    delete_subscription,
    get_dynamic_values,
    get_event,
    get_subscription,
    list_events,
    list_sources,
    update_source,
    update_subscription,
)
from src.services.authorization.enforce import load_caller
from src.services.webhooks.auth import build_webhook_integration_credentials
from tests.helpers.authorization import admin_caller


async def _scoped_person(db, *permissions: str):
    home, foreign = (
        Organization(name=name, created_by="test") for name in ("Contoso", "Fabrikam")
    )
    db.add_all([home, foreign])
    await db.flush()
    person = User(
        email=f"events-{uuid4().hex}@contoso.example",
        organization_id=home.id,
        base_role_id=USER_ROLE_ID,
    )
    role = Role(name=f"Contoso Events {uuid4().hex}", created_by="test")
    db.add_all([person, role])
    await db.flush()
    db.add_all([
        UserRole(user_id=person.id, role_id=role.id, assigned_by="test"),
        UserRoleBoundary(
            user_id=person.id,
            role_id=role.id,
            kind="organization",
            organization_id=home.id,
        ),
        *(RolePermission(role_id=role.id, permission=permission) for permission in permissions),
    ])
    await db.flush()
    principal = UserPrincipal(
        user_id=person.id,
        email=person.email,
        organization_id=home.id,
    )
    return principal, home, foreign


async def _source(db, organization_id, name: str) -> EventSource:
    row = EventSource(
        name=name,
        source_type=EventSourceType.TOPIC,
        event_type="ticket.created",
        organization_id=organization_id,
        created_by="test",
    )
    db.add(row)
    await db.flush()
    return row


async def test_event_source_list_filters_named_role_reach_before_paging_and_count(db_session):
    principal, home, foreign = await _scoped_person(db_session, "events.read")
    await _source(db_session, foreign.id, "A foreign source")
    visible = await _source(db_session, home.id, "Z Contoso source")

    result = await list_sources(
        SimpleNamespace(),
        principal,
        db_session,
        source_type=None,
        organization_id=None,
        scope=None,
        limit=1,
        offset=0,
    )

    assert [source.id for source in result.items] == [visible.id]
    assert result.total == 1


@pytest.mark.parametrize(
    ("limit", "offset"), [(2, 0), (1, 0), (2, 3)], ids=["first-page", "single-source", "empty-page"]
)
async def test_source_page_batches_counts_and_preserves_empty_sources(db_session, limit, offset):
    principal, home, foreign = await _scoped_person(db_session, "events.read")
    await _source(db_session, foreign.id, "A foreign")
    busy = await _source(db_session, home.id, "B busy")
    empty = await _source(db_session, home.id, "C empty")
    await _source(db_session, home.id, "D next page")
    now = datetime.now(timezone.utc)
    db_session.add_all([
        Event(event_source_id=busy.id, received_at=now - timedelta(hours=hours), data={})
        for hours in (1, 23, 25)
    ])
    db_session.add_all([
        EventSubscription(event_source_id=busy.id, is_active=active, created_by="test")
        for active in (True, False)
    ])
    await db_session.flush()

    queries: list[str] = []

    def count_reads(conn, cursor, statement, parameters, context, executemany):
        statement = " ".join(statement.split())
        if "FROM events " in statement or "FROM event_subscriptions " in statement:
            queries.append(statement)

    connection = (await db_session.connection()).sync_connection
    event.listen(connection, "before_cursor_execute", count_reads)
    try:
        page = await list_sources(
            SimpleNamespace(), principal, db_session, source_type=None,
            organization_id=None, scope=None, limit=limit, offset=offset,
        )
    finally:
        event.remove(connection, "before_cursor_execute", count_reads)

    assert page.total == 3
    if offset:
        assert page.items == []
        assert queries == []
        return
    expected = [(busy.id, 1, 2), (empty.id, 0, 0)]
    assert [(s.id, s.subscription_count, s.event_count_24h) for s in page.items] == expected[:limit]
    assert len(queries) == 2
    assert all(("GROUP BY" in statement) == (limit > 1) for statement in queries)


async def test_event_source_move_requires_destination_reach_before_mutation(db_session):
    principal, home, foreign = await _scoped_person(db_session, "events.readwrite")
    source = await _source(db_session, home.id, "Contoso source")

    with pytest.raises(HTTPException) as error:
        await update_source(
            source.id,
            EventSourceUpdate(organization_id=foreign.id),
            SimpleNamespace(),
            principal,
            db_session,
        )

    assert error.value.status_code == 404
    assert source.organization_id == home.id


async def test_subscription_target_uses_live_workflow_resource_admission(db_session):
    principal, home, _foreign = await _scoped_person(
        db_session, "events.readwrite", "workflows.readwrite"
    )
    source = await _source(db_session, home.id, "Contoso source")
    workflow = Workflow(
        name=f"event_target_{uuid4().hex}",
        function_name="event_target",
        path="workflows/event_target.py",
        type="workflow",
        organization_id=home.id,
        access_level="role_based",
        is_active=True,
    )
    db_session.add(workflow)
    await db_session.flush()

    result = await create_subscription(
        source.id,
        EventSubscriptionCreate(workflow_id=workflow.id),
        SimpleNamespace(user=SimpleNamespace(email="actor@contoso.example")),
        principal,
        db_session,
    )

    assert result.workflow_id == workflow.id


@pytest.mark.parametrize("permissions", [(), ("integrations.read",)])
async def test_webhook_credentials_refuse_before_database_or_provider_io_without_both_permissions(
    db_session, monkeypatch, permissions
):
    principal, home, _foreign = await _scoped_person(db_session, *permissions)
    caller = await load_caller(db_session, principal)
    execute = AsyncMock(side_effect=AssertionError("credential lookup ran before authorization"))
    monkeypatch.setattr(db_session, "execute", execute)
    decrypt = AsyncMock(side_effect=AssertionError("credential decryption ran before authorization"))
    monkeypatch.setattr("src.services.webhooks.auth.decrypt_secret", decrypt)

    with pytest.raises(HTTPException) as error:
        await build_webhook_integration_credentials(
            db_session, caller, uuid4(), home.id
        )

    assert error.value.status_code == 403
    execute.assert_not_awaited()
    decrypt.assert_not_called()


def _subscription_calls(source_id, subscription_id, principal, db):
    ctx = SimpleNamespace(user=SimpleNamespace(email="actor@contoso.example"))
    return {
        "get": lambda: get_subscription(source_id, subscription_id, ctx, principal, db),
        "update": lambda: update_subscription(
            source_id, subscription_id, EventSubscriptionUpdate(is_active=False), ctx, principal, db
        ),
        "delete": lambda: delete_subscription(source_id, subscription_id, ctx, principal, db),
    }


@pytest.mark.parametrize("operation", ["get", "update", "delete"])
async def test_subscription_operations_check_the_source_then_its_own_subscription(
    db_session, operation
):
    principal, home, foreign = await _scoped_person(
        db_session, "events.read", "events.readwrite"
    )
    source = await _source(db_session, home.id, "Contoso source")
    other = await _source(db_session, home.id, "Other Contoso source")
    hidden = await _source(db_session, foreign.id, "Fabrikam source")
    subscription, hidden_subscription = (
        EventSubscription(event_source_id=row.id, created_by="test") for row in (source, hidden)
    )
    db_session.add_all([subscription, hidden_subscription])
    await db_session.flush()

    for source_id, subscription_id, detail in (
        (uuid4(), subscription.id, "Event source not found"),
        (hidden.id, hidden_subscription.id, "Event source not found"),
        (other.id, subscription.id, "Subscription not found"),
    ):
        with pytest.raises(HTTPException) as error:
            await _subscription_calls(source_id, subscription_id, principal, db_session)[operation]()
        assert (error.value.status_code, error.value.detail) == (404, detail)

    await _subscription_calls(source.id, subscription.id, principal, db_session)[operation]()


@pytest.mark.parametrize("operation", ["update", "delete"])
async def test_subscription_writes_need_more_than_read(db_session, operation):
    principal, home, _foreign = await _scoped_person(db_session, "events.read")
    source = await _source(db_session, home.id, "Contoso source")
    subscription = EventSubscription(event_source_id=source.id, created_by="test")
    db_session.add(subscription)
    await db_session.flush()

    with pytest.raises(HTTPException) as error:
        await _subscription_calls(source.id, subscription.id, principal, db_session)[operation]()

    assert error.value.status_code == 403


async def test_event_reads_count_deliveries_and_hide_foreign_events(db_session):
    principal, home, foreign = await _scoped_person(db_session, "events.read")
    source = await _source(db_session, home.id, "Contoso source")
    hidden = await _source(db_session, foreign.id, "Fabrikam source")
    now = datetime.now(timezone.utc)
    seen, unseen = (
        Event(event_source_id=row.id, received_at=now, data={"id": 1}) for row in (source, hidden)
    )
    subscriptions = [
        EventSubscription(event_source_id=source.id, created_by="test") for _ in range(3)
    ]
    db_session.add_all([seen, unseen, *subscriptions])
    await db_session.flush()
    db_session.add_all([
        EventDelivery(event_id=seen.id, event_subscription_id=sub.id, status=status)
        for sub, status in zip(
            subscriptions,
            (EventDeliveryStatus.SUCCESS, EventDeliveryStatus.FAILED, EventDeliveryStatus.PENDING),
            strict=True,
        )
    ])
    await db_session.flush()

    single = await get_event(seen.id, SimpleNamespace(), principal, db_session)
    listed = await list_events(
        source.id, SimpleNamespace(), principal, db_session,
        event_status=None, event_type=None, since=None, until=None, limit=100, offset=0,
    )

    assert (single.delivery_count, single.success_count, single.failed_count) == (3, 1, 1)
    assert single.event_source_name == "Contoso source"
    assert listed.items == [single]
    for event_id in (unseen.id, uuid4()):
        with pytest.raises(HTTPException) as error:
            await get_event(event_id, SimpleNamespace(), principal, db_session)
        assert error.value.status_code == 404


async def test_dynamic_values_report_unresolvable_credentials_as_a_bad_request(monkeypatch):
    monkeypatch.setattr(
        "src.routers.events._require_event_target", AsyncMock(return_value=admin_caller())
    )

    with pytest.raises(HTTPException) as error:
        await get_dynamic_values(
            "microsoft_graph",
            DynamicValuesRequest(operation="list_users", integration_id=uuid4()),
            SimpleNamespace(),
            SimpleNamespace(),
            AsyncMock(),
        )

    assert error.value.status_code == 400
    assert error.value.detail == "Select an organization to authenticate this webhook"
