"""The agent-run routes consumed by the SDK and worker socket."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status

from bifrost.models import (
    AgentAddressedResult,
    AgentReceiveReceipt,
    AgentReceiveRequest,
    AgentRecordSentRequest,
    AgentSentReceipt,
)
from shared.sdk_agent_runs import (
    SdkAgentRunError,
    enqueue_sdk_agent_run,
    get_sdk_agent_run,
)
from src.core.auth import CurrentActiveUser
from src.core.db_deps import DbSession
from src.models.contracts.agent_runs import (
    AgentRunDetailResponse,
    AgentRunEnqueueRequest,
    AgentRunEnqueueResponse,
    PausedResponse,
)
from src.services.run_retention.settings import run_not_found_suffix


detail_router = APIRouter(prefix="/api/agent-runs", tags=["Agent Runs"])
enqueue_router = APIRouter(prefix="/api/agent-runs", tags=["Agent Runs"])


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
    try:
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
    if isinstance(result, PausedResponse):
        response.status_code = status.HTTP_200_OK
    return result


@enqueue_router.post("/receive", status_code=status.HTTP_202_ACCEPTED)
async def receive_agent_message(
    request: AgentReceiveRequest, db: DbSession, user: CurrentActiveUser,
) -> AgentReceiveReceipt:
    """Accept a connector message or an answer to a pending input request."""
    from src.services.agent_intake import receive
    from src.services.authorization.enforce import PermissionDenied

    try:
        return await receive(db, user, request)
    except SdkAgentRunError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    except PermissionDenied as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc


@enqueue_router.post("/record-sent", status_code=status.HTTP_201_CREATED)
async def record_sent_agent_message(
    request: AgentRecordSentRequest, db: DbSession, user: CurrentActiveUser,
) -> AgentSentReceipt:
    """Record a connector message sent to an addressed conversation."""
    from src.services.agent_intake import record_sent
    from src.services.authorization.enforce import PermissionDenied

    try:
        return await record_sent(db, user, request)
    except SdkAgentRunError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    except PermissionDenied as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc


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
