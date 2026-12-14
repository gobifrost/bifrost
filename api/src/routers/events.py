"""
Events Router

CRUD operations for event sources, subscriptions, and event history.
Supports webhooks as event sources with adapter-based configuration.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from shared.models import UtcQueryDatetime
from src.core.auth import Context, CurrentActiveUser
from src.core.db_deps import DbSession
from src.models.contracts.events import (
    CreateDeliveryRequest,
    DynamicValuesRequest,
    DynamicValuesResponse,
    EmitEventRequest,
    EmitEventResponse,
    EventDeliveryListResponse,
    EventDeliveryResponse,
    EventListResponse,
    EventResponse,
    EventSourceCreate,
    EventSourceListResponse,
    EventSourceResponse,
    EventSourceSecretResponse,
    EventSourceUpdate,
    EventSubscriptionCreate,
    EventSubscriptionListResponse,
    EventSubscriptionResponse,
    EventSubscriptionUpdate,
    RetryDeliveryRequest,
    RetryDeliveryResponse,
    ScheduleSourceResponse,
    TopicRegistryEntry,
    TopicsRegistryResponse,
    WebhookAdapterInfo,
    WebhookAdapterListResponse,
    WebhookSecretRotate,
    WebhookSourceResponse,
)
from src.models.enums import EventDeliveryStatus, EventSourceType
from src.models.orm.agents import Agent
from src.models.orm.events import (
    Event,
    EventDelivery,
    EventSource,
    EventSubscription,
    ScheduleSource,
    WebhookSource,
)
from src.models.orm.integrations import Integration
from src.models.orm.organizations import Organization
from src.models.orm.workflows import Workflow
from src.services.operation_catalog import operation_route

if TYPE_CHECKING:
    from src.services.authorization.enforce import Caller

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/events", tags=["Events"])


async def _require_event_source(
    db: DbSession,
    user: CurrentActiveUser,
    source: EventSource,
    permission: str,
) -> "Caller":
    """Authorize an EventSource at its persisted organization.

    Object lookup intentionally stays separate from admission so callers
    outside original reach receive the same neutral source result as a miss.
    """
    from src.services.authorization.enforce import (
        load_caller,
        require_permission,
        user_reach,
    )

    caller = await load_caller(db, user)
    if not user_reach(caller).covers(source.organization_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event source not found")
    require_permission(caller, permission, source.organization_id)
    return caller


async def _require_event_target(
    db: DbSession,
    user: CurrentActiveUser,
    organization_id: UUID | None,
    permission: str,
) -> "Caller":
    """Authorize an explicit event target before creation or lookup."""
    from src.services.authorization.enforce import (
        load_caller,
        require_permission,
        user_reach,
    )

    caller = await load_caller(db, user)
    if not user_reach(caller).covers(organization_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
    require_permission(caller, permission, organization_id)
    return caller


def _build_callback_url(source_id: UUID) -> str:
    """Build callback URL path from event source ID."""
    return f"/api/hooks/{source_id}"


def _build_public_callback_url(source_id: UUID) -> str:
    """Build the externally reachable callback URL sent to webhook providers."""
    from src.config import get_settings

    return f"{get_settings().public_url.rstrip('/')}{_build_callback_url(source_id)}"


async def _get_rate_limited_count(source_id: str) -> int:
    """Read the 24h rate-limit hit counter for a webhook source from Redis."""
    from src.core.cache import get_shared_redis

    r = await get_shared_redis()
    raw = await r.get(f"bifrost:rate_limit_hits:{source_id}")
    return int(raw) if raw else 0


async def _build_event_source_response(
    source: EventSource,
    db: DbSession,
) -> EventSourceResponse:
    """Build EventSourceResponse from ORM model with computed fields."""
    from src.repositories.events import EventRepository, EventSubscriptionRepository

    # Get subscription count
    sub_repo = EventSubscriptionRepository(db)
    subscription_count = await sub_repo.count_by_source(source.id, active_only=True)

    # Get event count in last 24 hours
    event_repo = EventRepository(db)
    event_count_24h = await event_repo.count_by_source(
        source.id,
        since=datetime.now(timezone.utc) - timedelta(hours=24),
    )

    return await _format_event_source_response(
        source, subscription_count=subscription_count, event_count_24h=event_count_24h
    )


async def _format_event_source_response(
    source: EventSource, *, subscription_count: int, event_count_24h: int
) -> EventSourceResponse:
    from src.services.webhooks.registry import get_adapter_registry
    from src.services.webhooks.signing_secret import signing_secret_set

    # Build webhook response if applicable
    webhook_response = None
    if source.source_type == EventSourceType.WEBHOOK and source.webhook_source:
        ws = source.webhook_source
        webhook_response = WebhookSourceResponse(
            adapter_name=ws.adapter_name,
            integration_id=ws.integration_id,
            integration_name=ws.integration.name if ws.integration else None,
            config=ws.config or {},
            secret_set=signing_secret_set(ws.state),
            callback_url=_build_callback_url(source.id),
            external_id=ws.external_id,
            provider_metadata=(
                adapter.get_public_metadata(ws.config or {}, ws.state or {})
                if (adapter := get_adapter_registry().get(ws.adapter_name))
                else {}
            ),
            expires_at=ws.expires_at,
            rate_limit_per_minute=ws.rate_limit_per_minute,
            rate_limit_window_seconds=ws.rate_limit_window_seconds,
            rate_limit_enabled=ws.rate_limit_enabled,
            rate_limited_count_24h=await _get_rate_limited_count(str(source.id)),
        )

    # Build schedule response if applicable
    schedule_response = None
    if source.source_type == EventSourceType.SCHEDULE and source.schedule_source:
        ss = source.schedule_source
        schedule_response = ScheduleSourceResponse(
            cron_expression=ss.cron_expression,
            timezone=ss.timezone,
            enabled=ss.enabled,
            overlap_policy=ss.overlap_policy,
        )

    return EventSourceResponse(
        id=source.id,
        name=source.name,
        source_type=source.source_type,
        event_type=source.event_type,
        organization_id=source.organization_id,
        organization_name=source.organization.name if source.organization else None,
        is_active=source.is_active,
        error_message=source.error_message,
        subscription_count=subscription_count,
        event_count_24h=event_count_24h,
        created_by=source.created_by,
        created_at=source.created_at,
        updated_at=source.updated_at,
        webhook=webhook_response,
        schedule=schedule_response,
    )


def _split_webhook_secret(config: dict[str, Any], adapter: Any) -> tuple[dict[str, Any], bool, str | None]:
    """Separate the write-only signing secret from adapter config, rejecting
    a secret the adapter would never verify."""
    from src.services.webhooks.signing_secret import split_signing_secret, uses_signing_secret

    try:
        remaining, sent, secret = split_signing_secret(config)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    if secret and not uses_signing_secret(adapter):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Adapter '{adapter.name}' does not verify a signing secret",
        )
    if adapter.name == "generic":
        from src.services.webhooks.adapters.generic import GenericWebhookAdapter

        error = GenericWebhookAdapter.validate_config(remaining)
        if error:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=error)
    return remaining, sent, secret


async def _build_event_source_secret_response(
    source: EventSource,
    db: DbSession,
    raw_secret: str | None,
) -> EventSourceSecretResponse:
    """The create/rotate response: the source plus the secret this call set."""
    response = await _build_event_source_response(source, db)
    return EventSourceSecretResponse(**response.model_dump(), raw_secret=raw_secret)


async def _build_event_subscription_response(
    subscription: EventSubscription,
    db: DbSession,
) -> EventSubscriptionResponse:
    """Build EventSubscriptionResponse from ORM model with computed fields."""
    from src.repositories.events import EventDeliveryRepository

    # Get delivery counts
    delivery_repo = EventDeliveryRepository(db)
    total_count = await delivery_repo.count_by_subscription(subscription.id)
    success_count = await delivery_repo.count_by_subscription(
        subscription.id, status=EventDeliveryStatus.SUCCESS
    )
    failed_count = await delivery_repo.count_by_subscription(
        subscription.id, status=EventDeliveryStatus.FAILED
    )

    return EventSubscriptionResponse(
        id=subscription.id,
        event_source_id=subscription.event_source_id,
        target_type=subscription.target_type,
        workflow_id=subscription.workflow_id,
        agent_id=subscription.agent_id,
        agent_name=subscription.agent.name if subscription.agent else None,
        workflow_name=subscription.workflow.name if subscription.workflow else None,
        event_type=subscription.event_type,
        filter_expression=subscription.filter_expression,
        input_mapping=subscription.input_mapping,
        is_active=subscription.is_active,
        delivery_count=total_count,
        success_count=success_count,
        failed_count=failed_count,
        created_by=subscription.created_by,
        created_at=subscription.created_at,
        updated_at=subscription.updated_at,
    )


# =============================================================================
# Webhook Adapters
# =============================================================================


async def _validate_target_organization(
    db: DbSession,
    organization_id: UUID | None,
) -> None:
    """Reject references to organizations that do not exist."""
    if organization_id is None:
        return
    if await db.get(Organization, organization_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )


def _validate_subscription_scope(
    source_organization_id: UUID | None,
    target_organization_id: UUID | None,
) -> None:
    """Keep an org Event Source's targets inside its organization.

    A global source may fan out to targets in any organization (a shared
    webhook routed to per-org workflows is a supported pattern); an org-scoped
    source may only target its own organization or global targets.
    """
    if target_organization_id is None or source_organization_id is None:
        return
    if source_organization_id != target_organization_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Subscription target must be global or belong to the Event "
                "Source organization"
            ),
        )


async def _validate_subscription_target(
    db: DbSession,
    source: EventSource,
    request: "EventSubscriptionCreate",
) -> tuple[UUID, "Workflow | Agent"]:
    """Resolve and validate the one target selected by a subscription request."""
    if request.target_type == "workflow":
        if request.workflow_id is None or request.agent_id is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    "target_type='workflow' requires workflow_id and forbids agent_id"
                ),
            )
        target = await db.get(Workflow, request.workflow_id)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Workflow not found",
            )
        if target.type == "service":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=(
                    f"Workflow '{target.name}' is a long-lived service "
                    "(type='service') and cannot be an event subscription target"
                ),
            )
        if not target.is_active or target.is_orphaned:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Subscription target must be an active Workflow",
            )
        target_id = request.workflow_id
    else:
        if request.agent_id is None or request.workflow_id is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="target_type='agent' requires agent_id and forbids workflow_id",
            )
        target = await db.get(Agent, request.agent_id)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Agent not found",
            )
        if not target.is_active:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Subscription target must be an active Agent",
            )
        target_id = request.agent_id

    _validate_subscription_scope(source.organization_id, target.organization_id)

    target_column = (
        EventSubscription.workflow_id
        if request.target_type == "workflow"
        else EventSubscription.agent_id
    )
    duplicate = (
        await db.execute(
            select(EventSubscription.id).where(
                EventSubscription.event_source_id == source.id,
                EventSubscription.target_type == request.target_type,
                target_column == target_id,
            )
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An Event Subscription already exists for this target",
        )

    return target_id, target


async def _validate_rescoped_subscriptions(
    source: EventSource,
    organization_id: UUID | None,
) -> None:
    """Reject a source move that would strand an organization-scoped target."""
    for subscription in source.subscriptions:
        target = (
            subscription.agent
            if subscription.target_type == "agent"
            else subscription.workflow
        )
        if target is not None:
            _validate_subscription_scope(organization_id, target.organization_id)


def _validate_schedule_config(cron_expression: str, timezone_name: str) -> None:
    """Reject schedule values the scheduler cannot execute."""
    from src.services.cron_parser import is_cron_expression_valid

    if not is_cron_expression_valid(cron_expression):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid CRON expression",
        )
    try:
        ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown timezone: {timezone_name}",
        ) from exc


async def _resolve_webhook_integration(
    db: DbSession,
    caller: "Caller",
    source: EventSource,
    adapter: Any,
    integration_id: UUID | None,
) -> Any | None:
    """Resolve the auth object an adapter's subscribe/unsubscribe call needs."""
    from src.services.webhooks.auth import (
        build_webhook_integration_credentials,
        resolve_webhook_integration_auth,
    )

    if integration_id is None:
        return None
    credentials = await build_webhook_integration_credentials(
        db, caller, integration_id, source.organization_id
    )
    return await resolve_webhook_integration_auth(credentials)


