"""
Hooks Router

Public webhook receiver endpoints for the Bifrost event system.
These endpoints do NOT require authentication - they are called by external services.

Security is handled by:
1. Unique, random callback paths
2. Adapter-specific validation (HMAC signatures, client state, etc.)
"""

import json
import logging

from fastapi import APIRouter, HTTPException, Request, Response, status
from fastapi.responses import PlainTextResponse

from src.core.client_address import client_address
from src.core.db_deps import DbSession
from src.core.log_safety import log_safe
from src.core.rate_limit import RateLimiter
from src.models.orm.events import WebhookSource
from src.services.events.processor import (
    EventProcessor,
    QueuedDeliveries,
    resolve_webhook_source,
)
from src.services.webhooks.protocol import (
    Deliver,
    Rejected,
    ValidationResponse,
    WebhookRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/hooks", tags=["Webhooks"])


def _normalize_headers(headers: dict) -> dict[str, str]:
    """Normalize headers to lowercase keys."""
    return {k.lower(): v for k, v in headers.items()}


# Health endpoint MUST be defined before the wildcard /{source_id} route
@router.get(
    "/health",
    summary="Webhook health check",
    description="Health check endpoint for webhook receiver.",
    response_class=PlainTextResponse,
)
async def webhook_health() -> str:
    """Health check for webhook receiver."""
    return "OK"


RECEIVER_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]


def validation_handshake_headers(
    webhook_source: WebhookSource,
    request_origin: str | None,
) -> dict[str, str]:
    """Headers granting a webhook validation handshake for an active source.

    Implements the abuse-protection handshake of the CloudEvents HTTP 1.1
    Web Hooks specification (section 4), which Azure Event Grid's CloudEvents
    schema also uses: the sender sends OPTIONS with ``WebHook-Request-Origin``
    and the target consents by echoing it in ``WebHook-Allowed-Origin``.
    Senders that only check for a successful OPTIONS response (GoTo's
    notification channels) receive the ``Allow`` header alone.
    """
    headers = {"Allow": ", ".join([*RECEIVER_METHODS, "OPTIONS"])}
    origin = (request_origin or "").strip()
    if not origin:
        return headers
    allowed_rate = "*"
    if (
        webhook_source.rate_limit_enabled
        and webhook_source.rate_limit_per_minute is not None
    ):
        window = webhook_source.rate_limit_window_seconds
        # CloudEvents requires a positive integer rate. Without a
        # representable rate, answer OPTIONS without granting consent.
        if window <= 0:
            return headers
        per_minute = webhook_source.rate_limit_per_minute * 60 // window
        if per_minute < 1:
            return headers
        allowed_rate = str(per_minute)

    headers["WebHook-Allowed-Origin"] = origin
    headers["WebHook-Allowed-Rate"] = allowed_rate
    return headers


@router.options(
    "/{source_id}",
    summary="Webhook validation handshake",
    include_in_schema=False,
)
async def validate_webhook(
    source_id: str,
    request: Request,
    db: DbSession,
) -> Response:
    """Answer a sender's OPTIONS validation request for an active source.

    Read-only: no event is recorded and no adapter runs. Unknown or inactive
    sources get the same 404 as a delivery would. The CloudEvents response
    advertises the allowed delivery rate when it can be represented.
    Without this route, OPTIONS fell through to the root ASGI mount and
    returned 404, so senders that validate before registering refused the URL.
    """
    resolved = await resolve_webhook_source(db, source_id)
    if resolved is None:
        return Response(
            content="Not Found",
            status_code=status.HTTP_404_NOT_FOUND,
            media_type="text/plain",
        )
    _, webhook_source = resolved
    return Response(
        status_code=status.HTTP_200_OK,
        headers=validation_handshake_headers(
            webhook_source, request.headers.get("webhook-request-origin")
        ),
    )


