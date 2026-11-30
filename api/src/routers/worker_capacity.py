"""Global Workers settings for installation-owned capacity providers."""

from fastapi import APIRouter, HTTPException, Query

from shared.models import (
    CloudflareCapacityConnectAccepted, CloudflareCapacityConnectRequest,
    CloudflareCapacityStatus,
    CloudflareCapacityRules,
    CloudflareOAuthAuthorization,
    CloudflareOAuthClientRequest,
)
from src.config import get_settings
from src.core.auth import CurrentActiveUser
from src.core.db_deps import DbSession
from src.services.authorization.enforce import authorize_operation
from src.services.authorization.evaluator import GLOBAL
from src.services.platform_jobs import publish_platform_job_update
from src.services.worker_pool.cloudflare_setup import describe_cloudflare_capacity, enqueue_cloudflare_setup, update_cloudflare_rules
from src.services.worker_pool.connection import CapacityConnectionError, CloudflareOAuthClient, load_cloudflare_connection
from src.services.worker_pool.cloudflare_oauth import exchange_cloudflare_code, legacy_oauth_client, start_cloudflare_oauth

router = APIRouter(prefix="/api/admin/worker-capacity", tags=["Worker Capacity"])


@router.get("/cloudflare", response_model=CloudflareCapacityStatus)
async def get_cloudflare_capacity(db: DbSession, user: CurrentActiveUser) -> CloudflareCapacityStatus:
    await authorize_operation(db, user, "GET /api/admin/worker-capacity/cloudflare", GLOBAL)
    return await describe_cloudflare_capacity(db)


@router.post("/cloudflare/oauth/authorize", response_model=CloudflareOAuthAuthorization)
async def authorize_cloudflare_oauth(
    user: CurrentActiveUser, db: DbSession, max_workers: int | None = Query(default=None, ge=1, le=50),
    credentials: CloudflareOAuthClientRequest | None = None,
) -> CloudflareOAuthAuthorization:
    await authorize_operation(db, user, "POST /api/admin/worker-capacity/cloudflare/oauth/authorize", GLOBAL)
    try:
        settings = get_settings()
        if credentials is not None:
            client = CloudflareOAuthClient(credentials.client_id, credentials.client_secret.get_secret_value())
        else:
            connection = await load_cloudflare_connection(db)
            grant = connection.oauth_grant if connection is not None else None
            client = (grant.client if grant is not None else None) or legacy_oauth_client(settings)
        if client is None:
            raise CapacityConnectionError("Enter the Cloudflare OAuth client ID and secret")
        url = await start_cloudflare_oauth(settings, user, max_workers=max_workers, client=client)
    except CapacityConnectionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    return CloudflareOAuthAuthorization(authorization_url=url)


@router.post("/cloudflare", response_model=CloudflareCapacityConnectAccepted, status_code=202)
async def connect_cloudflare_capacity(
    request: CloudflareCapacityConnectRequest, db: DbSession, user: CurrentActiveUser,
) -> CloudflareCapacityConnectAccepted:
    await authorize_operation(db, user, "POST /api/admin/worker-capacity/cloudflare", GLOBAL)
    try:
        settings = get_settings()
        if request.oauth_code is not None or request.oauth_state is not None:
            if request.oauth_code is None or request.oauth_state is None or request.api_key is not None:
                raise CapacityConnectionError("Cloudflare sign-in requires a code and matching state")
            if settings.worker_capacity_url or settings.worker_capacity_token:
                raise CapacityConnectionError("Remove deployment capacity credentials before connecting Cloudflare in Settings")
            grant, maximum = await exchange_cloudflare_code(
                settings, user, code=request.oauth_code.get_secret_value(), state=request.oauth_state,
            )
            accepted, job = await enqueue_cloudflare_setup(
                db, CloudflareCapacityConnectRequest(max_workers=maximum), user=user, settings=settings, oauth_grant=grant,
            )
        else:
            accepted, job = await enqueue_cloudflare_setup(db, request, user=user, settings=settings)
    except CapacityConnectionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    await db.commit()
    await publish_platform_job_update(job)
    return accepted


@router.put("/cloudflare/rules", response_model=CloudflareCapacityStatus)
async def put_cloudflare_capacity_rules(
    request: CloudflareCapacityRules, db: DbSession, user: CurrentActiveUser,
) -> CloudflareCapacityStatus:
    await authorize_operation(db, user, "PUT /api/admin/worker-capacity/cloudflare/rules", GLOBAL)
    try:
        result = await update_cloudflare_rules(db, request)
    except CapacityConnectionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    await db.commit()
    from src.services.work_dispatch import WAKE_PLATFORM_JOB, wake_pool_workers

    await wake_pool_workers(WAKE_PLATFORM_JOB)
    return result