async def _resubscribe_webhook_on_change(
    db: DbSession,
    caller: "Caller",
    source: EventSource,
    ws: WebhookSource,
    adapter: Any,
    new_integration_id: UUID | None,
) -> None:
    """Swap the provider subscription when the adapter/integration/config changed.

    Subscribes with the NEW adapter/integration/config FIRST, before touching
    any existing state or unsubscribing the old one. If the new subscribe
    call fails, this raises immediately — no ORM attribute has been mutated
    yet, so the request aborts with the DB unchanged (no half-applied state).
    Only after the new subscription succeeds do we best-effort unsubscribe
    the old one; a failure there is logged and does not fail the request,
    matching the existing ``resubscribe_provider`` lifecycle helper's
    tolerance for a provider that already dropped the old registration.
    """
    from src.services.webhooks.registry import get_adapter_registry
    from src.services.webhooks.signing_secret import carry_signing_secret, uses_signing_secret

    new_integration = await _resolve_webhook_integration(
        db, caller, source, adapter, new_integration_id
    )
    try:
        subscribe_result = await adapter.subscribe(
            callback_url=_build_public_callback_url(source.id),
            config=ws.config or {},
            integration=new_integration,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to subscribe the updated webhook with the provider: {exc}",
        ) from exc

    old_adapter = get_adapter_registry().get(ws.adapter_name) if ws.adapter_name else None
    if old_adapter is not None and ws.external_id:
        try:
            old_integration = await _resolve_webhook_integration(
                db, caller, source, old_adapter, ws.integration_id
            )
            await old_adapter.unsubscribe(
                external_id=ws.external_id,
                state=ws.state or {},
                integration=old_integration,
            )
        except Exception as exc:
            logger.warning(
                "Failed to unsubscribe the previous webhook during update: %s", exc
            )

    ws.external_id = subscribe_result.external_id
    # The stored signing secret outlives the provider registration, unless the
    # new adapter has no use for one.
    ws.state = (
        carry_signing_secret(ws.state, subscribe_result.state)
        if uses_signing_secret(adapter)
        else subscribe_result.state
    )
    ws.expires_at = subscribe_result.expires_at
    source.error_message = None