@router.api_route(
    "/{source_id}",
    methods=RECEIVER_METHODS,
    summary="Webhook receiver",
    description="Public endpoint for receiving webhooks. Returns 202 on acceptance.",
    include_in_schema=False,  # Don't expose in API docs
)
async def receive_webhook(
    source_id: str,
    request: Request,
    db: DbSession,
) -> Response:
    """
    Receive webhook from external service.

    This endpoint is called by external services to deliver events.
    It supports various HTTP methods to accommodate different webhook providers.

    The source_id is the event source UUID, used directly as the webhook path.

    Processing flow:
    1. Look up webhook source by event_source_id
    2. Route to appropriate adapter for validation
    3. Adapter validates request (signature, etc.)
    4. Create event record and queue deliveries
    5. Return 202 Accepted (or adapter-specific response)

    No authentication required - security through:
    - UUID-based paths (unguessable)
    - Adapter-specific validation (HMAC, client state, etc.)
    """
    # Read raw body
    body = await request.body()

    # Extract request details
    headers = _normalize_headers(dict(request.headers))
    query_params = dict(request.query_params)
    method = request.method
    source_ip = client_address(request)

    logger.debug(
        f"Webhook received: {log_safe(method)} /api/hooks/{log_safe(source_id)}",
        extra={
            "source_id": log_safe(source_id),
            "method": log_safe(method),
            "source_ip": log_safe(source_ip),
            "content_length": len(body),
        },
    )

    # Resolve source before any side effects so the handler can act on it
    resolved = await resolve_webhook_source(db, source_id)
    if resolved is None:
        return Response(
            content="Not Found",
            status_code=status.HTTP_404_NOT_FOUND,
            media_type="text/plain",
        )
    event_source, webhook_source = resolved

    # Per-source rate limiting — checked before any DB writes
    if (
        webhook_source.rate_limit_enabled
        and webhook_source.rate_limit_per_minute is not None
    ):
        limiter = RateLimiter(
            max_requests=webhook_source.rate_limit_per_minute,
            window_seconds=webhook_source.rate_limit_window_seconds,
        )
        try:
            # force=True bypasses the is_testing short-circuit so rate limiting
            # is exercisable from unit tests; in production is_testing=False so
            # the flag is a no-op.
            await limiter.check("webhook_ingress", str(event_source.id), force=True)
        except HTTPException as exc:
            if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
                body = json.dumps(
                    {"error": "rate_limit_exceeded", "source_id": str(event_source.id)}
                )
                return Response(
                    content=body,
                    status_code=exc.status_code,
                    media_type="application/json",
                    headers=dict(exc.headers or {}),
                )
            raise

    webhook_request = WebhookRequest(
        method=method,
        path=f"/api/hooks/{source_id}",
        headers=headers,
        query_params=query_params,
        body=body,
        client_ip=source_ip,
    )

    processor = EventProcessor(db)

    try:
        result = await processor.process_webhook(event_source, webhook_source, webhook_request)
    except Exception as e:
        # DbSession commits on a normal response, including this 500. Failed
        # admission must not retain a partial event/identity without fan-out.
        await db.rollback()
        logger.exception(f"Error processing webhook: {log_safe(e)}", exc_info=True)
        # Return 500 but don't expose internal error details
        return Response(
            content="Internal server error",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            media_type="text/plain",
        )

    # Handle result types
    if isinstance(result, ValidationResponse):
        # Return adapter-specific validation response
        return Response(
            content=result.body,
            status_code=result.status_code,
            media_type=result.content_type,
            headers=result.headers or {},
        )

    if isinstance(result, Rejected):
        # Request was rejected by adapter
        logger.warning(
            f"Webhook rejected: {log_safe(source_id)}",
            extra={
                "source_id": log_safe(source_id),
                "status_code": result.status_code,
                "reject_reason": log_safe(result.message),
            },
        )
        return Response(
            content=result.message,
            status_code=result.status_code,
            media_type="text/plain",
        )

    if isinstance(result, Deliver):
        # Each delivery's run commits with the event and the delivery's
        # record of it. If queueing fails outright, the event is still
        # recorded with pending deliveries; the webhook does not fail.
        queued = QueuedDeliveries()
        if result.event_id:
            try:
                async with db.begin_nested():
                    queued = await processor.queue_event_deliveries(result.event_id)
            except Exception as e:
                logger.exception(f"Error queueing deliveries: {log_safe(e)}", exc_info=True)
        await db.commit()
        await queued.hand_off()

        if result.event_id:
            logger.info(
                f"Webhook accepted: {log_safe(source_id)}",
                extra={
                    "source_id": log_safe(source_id),
                    "event_id": str(result.event_id),
                    "deliveries_queued": queued.count,
                },
            )

        # Return 202 Accepted
        return Response(
            content="Accepted",
            status_code=status.HTTP_202_ACCEPTED,
            media_type="text/plain",
        )

    # Unknown result type
    logger.error(f"Unknown result type from processor: {type(result)}")
    return Response(
        content="Internal server error",
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        media_type="text/plain",
    )
