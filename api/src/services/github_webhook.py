"""Bound public GitHub ingress and coalesce authenticated Solution deliveries."""

import hashlib

from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from shared.github_git_app import verify_github_webhook
from src.core.cache import get_shared_redis
from src.services.solutions.automation import handle_github_event

# GitHub caps webhook payloads at 25 MB. Enforce it even without a proxy.
MAX_BODY_BYTES = 25 * 1024 * 1024
REPLAY_WINDOW_SECONDS = 24 * 60 * 60


async def read_body(request: Request) -> bytes:
    length = request.headers.get("content-length")
    if length is not None:
        try:
            size = int(length)
        except ValueError as exc:
            raise HTTPException(400, "Invalid Content-Length.") from exc
        if size > MAX_BODY_BYTES:
            raise HTTPException(413, "GitHub payload too large.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, "GitHub payload too large.")
        body.extend(chunk)
    return bytes(body)


async def receive(request: Request, db: AsyncSession) -> None:
    event = request.headers.get("X-GitHub-Event")
    signature = request.headers.get("X-Hub-Signature-256")
    actionable = event in {"push", "release"}
    delivery = await verify_github_webhook(
        db, await read_body(request), signature, require_repository=actionable,
    )
    if not actionable:
        return

    assert signature and event and delivery.installation_id and delivery.repository_id
    # X-GitHub-Delivery is unsigned. Fingerprint the verified MAC so changing
    # that header cannot bypass deduplication or suppress another delivery.
    fingerprint = hashlib.sha256(signature.encode()).hexdigest()
    key = f"github:webhook:{delivery.app_id}:{event}:{fingerprint}"
    redis = await get_shared_redis()
    lock = redis.lock(key + ":lock", timeout=60, blocking=False)
    if not await lock.acquire():
        return
    try:
        if await redis.exists(key):
            return
        await handle_github_event(
            db,
            app_id=delivery.app_id,
            installation_id=delivery.installation_id,
            repository_id=delivery.repository_id,
            event=event,
            payload=delivery.payload,
            allowed_source_ids=delivery.allowed_source_ids,
        )
        # A failed dispatch must remain eligible for GitHub redelivery.
        await redis.set(key, "1", ex=REPLAY_WINDOW_SECONDS)
    finally:
        await lock.release()
