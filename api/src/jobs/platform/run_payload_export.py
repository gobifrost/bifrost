"""Requester-bound, short-lived gzip JSONL exports of verified workflow payloads."""
from __future__ import annotations

import json
import zlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import get_settings
from src.core.principal import UserPrincipal
from src.jobs.platform.base import PlatformJobContext, define_platform_job
from src.models.contracts.run_retention import RunPayloadExportRequest
from src.models.orm.platform_jobs import PlatformJob
from src.services.audit import emit_audit
from src.services.audit_retention.export import EXPORT_TTL_DAYS, export_key
from src.services.audit_retention.store import AuditArchiveStore
from src.services.authorization.enforce import load_caller, permitted_organizations
from src.services.platform_jobs import (
    enqueue_platform_job,
    ensure_platform_job_notification,
    publish_platform_job_update,
)
from src.services.run_retention.deleter import RUN_RETENTION_JOB_TYPE


async def run_export(context: PlatformJobContext, request: RunPayloadExportRequest) -> dict:
    from src.services.run_retention.archive import iter_archived_payloads

    rows = 0

    async def chunks() -> AsyncIterator[bytes]:
        nonlocal rows
        compressor = zlib.compressobj(wbits=31)
        async for row in iter_archived_payloads(request.start_date, request.end_date):
            line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
            chunk = compressor.compress(line.encode())
            if chunk:
                yield chunk
            rows += 1
            if rows % 1000 == 0:
                await context.report("Exporting archived workflow payloads", current=rows)
        yield compressor.flush()

    # Use the same private job-UUID export namespace, lifetime and daily
    # garbage collection as audit exports. Both download routes check job type.
    store = AuditArchiveStore(get_settings())
    await context.report("Reading archived workflow payloads")
    _, size = await store.put_chunks(export_key(context.job_id), chunks())
    return {"rows": rows, "bytes": size}


RUN_PAYLOAD_EXPORT = define_platform_job("run.payload_export", RunPayloadExportRequest, run_export)


async def _authorize_export(db: AsyncSession, user: UserPrincipal) -> None:
    caller = await load_caller(db, user)
    if user.runtime_authority is not None or not permitted_organizations(caller, "executions.read.all").everything:
        raise HTTPException(403, "Export requires access to all workflow execution diagnostics.")


async def enqueue_export(db: AsyncSession, user: UserPrincipal, request: RunPayloadExportRequest) -> PlatformJob:
    await _authorize_export(db, user)
    job, _ = await enqueue_platform_job(
        db, RUN_PAYLOAD_EXPORT, request, dedupe_key=None, resource_lock_key=RUN_RETENTION_JOB_TYPE,
        organization_id=None, requested_by_user_id=user.user_id, requested_by_email=user.email,
        requested_by_name=user.name or user.email or "Unknown", resource_type="run_payload_export",
        resource_id=None, title="Export archived workflow payloads", action_url="/settings/maintenance",
    )
    await ensure_platform_job_notification(db, job)
    await emit_audit(db, "run_payload.export", resource_type="platform_job", resource_id=job.id,
                     details=request.model_dump(mode="json"))
    await db.commit()
    await db.refresh(job)
    await publish_platform_job_update(job)
    return job


async def open_export(db: AsyncSession, user: UserPrincipal, job_id: UUID) -> AsyncIterator[bytes]:
    await _authorize_export(db, user)
    job = await db.get(PlatformJob, job_id)
    if (job is None or job.job_type != RUN_PAYLOAD_EXPORT.job_type
            or job.status != "succeeded" or job.requested_by_user_id != str(user.user_id)
            or job.completed_at is None):
        raise HTTPException(404, "Export not found.")
    if job.completed_at < datetime.now(UTC) - timedelta(days=EXPORT_TTL_DAYS):
        raise HTTPException(410, "Export expired. Run the export again.")
    await emit_audit(db, "run_payload.download", resource_type="platform_job", resource_id=job_id)
    await db.commit()
    chunks = AuditArchiveStore(get_settings()).iter_chunks(export_key(job_id))
    try:
        first = await anext(chunks)
    except (FileNotFoundError, StopAsyncIteration) as exc:
        raise HTTPException(404, "Export file unavailable. Run the export again.") from exc

    async def stream() -> AsyncIterator[bytes]:
        yield first
        async for chunk in chunks:
            yield chunk

    return stream()
