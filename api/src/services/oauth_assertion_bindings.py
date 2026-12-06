"""API metadata and exact OAuth connection matching for deployment JWT sources."""

import asyncio
import time
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.oauth_assertion_sources import (
    AssertionConfigurationError,
    AssertionSourceError,
    exchange_assertion,
    parse_assertion_source,
)
from src.models.contracts.oauth import OAuthAssertionSourcePublic
from src.models.orm.config import SystemConfig

TargetKind = Literal["integration", "mcp"]


IDENTITY_CATEGORY = "outbound_workload_identity"


async def identity_rows(db: AsyncSession, source_id: str | None = None) -> list[SystemConfig]:
    query = select(SystemConfig).where(
        SystemConfig.category == IDENTITY_CATEGORY,
        SystemConfig.organization_id.is_(None),
    )
    if source_id is not None:
        query = query.where(SystemConfig.key == source_id)
    return list((await db.scalars(query.order_by(SystemConfig.key))).all())


async def available_sources(
    db: AsyncSession,
    organization_id: UUID | None,
    kind: TargetKind,
    *,
    token_endpoint: str | None = None,
    scope: str | None = None,
    resource_url: str | None = None,
) -> list[OAuthAssertionSourcePublic]:
    try:
        sources = [parse_assertion_source(row.value_json) for row in await identity_rows(db)]
    except AssertionConfigurationError as exc:
        raise AssertionSourceError("Workload identity configuration is invalid.") from exc
    return [
        OAuthAssertionSourcePublic(
            id=source.id,
            name=source.name,
            client_id=str(source.client_id),
            token_endpoint=str(source.token_endpoint),
            scope=source.scope,
        )
        for source in sorted(sources, key=lambda source: source.name.casefold())
        if source.allows(organization_id, kind)
        and (token_endpoint is None or str(source.token_endpoint) == token_endpoint)
        and (scope is None or source.scope == scope)
        and (kind != "mcp" or (resource_url is not None and source.resource_url == resource_url))
    ]


async def exchange_bound_source(
    db: AsyncSession,
    source_id: str,
    organization_id: UUID | None,
    kind: TargetKind,
    *,
    client_id: str | None = None,
    token_endpoint: str | None = None,
    scope: str | None = None,
    resource_url: str | None = None,
):
    rows = await identity_rows(db, source_id)
    try:
        source = parse_assertion_source(rows[0].value_json) if rows else None
    except AssertionConfigurationError as exc:
        raise AssertionSourceError("Workload identity configuration is invalid.") from exc
    if source is None or not source.allows(organization_id, kind):
        raise AssertionSourceError("Identity source is unavailable for this connection.")
    if (
        (client_id is not None and client_id != str(source.client_id))
        or (token_endpoint is not None and token_endpoint != str(source.token_endpoint))
        or (scope is not None and scope != source.scope)
        or (kind == "mcp" and (resource_url is None or resource_url != source.resource_url))
    ):
        raise AssertionSourceError("Identity source does not match the connection settings.")
    token = await exchange_assertion(source)
    return source, token


async def request_trusted_renewal(token_id: UUID, organization_id: UUID | None) -> bool:
    """Ask the existing trusted refresh job to renew an authorized service token."""
    from src.core.database import get_db_context
    from src.jobs.platform.system_maintenance import OAUTH_REFRESH_DEFINITION, OAuthRefreshPayload
    from src.models.orm.oauth import OAuthToken
    from src.models.orm.platform_jobs import PlatformJob
    from src.services.platform_jobs import enqueue_platform_job, publish_platform_job_update

    async with get_db_context() as db:
        token = await db.get(OAuthToken, token_id)
        if token is None or token.organization_id != organization_id or token.user_id is not None:
            return False
        job, reused = await enqueue_platform_job(
            db,
            OAUTH_REFRESH_DEFINITION,
            OAuthRefreshPayload(trigger_type="automatic", refresh_threshold_minutes=5, token_id=token_id),
            dedupe_key=str(token_id),
            resource_lock_key=f"oauth-token:{token_id}",
            priority=1001,
            organization_id=organization_id,
            requested_by_user_id="system",
            requested_by_email="system@gobifrost.local",
            requested_by_name="Bifrost",
            resource_type="oauth-token",
            resource_id=str(token_id),
            title="Renew service OAuth token",
            action_url=None,
        )
        job_id = job.id
        await db.commit()
    if not reused:
        await publish_platform_job_update(job)
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        async with get_db_context() as db:
            current = await db.get(PlatformJob, job_id)
            if current is None or current.status in ("failed", "cancelled", "requires_action"):
                return False
            if current.status == "succeeded":
                return True
        await asyncio.sleep(0.4)
    return False