@router.get(
    "/adapters",
    response_model=WebhookAdapterListResponse,
    summary="List available webhook adapters",
    description="List all available webhook adapters and their configuration schemas (Platform admin only).",
**operation_route("events.webhook_adapters.list"))
async def list_adapters(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> WebhookAdapterListResponse:
    """List all available webhook adapters."""
    from src.services.webhooks.registry import get_adapter_registry

    await _require_event_target(db, user, None, "events.read")
    registry = get_adapter_registry()
    adapters_info = registry.list_adapters()

    return WebhookAdapterListResponse(
        adapters=[WebhookAdapterInfo(**info) for info in adapters_info]
    )


@router.post(
    "/adapters/{adapter_name}/dynamic-values",
    response_model=DynamicValuesResponse,
    summary="Get dynamic values for adapter config",
    description="Fetch dynamic options for a config field with x-dynamic-values (Platform admin only).",
)
async def get_dynamic_values(
    adapter_name: str,
    request: DynamicValuesRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> DynamicValuesResponse:
    """
    Fetch dynamic values for adapter configuration fields.

    This endpoint is called by the UI to populate dropdowns for config fields
    that have x-dynamic-values defined in their config_schema. Similar to
    Power Automate's x-ms-dynamic-values pattern.

    The adapter's get_dynamic_values method is called with:
    - operation: The operation name from x-dynamic-values.operation
    - integration: OAuth integration (if integration_id provided)
    - current_config: Values selected so far (for dependent fields)

    Returns a list of option objects that the UI uses to populate dropdowns.
    """
    from src.core.log_safety import log_safe
    from src.services.webhooks.auth import (
        build_webhook_integration_credentials,
        resolve_webhook_integration_auth,
    )
    from src.services.webhooks.registry import get_adapter_registry

    caller = await _require_event_target(
        db, user, request.organization_id, "events.readwrite"
    )
    # Get adapter
    registry = get_adapter_registry()
    adapter = registry.get(adapter_name)

    if not adapter:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Unknown adapter: {adapter_name}",
        )

    # Resolve organization-scoped OAuth credentials if the adapter needs them.
    integration = None
    if request.integration_id:
        try:
            credentials = await build_webhook_integration_credentials(
                db,
                caller,
                request.integration_id,
                request.organization_id,
            )
            integration = await resolve_webhook_integration_auth(credentials)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(e),
            ) from e

    # Call adapter's get_dynamic_values
    try:
        items = await adapter.get_dynamic_values(
            operation=request.operation,
            integration=integration,
            current_config=request.current_config,
        )
        return DynamicValuesResponse(items=items)

    except NotImplementedError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.exception(
            f"Failed to get dynamic values for {log_safe(adapter_name)}/{log_safe(request.operation)}: {log_safe(e)}",
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to fetch dynamic values: {e}",
        )


# =============================================================================
# Event Sources
# =============================================================================


@router.get(
    "/sources",
    response_model=EventSourceListResponse,
    summary="List event sources",
    description="List all event sources (Platform admin only).",
**operation_route("events.sources.list"))
async def list_sources(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    source_type: EventSourceType | None = Query(
        None, description="Filter by source type"
    ),
    organization_id: UUID | None = Query(None, description="Filter by organization"),
    scope: str | None = Query(None, description="Filter scope: 'global' for global-only, omit for all"),
    limit: int = Query(100, ge=1, le=1000, description="Max results"),
    offset: int = Query(0, ge=0, description="Skip results"),
) -> EventSourceListResponse:
    """
    List event sources (Platform admin only).

    Filtering:
    - No scope/organization_id: show ALL sources
    - scope=global: show only global (no org) sources
    - organization_id=<uuid>: show that org's sources + global
    """
    from src.repositories.events import EventRepository, EventSubscriptionRepository
    from src.services.authorization.enforce import (
        load_caller,
        permitted_organizations,
        require_permission,
        user_reach,
    )

    caller = await load_caller(db, user)
    conditions = []
    if scope == "global":
        if not user_reach(caller).covers(None):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
        require_permission(caller, "events.read", None)
        conditions.append(EventSource.organization_id.is_(None))
    elif organization_id:
        if not user_reach(caller).covers(organization_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
        require_permission(caller, "events.read", organization_id)
        conditions.append(EventSource.organization_id == organization_id)
    else:
        reach_filter = user_reach(caller).where(EventSource.organization_id)
        if reach_filter is not None:
            conditions.append(reach_filter)
        permission_filter = permitted_organizations(caller, "events.read").where(
            EventSource.organization_id
        )
        if permission_filter is not None:
            conditions.append(permission_filter)

    if source_type is not None:
        conditions.append(EventSource.source_type == source_type)
    statement = select(EventSource).options(
        joinedload(EventSource.webhook_source),
        joinedload(EventSource.schedule_source),
        joinedload(EventSource.organization),
    ).where(*conditions)
    sources = (
        await db.execute(statement.order_by(EventSource.name).limit(limit).offset(offset))
    ).unique().scalars().all()
    total = await db.scalar(select(func.count(EventSource.id)).where(*conditions)) or 0

    # A single source needs the same two counts as a detail read, without grouping.
    if len(sources) < 2:
        items = [await _build_event_source_response(source, db) for source in sources]
        return EventSourceListResponse(items=items, total=total)

    source_ids = [source.id for source in sources]
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    subscriptions = await EventSubscriptionRepository(db).count_active_by_sources(source_ids)
    recent_events = await EventRepository(db).count_recent_by_sources(source_ids, since=since)
    items = [
        await _format_event_source_response(
            source,
            subscription_count=subscriptions.get(source.id, 0),
            event_count_24h=recent_events.get(source.id, 0),
        )
        for source in sources
    ]

    return EventSourceListResponse(items=items, total=total)


@router.post(
    "/sources",
    response_model=EventSourceSecretResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create event source",
    description=(
        "Create a new event source (Platform admin only). A webhook signing "
        "secret supplied as webhook.config.secret is returned once, in raw_secret."
    ),
**operation_route("events.sources.create"))
async def create_source(
    request: EventSourceCreate,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventSourceSecretResponse:
    """
    Create a new event source.

    For webhooks, this will:
    1. Generate a unique callback URL
    2. Call the adapter's subscribe method (if needed)
    3. Store the webhook configuration, and the signing secret encrypted
    """
    from shared.scope_resolver import UNSET, resolve_effective_scope
    from src.services.audit import emit_audit
    from src.services.authorization.enforce import (
        load_caller,
        require_permission,
        user_reach,
    )
    from src.services.events.validation import validate_topic
    from src.services.webhooks.auth import (
        build_webhook_integration_credentials,
        resolve_webhook_integration_auth,
    )
    from src.services.webhooks.registry import get_adapter_registry
    from src.services.webhooks.signing_secret import with_signing_secret

    now = datetime.now(timezone.utc)

    # Validate topic sources
    if request.source_type == EventSourceType.TOPIC:
        if not request.event_type:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="event_type is required for topic sources",
            )
        try:
            validate_topic(request.event_type)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            )
        if request.webhook is not None or request.schedule is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Topic sources cannot include webhook or schedule configuration",
            )
    elif request.event_type is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="event_type is only valid for topic sources",
        )
    if request.source_type == EventSourceType.WEBHOOK and request.schedule is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Webhook sources cannot include schedule configuration",
        )
    if request.source_type == EventSourceType.SCHEDULE and request.webhook is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Schedule sources cannot include webhook configuration",
        )

    # Org targeting follows the unified --org standard. An omitted scope uses
    # verified runtime scope when present, otherwise the original user's home;
    # it never derives authority from the effect actor in ``ctx``.
    caller = await load_caller(db, user)
    if "organization_id" in request.model_fields_set:
        target_org_id = request.organization_id
    else:
        target_org_id = resolve_effective_scope(caller=caller, requested_scope=UNSET)
    await _validate_target_organization(db, target_org_id)
    if not user_reach(caller).covers(target_org_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Organization not found")
    require_permission(caller, "events.readwrite", target_org_id)

    # Create base event source
    source = EventSource(
        name=request.name,
        source_type=request.source_type,
        event_type=request.event_type if request.source_type == EventSourceType.TOPIC else None,
        organization_id=target_org_id,
        is_active=True,
        created_by=ctx.user.email,
        created_at=now,
        updated_at=now,
    )
    db.add(source)
    await db.flush()

    signing_secret: str | None = None

    # Handle webhook-specific configuration
    if request.source_type == EventSourceType.WEBHOOK:
        if not request.webhook:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Webhook configuration required for webhook source type",
            )

        # Get adapter
        adapter_name = request.webhook.adapter_name
        adapter = get_adapter_registry().get(adapter_name)
        if not adapter:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unknown adapter: {adapter_name}",
            )
        config, _, signing_secret = _split_webhook_secret(request.webhook.config, adapter)

        # Validate integration if required
        integration = None
        if request.webhook.integration_id:
            if await db.get(Integration, request.webhook.integration_id) is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Integration not found",
                )
        if adapter.requires_integration:
            if not request.webhook.integration_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Adapter '{adapter_name}' requires integration",
                )
            try:
                credentials = await build_webhook_integration_credentials(
                    db,
                    caller,
                    request.webhook.integration_id,
                    target_org_id,
                )
                integration = await resolve_webhook_integration_auth(credentials)
            except ValueError as e:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=str(e),
                ) from e

        # Create webhook source record
        webhook_source = WebhookSource(
            event_source_id=source.id,
            adapter_name=adapter_name,
            integration_id=request.webhook.integration_id,
            config=config,
            rate_limit_per_minute=request.webhook.rate_limit_per_minute,
            rate_limit_window_seconds=request.webhook.rate_limit_window_seconds,
            rate_limit_enabled=request.webhook.rate_limit_enabled,
            created_at=now,
            updated_at=now,
        )
        db.add(webhook_source)
        await db.flush()

        # Graph validates the callback synchronously while creating a
        # subscription. Commit the local source first so that validation's
        # separate request can resolve it. If provider setup fails, remove the
        # provisional source below so the create operation remains clean from
        # the caller's perspective.
        await db.commit()

        # Call adapter subscribe (for external subscriptions)
        callback_url = _build_public_callback_url(source.id)
        try:
            result = await adapter.subscribe(
                callback_url=callback_url,
                config=config,
                integration=integration,
            )

            webhook_source.external_id = result.external_id
            webhook_source.state = with_signing_secret(result.state, signing_secret)
            webhook_source.expires_at = result.expires_at

        except Exception as e:
            logger.exception(f"Failed to subscribe webhook: {e}", exc_info=True)
            await db.delete(source)
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to create provider subscription: {e}",
            ) from e

        await db.flush()

    # Handle schedule-specific configuration
    if request.source_type == EventSourceType.SCHEDULE:
        if not request.schedule:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Schedule configuration required for schedule source type",
            )
        _validate_schedule_config(request.schedule.cron_expression, request.schedule.timezone)

        # Create schedule source record
        schedule_source = ScheduleSource(
            event_source_id=source.id,
            cron_expression=request.schedule.cron_expression,
            timezone=request.schedule.timezone,
            enabled=request.schedule.enabled,
            overlap_policy=request.schedule.overlap_policy,
            created_at=now,
            updated_at=now,
        )
        db.add(schedule_source)
        await db.flush()

    # Reload with relationships
    result = await db.execute(
        select(EventSource)
        .options(
            joinedload(EventSource.webhook_source).joinedload(
                WebhookSource.integration
            ),
            joinedload(EventSource.schedule_source),
            joinedload(EventSource.organization),
        )
        .where(EventSource.id == source.id)
    )
    source = result.unique().scalar_one()

    logger.info(f"Created event source {source.id}: {source.name}")

    await emit_audit(
        db,
        "event_source.create",
        resource_type="event_source",
        resource_id=source.id,
        details={
            "name": source.name,
            "source_type": source.source_type.value,
            "organization_id": (
                str(source.organization_id) if source.organization_id else None
            ),
        },
    )

    show_secret = not (source.webhook_source and source.webhook_source.adapter_name == "generic"
                       and (source.webhook_source.config or {}).get("header_auth", False) is not False)
    return await _build_event_source_secret_response(source, db, signing_secret if show_secret else None)


