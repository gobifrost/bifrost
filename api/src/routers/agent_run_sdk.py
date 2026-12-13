"""The agent-run routes consumed by the SDK and worker socket."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status

from bifrost.models import (
    AgentAddressedResult,
    ThreadAppendRequest,
    ThreadAppendResponse,
)
from shared.sdk_agent_runs import (
    SdkAgentRunError,
    enqueue_sdk_agent_run,
    get_sdk_agent_run,
)
from src.core.auth import CurrentActiveUser
from src.core.db_deps import DbSession
from src.services.authorization.enforce import PermissionDenied
from src.models.contracts.agent_runs import (
    AgentRunDetailResponse,
    AgentRunEnqueueRequest,
    AgentRunEnqueueResponse,
    AgentRunHoldRequest,
    AgentRunHoldResponse,
    AgentRunStartResponse,
    PausedResponse,
)
from src.models.contracts.agents import ThreadPublic, ThreadShareRequest, ThreadUpdateRequest
from src.services.run_retention.settings import run_not_found_suffix


detail_router = APIRouter(prefix="/api/agent-runs", tags=["Agent Runs"])
enqueue_router = APIRouter(prefix="/api/agent-runs", tags=["Agent Runs"])
thread_router = APIRouter(prefix="/api/threads", tags=["Threads"])


@detail_router.get("/{run_id}")
async def get_agent_run(
    run_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
) -> AgentRunDetailResponse:
    """Get agent run detail with steps."""
    try:
        return await get_sdk_agent_run(db, user, run_id=run_id)
    except SdkAgentRunError as e:
        detail = e.detail
        if e.status_code == status.HTTP_404_NOT_FOUND:
            detail = f"Agent run {run_id} not found." + await run_not_found_suffix(db)
        raise HTTPException(status_code=e.status_code, detail=detail) from None


@enqueue_router.post(
    "/enqueue",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AgentRunEnqueueResponse | PausedResponse,
)
async def enqueue_agent_run_request(
    request: AgentRunEnqueueRequest,
    response: Response,
    db: DbSession,
    user: CurrentActiveUser,
) -> AgentRunEnqueueResponse | PausedResponse:
    """Queue an agent run and return without waiting for execution."""
    if request.hold:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Held runs must use /api/agent-runs/hold",
        )
    try:
        if request.message_id is not None:
            from src.services.agent_intake import enqueue_message

            result = await enqueue_message(db, user, request)
        else:
            assert request.agent_name is not None
            result = await enqueue_sdk_agent_run(
                db,
                user,
                agent_name=request.agent_name,
                input_data=request.input,
                output_schema=request.output_schema,
                run_as=request.run_as,
            )
    except SdkAgentRunError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from None
    except PermissionDenied as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    if isinstance(result, PausedResponse):
        response.status_code = status.HTTP_200_OK
        return result
    assert isinstance(result, AgentRunEnqueueResponse)
    return result


@enqueue_router.post(
    "/hold",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AgentRunHoldResponse,
)
async def hold_agent_run_request(
    request: AgentRunHoldRequest,
    db: DbSession,
    user: CurrentActiveUser,
) -> AgentRunHoldResponse:
    """Durably admit a named connector turn without making it runnable."""
    from src.services.agent_intake import enqueue_message

    try:
        result = await enqueue_message(db, user, request, hold=True)
    except SdkAgentRunError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from None
    except PermissionDenied as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    assert isinstance(result, AgentRunHoldResponse)
    return result


@enqueue_router.post(
    "/{run_id}/start",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AgentRunStartResponse,
)
async def start_held_agent_run_request(
    run_id: UUID,
    db: DbSession,
    user: CurrentActiveUser,
) -> AgentRunStartResponse:
    """Release an authorized held connector turn into normal dispatch."""
    from src.services.agent_intake import start_held_message_run

    try:
        return await start_held_message_run(db, user, run_id)
    except SdkAgentRunError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from None
    except PermissionDenied as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc


@thread_router.post("/append", status_code=status.HTTP_201_CREATED)
async def append_thread_message(
    request: ThreadAppendRequest, db: DbSession, user: CurrentActiveUser,
) -> ThreadAppendResponse:
    """Append a provider message to an external thread without enqueuing it."""
    from src.services.agent_intake import append
    try:
        return await append(db, user, request)
    except SdkAgentRunError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    except PermissionDenied as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc


def _thread_not_found(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))


@thread_router.get("/{thread_id}")
async def get_thread(
    thread_id: UUID, db: DbSession, user: CurrentActiveUser,
) -> ThreadPublic:
    """Read one authorized external thread."""
    from src.services.thread_access import ThreadAccessUnavailable, get_thread as get_thread_service

    try:
        return await get_thread_service(db, user, thread_id)
    except ThreadAccessUnavailable as exc:
        raise _thread_not_found(exc) from exc


@thread_router.post("/{thread_id}/share")
async def share_thread(
    thread_id: UUID, request: ThreadShareRequest, db: DbSession, user: CurrentActiveUser,
) -> ThreadPublic:
    """Persist user and role grants for an external thread."""
    from src.services.thread_access import ThreadAccessConflict, ThreadAccessUnavailable, share

    try:
        return await share(db, user, thread_id, request)
    except ThreadAccessUnavailable as exc:
        raise _thread_not_found(exc) from exc
    except ThreadAccessConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@thread_router.delete("/{thread_id}/share/{grant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_thread_share(
    thread_id: UUID, grant_id: UUID, db: DbSession, user: CurrentActiveUser,
) -> None:
    """Revoke one persisted thread grant."""
    from src.services.thread_access import ThreadAccessUnavailable, revoke

    try:
        await revoke(db, user, thread_id, grant_id)
    except ThreadAccessUnavailable as exc:
        raise _thread_not_found(exc) from exc


@thread_router.patch("/{thread_id}")
async def update_thread(
    thread_id: UUID, request: ThreadUpdateRequest, db: DbSession, user: CurrentActiveUser,
) -> ThreadPublic:
    """Update thread status or assignee."""
    from src.services.thread_access import (
        ThreadAccessConflict,
        ThreadAccessUnavailable,
        update_thread as update_thread_service,
    )

    try:
        return await update_thread_service(db, user, thread_id, request)
    except ThreadAccessUnavailable as exc:
        raise _thread_not_found(exc) from exc
    except ThreadAccessConflict as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc


@enqueue_router.get("/receipts/{receipt_id}")
async def get_agent_addressed_result(
    receipt_id: UUID, db: DbSession, user: CurrentActiveUser,
) -> AgentAddressedResult:
    """Read the reply or question referenced by a committed agent event."""
    from src.services.agent_intake import get_addressed_result

    try:
        return await get_addressed_result(db, user, receipt_id)
    except SdkAgentRunError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