@router.get(
    "/sources/{source_id}",
    response_model=EventSourceResponse,
    summary="Get event source",
    description="Get a specific event source by ID (Platform admin only).",
**operation_route("events.sources.get"))
async def get_source(
    source_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventSourceResponse:
    """Get event source by ID (Platform admin only)."""
    from src.repositories.events import EventSourceRepository

    repo = EventSourceRepository(db)
    source = await repo.get_by_id_with_details(source_id)

    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    await _require_event_source(db, user, source, "events.read")

    return await _build_event_source_response(source, db)


@router.patch(
    "/sources/{source_id}",
    response_model=EventSourceResponse,
    summary="Update event source",
    description="Update an event source (Platform admin only).",
**operation_route("events.sources.update"))
async def update_source(
    source_id: UUID,
    request: EventSourceUpdate,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventSourceResponse:
    """Update an event source."""
    from src.core.log_safety import log_safe
    from src.repositories.events import EventSourceRepository
    from src.services.audit import emit_audit
    from src.services.solutions.guard import assert_not_solution_managed
    from src.services.webhooks.registry import get_adapter_registry
    from src.services.webhooks.signing_secret import with_signing_secret

    repo = EventSourceRepository(db)
    source = await repo.get_by_id_with_details(source_id)

    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    caller = await _require_event_source(db, user, source, "events.readwrite")

    # Solution-managed triggers are deploy-owned and read-only on the platform
    # (the deploy path is the only writer). Refuse with a clean 409 before
    # mutating, rather than letting the before_flush backstop raise a 500.
    assert_not_solution_managed(source)

    if request.webhook is not None and source.source_type != EventSourceType.WEBHOOK:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Webhook configuration is only valid for webhook sources",
        )
    if request.schedule is not None and source.source_type != EventSourceType.SCHEDULE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Schedule configuration is only valid for schedule sources",
        )

    # Update basic fields
    if request.name is not None:
        source.name = request.name
    if request.is_active is not None:
        source.is_active = request.is_active
        # Clear error message when reactivating
        if request.is_active:
            source.error_message = None

    if "organization_id" in request.model_fields_set:
        await _validate_target_organization(db, request.organization_id)
        await _require_event_target(db, user, request.organization_id, "events.readwrite")
        await _validate_rescoped_subscriptions(source, request.organization_id)
        source.organization_id = request.organization_id

    source.updated_at = datetime.now(timezone.utc)

    # Update webhook-specific fields
    if request.webhook and source.webhook_source:
        ws = source.webhook_source
        webhook_fields = request.webhook.model_fields_set
        secret_sent = False
        signing_secret: str | None = None

        desired_adapter_name = (
            request.webhook.adapter_name
            if "adapter_name" in webhook_fields
            else ws.adapter_name
        )
        desired_integration_id = (
            request.webhook.integration_id
            if "integration_id" in webhook_fields
            else ws.integration_id
        )
        adapter_changed = webhook_fields.intersection(
            {"adapter_name", "integration_id", "config"}
        )
        if adapter_changed:
            adapter = get_adapter_registry().get(desired_adapter_name)
            if adapter is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Unknown adapter: {desired_adapter_name}",
                )
            if "config" in webhook_fields:
                # Absent "secret" keeps the stored secret; a value replaces it
                # and an empty one clears it, after the resubscribe below.
                ws.config, secret_sent, signing_secret = _split_webhook_secret(
                    request.webhook.config, adapter
                )
            if desired_integration_id is not None:
                if await db.get(Integration, desired_integration_id) is None:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Integration not found",
                    )
            if adapter.requires_integration and desired_integration_id is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"Adapter '{desired_adapter_name}' requires integration",
                )
            # Subscribes the new adapter/integration/config first, THEN
            # unsubscribes the old one on success. See
            # ``_resubscribe_webhook_on_change`` for why this order matters:
            # a provider failure on the new subscribe leaves the DB
            # untouched (no ORM attribute is mutated before that call).
            await _resubscribe_webhook_on_change(
                db, caller, source, ws, adapter, desired_integration_id
            )
            if secret_sent:
                ws.state = with_signing_secret(ws.state, signing_secret)

        ws.adapter_name = desired_adapter_name
        ws.integration_id = desired_integration_id
        if "rate_limit_per_minute" in webhook_fields:
            ws.rate_limit_per_minute = request.webhook.rate_limit_per_minute
        if "rate_limit_window_seconds" in webhook_fields:
            ws.rate_limit_window_seconds = request.webhook.rate_limit_window_seconds
        if "rate_limit_enabled" in webhook_fields:
            ws.rate_limit_enabled = request.webhook.rate_limit_enabled
        ws.updated_at = datetime.now(timezone.utc)

    # Update schedule-specific fields
    if request.schedule and source.schedule_source:
        ss = source.schedule_source
        next_cron = request.schedule.cron_expression or ss.cron_expression
        next_timezone = request.schedule.timezone or ss.timezone
        _validate_schedule_config(next_cron, next_timezone)
        if request.schedule.cron_expression is not None:
            ss.cron_expression = request.schedule.cron_expression
        if request.schedule.timezone is not None:
            ss.timezone = request.schedule.timezone
        if request.schedule.enabled is not None:
            ss.enabled = request.schedule.enabled
        if request.schedule.overlap_policy is not None:
            ss.overlap_policy = request.schedule.overlap_policy
        ss.updated_at = datetime.now(timezone.utc)

    await db.flush()

    # Reload with relationships
    result = await db.execute(
        select(EventSource)
        .options(
            joinedload(EventSource.webhook_source).joinedload(
                WebhookSource.integration
            ),
            joinedload(EventSource.schedule_source),
            joinedload(EventSource.organization),
        )
        .where(EventSource.id == source_id)
    )
    source = result.unique().scalar_one()

    logger.info(f"Updated event source {log_safe(source_id)}")

    await emit_audit(
        db,
        "event_source.update",
        resource_type="event_source",
        resource_id=source.id,
        details={"name": source.name, "fields": sorted(request.model_fields_set)},
    )

    return await _build_event_source_response(source, db)


@router.post(
    "/sources/{source_id}/resubscribe",
    response_model=EventSourceResponse,
    summary="Recreate an event source provider subscription",
    description="Replace the external webhook registration while preserving the Bifrost event source.",
)
async def resubscribe_source(
    source_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventSourceResponse:
    """Replace an external provider subscription for a webhook source."""
    from src.core.log_safety import log_safe
    from src.repositories.events import EventSourceRepository
    from src.services.webhooks.lifecycle import resubscribe_provider

    repo = EventSourceRepository(db)
    source = await repo.get_by_id_with_details(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    caller = await _require_event_source(db, user, source, "events.readwrite")

    from src.services.solutions.guard import assert_not_solution_managed

    assert_not_solution_managed(source)
    if source.source_type != EventSourceType.WEBHOOK or not source.webhook_source:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only provider-managed webhook sources can be resubscribed",
        )

    try:
        await resubscribe_provider(
            db,
            caller,
            source,
            _build_public_callback_url(source.id),
        )
    except Exception as exc:
        logger.exception(
            "Failed to resubscribe webhook %s: %s",
            log_safe(source_id),
            log_safe(exc),
            exc_info=True,
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to recreate provider subscription: {exc}",
        ) from exc

    source = await repo.get_by_id_with_details(source_id)
    if source is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found after resubscription",
        )
    return await _build_event_source_response(source, db)


@router.post(
    "/sources/{source_id}/rotate-secret",
    response_model=EventSourceSecretResponse,
    summary="Rotate a webhook source's signing secret",
    description=(
        "Replace the HMAC signing secret with a supplied or generated one. The "
        "response returns the new secret once, in raw_secret; no later call "
        "returns it (Platform admin only)."
    ),
)
async def rotate_source_secret(
    source_id: UUID,
    request: WebhookSecretRotate,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventSourceSecretResponse:
    """Set a new signing secret on a webhook source.

    No Solution bundle carries the secret, and deploy keeps the stored one, so
    Solution-managed sources may rotate it too.
    """
    from src.repositories.events import EventSourceRepository
    from src.services.audit import emit_audit
    from src.services.webhooks.registry import get_adapter_registry
    from src.services.webhooks.signing_secret import (
        generate_signing_secret,
        uses_signing_secret,
        with_signing_secret,
    )

    repo = EventSourceRepository(db)
    source = await repo.get_by_id_with_details(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    await _require_event_source(db, user, source, "events.readwrite")
    ws = source.webhook_source
    adapter = get_adapter_registry().get(ws.adapter_name) if ws else None
    if ws is None or adapter is None or not uses_signing_secret(adapter):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only webhook sources whose adapter verifies a signing secret can rotate it",
        )

    header_auth = ws.adapter_name == "generic" and (ws.config or {}).get("header_auth") is True
    if header_auth and not request.secret:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Provide the complete expected header value to set the authentication token",
        )

    signing_secret = request.secret or generate_signing_secret()
    ws.state = with_signing_secret(ws.state, signing_secret)
    ws.updated_at = datetime.now(timezone.utc)
    await db.flush()

    await emit_audit(
        db,
        "event_source.rotate_secret",
        resource_type="event_source",
        resource_id=source.id,
        details={"name": source.name, "generated": request.secret is None},
    )

    return await _build_event_source_secret_response(source, db, None if header_auth else signing_secret)


@router.delete(
    "/sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete event source",
    description="Permanently delete an event source and all its subscriptions, events, and deliveries (Platform admin only).",
**operation_route("events.sources.delete"))
async def delete_source(
    source_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> None:
    """
    Permanently delete an event source.

    This will:
    1. Call adapter unsubscribe (for external subscriptions)
    2. Delete the source and cascade to subscriptions, events, and deliveries
    """
    from src.core.error_messages import format_exception_message
    from src.core.log_safety import log_safe
    from src.repositories.events import EventSourceRepository
    from src.services.audit import emit_audit
    from src.services.solutions.guard import assert_not_solution_managed
    from src.services.webhooks.lifecycle import unsubscribe_provider

    repo = EventSourceRepository(db)
    source = await repo.get_by_id_with_details(source_id)

    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    caller = await _require_event_source(db, user, source, "events.readwrite")

    # Solution-managed triggers are deploy-owned — uninstall removes them, not
    # this endpoint. Refuse with a clean 409 (the DELETE cascade would otherwise
    # strip a managed source's deploy-owned rows outside deploy).
    assert_not_solution_managed(source)

    # Confirm provider cleanup before deleting the local source. Retaining the
    # local record on failure keeps the orphan visible and retryable.
    if source.source_type == EventSourceType.WEBHOOK and source.webhook_source:
        try:
            await unsubscribe_provider(db, caller, source)
        except Exception as exc:
            error_message = format_exception_message(
                exc,
                context="deleting the provider subscription",
            )
            source.error_message = f"Provider deletion failed: {error_message}"
            source.updated_at = datetime.now(timezone.utc)
            await db.commit()
            logger.exception(
                "Refusing to delete webhook %s because provider cleanup failed: %s",
                log_safe(source_id),
                log_safe(error_message),
                exc_info=True,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=(
                    "The provider subscription could not be deleted. The Bifrost "
                    f"event source was retained so you can retry: {error_message}"
                ),
            ) from exc

    source_name = source.name
    await db.delete(source)
    await db.flush()

    logger.info(f"Deleted event source {log_safe(source_id)}")

    await emit_audit(
        db,
        "event_source.delete",
        resource_type="event_source",
        resource_id=source_id,
        details={"name": source_name},
    )


# =============================================================================
# Event Subscriptions
# =============================================================================


@router.get(
    "/sources/{source_id}/subscriptions",
    response_model=EventSubscriptionListResponse,
    summary="List subscriptions",
    description="List subscriptions for an event source (Platform admin only).",
**operation_route("events.subscriptions.list"))
async def list_subscriptions(
    source_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    limit: int = Query(100, ge=1, le=1000, description="Max results"),
    offset: int = Query(0, ge=0, description="Skip results"),
) -> EventSubscriptionListResponse:
    """List subscriptions for an event source (Platform admin only)."""
    from src.repositories.events import EventSourceRepository, EventSubscriptionRepository

    # Verify source exists
    source_repo = EventSourceRepository(db)
    source = await source_repo.get_by_id(source_id)

    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    await _require_event_source(db, user, source, "events.read")

    # Get subscriptions
    sub_repo = EventSubscriptionRepository(db)
    subscriptions = await sub_repo.get_by_source(source_id, active_only=False)

    total = await sub_repo.count_by_source(source_id, active_only=False)

    items = [await _build_event_subscription_response(s, db) for s in subscriptions]

    return EventSubscriptionListResponse(items=items, total=total)


@router.post(
    "/sources/{source_id}/subscriptions",
    response_model=EventSubscriptionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create subscription",
    description="Create a subscription to an event source (Platform admin only).",
**operation_route("events.subscriptions.create"))
async def create_subscription(
    source_id: UUID,
    request: EventSubscriptionCreate,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventSubscriptionResponse:
    """Create a subscription to an event source."""
    from src.core.log_safety import log_safe
    from src.repositories.events import EventSourceRepository
    from src.services.audit import emit_audit
    from src.services.authorization.enforce import Caller, user_reach

    now = datetime.now(timezone.utc)

    # Verify source exists
    source_repo = EventSourceRepository(db)
    source = await source_repo.get_by_id(source_id)

    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    caller = await _require_event_source(db, user, source, "events.readwrite")

    # Target existence, active/type, cross-org scope, and duplicate checks.
    _, target = await _validate_subscription_target(db, source, request)
    if not user_reach(caller).covers(target.organization_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Subscription target not found")
    if request.target_type == "workflow":
        from dataclasses import replace
        from src.repositories.workflows import WorkflowRepository

        unelevated = Caller(replace(caller.principal, runtime_authority=None), caller.ctx)
        if await WorkflowRepository(
            db, unelevated.ctx.home_organization_id if unelevated.ctx else None, caller=unelevated
        ).get(id=target.id) is None:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Workflow is not available")
        if target.run_identity_id is not None:
            from src.services.identities import require_delegation
            from shared.run_lineage import identity_lineage

            if target.run_identity_id != (
                await identity_lineage(db, target.organization_id)
            ).run_user_id:
                await require_delegation(db, unelevated, target.run_identity_id)
    else:
        from src.services.authorization.agent_runtime import authorize_agent_execution

        try:
            await authorize_agent_execution(db, caller, target.id)
        except Exception as exc:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Agent is not available") from exc

    subscription = EventSubscription(
        event_source_id=source_id,
        target_type=request.target_type,
        workflow_id=request.workflow_id,
        agent_id=request.agent_id,
        event_type=request.event_type,
        filter_expression=request.filter_expression,
        input_mapping=request.input_mapping,
        is_active=True,
        created_by=ctx.user.email,
        created_at=now,
        updated_at=now,
    )
    db.add(subscription)
    await db.flush()

    # Reload with workflow and agent relationships
    result = await db.execute(
        select(EventSubscription)
        .options(joinedload(EventSubscription.workflow), joinedload(EventSubscription.agent))
        .where(EventSubscription.id == subscription.id)
    )
    subscription = result.unique().scalar_one()

    logger.info(f"Created subscription {subscription.id} for source {log_safe(source_id)}")

    await emit_audit(
        db,
        "event_subscription.create",
        resource_type="event_subscription",
        resource_id=subscription.id,
        details={
            "event_source_id": str(source_id),
            "target_type": subscription.target_type,
        },
    )

    return await _build_event_subscription_response(subscription, db)


@router.patch(
    "/sources/{source_id}/subscriptions/{subscription_id}",
    response_model=EventSubscriptionResponse,
    summary="Update subscription",
    description="Update an event subscription (Platform admin only).",
**operation_route("events.subscriptions.update"))
async def update_subscription(
    source_id: UUID,
    subscription_id: UUID,
    request: EventSubscriptionUpdate,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventSubscriptionResponse:
    """Update an event subscription."""
    from src.core.log_safety import log_safe
    from src.repositories.events import EventSourceRepository
    from src.services.audit import emit_audit
    from src.services.solutions.guard import assert_not_solution_managed

    # Verify source exists
    source_repo = EventSourceRepository(db)
    source = await source_repo.get_by_id(source_id)

    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    await _require_event_source(db, user, source, "events.readwrite")

    # Get subscription
    result = await db.execute(
        select(EventSubscription)
        .options(joinedload(EventSubscription.workflow))
        .where(
            EventSubscription.id == subscription_id,
            EventSubscription.event_source_id == source_id,
        )
    )
    subscription = result.unique().scalar_one_or_none()

    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found",
        )

    # Solution-managed subscriptions are deploy-owned, read-only here.
    assert_not_solution_managed(subscription)

    # Update fields - use model_fields_set to distinguish "not provided" from "set to null"
    if "event_type" in request.model_fields_set:
        subscription.event_type = request.event_type
    if "filter_expression" in request.model_fields_set:
        subscription.filter_expression = request.filter_expression
    if "is_active" in request.model_fields_set and request.is_active is not None:
        subscription.is_active = request.is_active
    if "input_mapping" in request.model_fields_set:
        subscription.input_mapping = request.input_mapping

    subscription.updated_at = datetime.now(timezone.utc)

    await db.flush()

    logger.info(f"Updated subscription {log_safe(subscription_id)}")

    await emit_audit(
        db,
        "event_subscription.update",
        resource_type="event_subscription",
        resource_id=subscription.id,
        details={"fields": sorted(request.model_fields_set)},
    )

    return await _build_event_subscription_response(subscription, db)


@router.delete(
    "/sources/{source_id}/subscriptions/{subscription_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete subscription",
    description="Permanently delete an event subscription (Platform admin only).",
**operation_route("events.subscriptions.delete"))
async def delete_subscription(
    source_id: UUID,
    subscription_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> None:
    """Permanently delete an event subscription."""
    from src.core.log_safety import log_safe
    from src.repositories.events import EventSourceRepository
    from src.services.audit import emit_audit
    from src.services.solutions.guard import assert_not_solution_managed

    # Verify source exists
    source_repo = EventSourceRepository(db)
    source = await source_repo.get_by_id(source_id)

    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    await _require_event_source(db, user, source, "events.readwrite")

    # Get subscription
    result = await db.execute(
        select(EventSubscription).where(
            EventSubscription.id == subscription_id,
            EventSubscription.event_source_id == source_id,
        )
    )
    subscription = result.scalar_one_or_none()

    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found",
        )

    # Solution-managed subscriptions are deploy-owned, read-only here.
    assert_not_solution_managed(subscription)

    await db.delete(subscription)
    await db.flush()

    logger.info(f"Deleted subscription {log_safe(subscription_id)}")

    await emit_audit(
        db,
        "event_subscription.delete",
        resource_type="event_subscription",
        resource_id=subscription_id,
        details={"event_source_id": str(source_id)},
    )


@router.get(
    "/sources/{source_id}/subscriptions/{subscription_id}",
    response_model=EventSubscriptionResponse,
    summary="Get subscription",
    description="Get a specific event subscription by ID (Platform admin only).",
**operation_route("events.subscriptions.get"))
async def get_subscription(
    source_id: UUID,
    subscription_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventSubscriptionResponse:
    """Get a single Event Subscription by ID (platform admin only)."""
    from src.repositories.events import EventSourceRepository

    source_repo = EventSourceRepository(db)
    source = await source_repo.get_by_id(source_id)
    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    await _require_event_source(db, user, source, "events.read")

    result = await db.execute(
        select(EventSubscription)
        .options(joinedload(EventSubscription.workflow), joinedload(EventSubscription.agent))
        .where(
            EventSubscription.id == subscription_id,
            EventSubscription.event_source_id == source_id,
        )
    )
    subscription = result.unique().scalar_one_or_none()
    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found",
        )

    return await _build_event_subscription_response(subscription, db)


# =============================================================================
# Events
# =============================================================================


@router.get(
    "/sources/{source_id}/events",
    response_model=EventListResponse,
    summary="List events",
    description="List events for an event source with optional filters (Platform admin only).",
)
async def list_events(
    source_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    event_status: str | None = Query(
        None,
        alias="status",
        description="Filter by status (received, processing, completed, failed)",
    ),
    event_type: str | None = Query(None, description="Filter by event type"),
    since: UtcQueryDatetime | None = Query(
        None, description="Earliest event time (inclusive, UTC if no offset is supplied)"
    ),
    until: UtcQueryDatetime | None = Query(
        None, description="Latest event time (inclusive, UTC if no offset is supplied)"
    ),
    limit: int = Query(100, ge=1, le=1000, description="Max results"),
    offset: int = Query(0, ge=0, description="Skip results"),
) -> EventListResponse:
    """List events for an event source with optional filters (Platform admin only)."""
    from src.models.enums import EventStatus
    from src.repositories.events import (
        EventDeliveryRepository,
        EventRepository,
        EventSourceRepository,
    )

    # Verify source exists
    source_repo = EventSourceRepository(db)
    source = await source_repo.get_by_id(source_id)

    if not source:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event source not found",
        )
    await _require_event_source(db, user, source, "events.read")

    # Parse status filter
    status_enum = None
    if event_status:
        try:
            status_enum = EventStatus(event_status)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid status: {event_status}. Valid values: received, processing, completed, failed",
            )

    # Get events with filters
    event_repo = EventRepository(db)
    events = await event_repo.get_by_source(
        source_id,
        status=status_enum,
        event_type=event_type,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )
    total = await event_repo.count_by_source(
        source_id,
        status=status_enum,
        event_type=event_type,
        since=since,
        until=until,
    )

    items = []
    for event in events:
        # Get delivery counts
        delivery_repo = EventDeliveryRepository(db)
        deliveries = await delivery_repo.get_by_event(event.id)
        total_deliveries = len(deliveries)
        success_count = sum(
            1 for d in deliveries if d.status == EventDeliveryStatus.SUCCESS
        )
        failed_count = sum(
            1 for d in deliveries if d.status == EventDeliveryStatus.FAILED
        )

        items.append(
            EventResponse(
                id=event.id,
                event_source_id=event.event_source_id,
                event_source_name=source.name,
                event_type=event.event_type,
                received_at=event.received_at,
                headers=event.headers,
                data=event.data,
                source_ip=event.source_ip,
                status=event.status,
                delivery_count=total_deliveries,
                success_count=success_count,
                failed_count=failed_count,
                created_at=event.created_at,
            )
        )

    return EventListResponse(items=items, total=total)


@router.post(
    "/emit",
    response_model=EmitEventResponse,
    summary="Emit a topic event",
    description="Publish an event to a topic. All subscriptions on the matching topic source will be triggered.",
)
async def emit_topic_event(
    request: EmitEventRequest,
    ctx: Context,
    user: CurrentActiveUser,
) -> EmitEventResponse:
    """Emit a topic event and return the event_id and subscriber count."""
    from shared.event_emission import (
        EventEmissionCaller,
        EventEmissionError,
        emit_topic_event as emit_topic_service,
    )

    caller = EventEmissionCaller.from_context(ctx, user)
    try:
        return await emit_topic_service(caller, request)
    except EventEmissionError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.detail,
        ) from exc


@router.get(
    "/topics",
    response_model=TopicsRegistryResponse,
    summary="List available topics",
    description="Returns curated topic suggestions and topics currently in use.",
)
async def list_topics(
    db: DbSession,
    user: CurrentActiveUser,
) -> TopicsRegistryResponse:
    """Return the curated topic registry plus topics currently in use."""
    from src.repositories.events import EventSourceRepository
    from src.services.events.registry import CURATED_TOPICS

    await _require_event_target(db, user, None, "events.read")
    source_repo = EventSourceRepository(db)
    in_use = await source_repo.get_distinct_topic_types()
    return TopicsRegistryResponse(
        curated=[TopicRegistryEntry(**entry) for entry in CURATED_TOPICS],
        in_use=in_use,
    )


@router.get(
    "/{event_id}",
    response_model=EventResponse,
    summary="Get event",
    description="Get a specific event by ID (Platform admin only).",
)
async def get_event(
    event_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventResponse:
    """Get event by ID (Platform admin only)."""
    from src.repositories.events import EventDeliveryRepository

    # Get event with source
    result = await db.execute(
        select(Event)
        .options(joinedload(Event.event_source))
        .where(Event.id == event_id)
    )
    event = result.unique().scalar_one_or_none()

    if not event:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found",
        )

    source = event.event_source
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    await _require_event_source(db, user, source, "events.read")

    # Get delivery counts
    delivery_repo = EventDeliveryRepository(db)
    deliveries = await delivery_repo.get_by_event(event_id)
    total_deliveries = len(deliveries)
    success_count = sum(
        1 for d in deliveries if d.status == EventDeliveryStatus.SUCCESS
    )
    failed_count = sum(1 for d in deliveries if d.status == EventDeliveryStatus.FAILED)

    return EventResponse(
        id=event.id,
        event_source_id=event.event_source_id,
        event_source_name=source.name if source else None,
        event_type=event.event_type,
        received_at=event.received_at,
        headers=event.headers,
        data=event.data,
        source_ip=event.source_ip,
        status=event.status,
        delivery_count=total_deliveries,
        success_count=success_count,
        failed_count=failed_count,
        created_at=event.created_at,
    )


# =============================================================================
# Event Deliveries
# =============================================================================


@router.get(
    "/{event_id}/deliveries",
    response_model=EventDeliveryListResponse,
    summary="List deliveries",
    description="List deliveries for an event, including undelivered subscriptions (Platform admin only).",
)
async def list_deliveries(
    event_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventDeliveryListResponse:
    """
    List deliveries for an event (Platform admin only).

    Includes both existing deliveries AND subscriptions that were added after
    the event arrived (shown as "not_delivered" status with null id).
    """
    from src.repositories.events import EventDeliveryRepository, EventSubscriptionRepository

    # Get event with event source
    result = await db.execute(
        select(Event)
        .options(joinedload(Event.event_source))
        .where(Event.id == event_id)
    )
    event = result.unique().scalar_one_or_none()

    if not event:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found",
        )
    if event.event_source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    await _require_event_source(db, user, event.event_source, "events.read")

    # Get existing deliveries
    delivery_repo = EventDeliveryRepository(db)
    deliveries = await delivery_repo.get_by_event(event_id)

    # Build set of subscription IDs that already have deliveries
    delivered_subscription_ids = {d.event_subscription_id for d in deliveries}

    items = []

    # Add existing deliveries
    for delivery in deliveries:
        sub = delivery.subscription
        target_type = (sub.target_type or "workflow") if sub else "workflow"
        agent = sub.agent if sub else None
        items.append(
            EventDeliveryResponse(
                id=delivery.id,
                event_id=delivery.event_id,
                event_subscription_id=delivery.event_subscription_id,
                workflow_id=delivery.workflow_id,
                workflow_name=delivery.workflow.name if delivery.workflow else None,
                target_type=target_type,
                agent_id=sub.agent_id if sub else None,
                agent_name=agent.name if agent else None,
                execution_id=delivery.execution_id,
                agent_run_id=delivery.agent_run_id,
                status=delivery.status.value
                if hasattr(delivery.status, "value")
                else delivery.status,
                error_message=delivery.error_message,
                attempt_count=delivery.attempt_count,
                next_retry_at=delivery.next_retry_at,
                completed_at=delivery.completed_at,
                created_at=delivery.created_at,
            )
        )

    # Get all active subscriptions for this event source that match the event type
    subscription_repo = EventSubscriptionRepository(db)
    all_subscriptions = await subscription_repo.get_active_for_event(
        source_id=event.event_source_id,
        event_type=event.event_type,
    )

    # Add "not_delivered" entries for subscriptions without deliveries
    for subscription in all_subscriptions:
        if subscription.id not in delivered_subscription_ids:
            sub_target_type = subscription.target_type or "workflow"
            sub_agent = subscription.agent
            items.append(
                EventDeliveryResponse(
                    id=None,  # No delivery exists
                    event_id=event_id,
                    event_subscription_id=subscription.id,
                    workflow_id=subscription.workflow_id,
                    workflow_name=subscription.workflow.name
                    if subscription.workflow
                    else None,
                    target_type=sub_target_type,
                    agent_id=subscription.agent_id,
                    agent_name=sub_agent.name if sub_agent else None,
                    execution_id=None,
                    agent_run_id=None,
                    status="not_delivered",
                    error_message=None,
                    attempt_count=0,
                    next_retry_at=None,
                    completed_at=None,
                    created_at=None,  # No delivery exists
                )
            )

    return EventDeliveryListResponse(items=items, total=len(items))


@router.post(
    "/{event_id}/deliveries",
    response_model=EventDeliveryResponse,
    summary="Create delivery",
    description="Create a delivery to send an existing event to a subscription (Platform admin only).",
    status_code=status.HTTP_201_CREATED,
)
async def create_delivery(
    event_id: UUID,
    request: CreateDeliveryRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> EventDeliveryResponse:
    """
    Create a delivery for an existing event and subscription.

    This allows retroactively sending an event to a subscription that was
    added after the event originally arrived.
    """
    import uuid
    from src.core.error_messages import format_exception_message
    from src.core.log_safety import log_safe
    from src.services.events.processor import EventProcessor, QueuedDeliveries

    # Get event
    result = await db.execute(
        select(Event)
        .options(joinedload(Event.event_source))
        .where(Event.id == event_id)
    )
    event = result.unique().scalar_one_or_none()

    if not event:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Event not found",
        )
    if event.event_source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    await _require_event_source(db, user, event.event_source, "events.readwrite")

    # Get subscription and verify it belongs to the same event source
    result = await db.execute(
        select(EventSubscription)
        .options(joinedload(EventSubscription.workflow))
        .where(EventSubscription.id == request.subscription_id)
    )
    subscription = result.unique().scalar_one_or_none()

    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found",
        )

    if subscription.event_source_id != event.event_source_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Subscription does not belong to this event's source",
        )

    # Check if delivery already exists
    existing = await db.execute(
        select(EventDelivery).where(
            EventDelivery.event_id == event_id,
            EventDelivery.event_subscription_id == request.subscription_id,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Delivery already exists for this event and subscription",
        )

    # Create delivery record
    delivery = EventDelivery(
        id=uuid.uuid4(),
        event_id=event_id,
        event_subscription_id=subscription.id,
        workflow_id=subscription.workflow_id,
        status=EventDeliveryStatus.PENDING,
    )
    db.add(delivery)
    await db.flush()

    # The run commits with this delivery and its record of the run. Only
    # this delivery is queued: other pending deliveries of the event belong
    # to whoever created them.
    processor = EventProcessor(db)
    queued = QueuedDeliveries()
    try:
        async with db.begin_nested():
            queued = await processor.queue_event_deliveries(
                event_id, delivery_ids={delivery.id}
            )
    except Exception as e:
        error_message = format_exception_message(
            e,
            context="queueing event delivery",
        )
        logger.exception(f"Failed to queue delivery: {error_message}", exc_info=True)
        delivery.status = EventDeliveryStatus.FAILED
        delivery.error_message = error_message
        await db.flush()
    await db.commit()
    await queued.hand_off()

    logger.info(
        f"Created delivery {delivery.id} for event {log_safe(event_id)} subscription {subscription.id}"
    )

    return EventDeliveryResponse(
        id=delivery.id,
        event_id=delivery.event_id,
        event_subscription_id=delivery.event_subscription_id,
        workflow_id=delivery.workflow_id,
        workflow_name=subscription.workflow.name if subscription.workflow else None,
        execution_id=delivery.execution_id,
        status=delivery.status.value
        if hasattr(delivery.status, "value")
        else delivery.status,
        error_message=delivery.error_message,
        attempt_count=delivery.attempt_count,
        next_retry_at=delivery.next_retry_at,
        completed_at=delivery.completed_at,
        created_at=delivery.created_at,
    )


@router.post(
    "/deliveries/{delivery_id}/retry",
    response_model=RetryDeliveryResponse,
    summary="Retry delivery",
    description="Retry a failed delivery (Platform admin only).",
)
async def retry_delivery(
    delivery_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
    request: RetryDeliveryRequest | None = None,
) -> RetryDeliveryResponse:
    """
    Retry a failed delivery.

    This will create a new workflow execution for the event.
    """
    from shared.event_deliveries import can_retry_delivery_status
    from src.core.log_safety import log_safe
    from src.services.events.processor import EventProcessor

    # Get delivery with event
    result = await db.execute(
        select(EventDelivery)
        .options(
            joinedload(EventDelivery.event).joinedload(Event.event_source),
            joinedload(EventDelivery.workflow),
        )
        .where(EventDelivery.id == delivery_id)
        # Claim before checking eligibility so two retries cannot both stage
        # independent runs for the same failed delivery.
        .with_for_update(of=EventDelivery)
    )
    delivery = result.unique().scalar_one_or_none()

    if not delivery:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Delivery not found",
        )
    if delivery.event is None or delivery.event.event_source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Delivery not found")
    await _require_event_source(db, user, delivery.event.event_source, "events.readwrite")

    # Only retry failed deliveries
    if not can_retry_delivery_status(delivery.status):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot retry delivery with status: {delivery.status}",
        )

    # Reset delivery status to pending
    processor = EventProcessor(db)
    message, queued = await processor.retry_delivery(delivery)
    await db.commit()
    await queued.hand_off()

    logger.info(f"Retried delivery {log_safe(delivery_id)}")

    return RetryDeliveryResponse(
        delivery_id=delivery_id,
        status=delivery.status.value,
        message=message,
    )
