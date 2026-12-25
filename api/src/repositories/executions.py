"""
Execution Repository

Database operations for workflow executions.
Handles CRUD operations for Execution and ExecutionLog tables.
"""

import logging
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import BindParameter, ColumnElement, Text, bindparam, case, cast, desc, func, select, update

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

from shared.run_lineage import lineage_columns
from src.core.log_safety import log_safe
from src.core.principal import UserPrincipal
from src.core.workflow_result import EncodedWorkflowResult, encode_workflow_result
from src.models import (
    AIUsage,
    AIUsagePublicSimple,
    AIUsageTotalsSimple,
    Execution,
    ExecutionLog,
    ExecutionLogPublic,
    WorkflowExecution,
)
from src.models.enums import ExecutionStatus
from src.models.orm.execution_workers import ExecutionWorker, ExecutionWorkerClaim
from src.repositories.base import BaseRepository
from src.services.durable_impersonation import pending_durable_impersonation

logger = logging.getLogger(__name__)


_runs = Execution.__table__.c


def owned_workflow_run_predicates(
    worker_id: UUID | BindParameter[UUID],
) -> tuple[ColumnElement[bool], ...]:
    """Match only live runs still claimed by the writing executor."""
    claims, workers = ExecutionWorkerClaim.__table__, ExecutionWorker.__table__
    return (
        _runs.status.in_((ExecutionStatus.RUNNING, ExecutionStatus.CANCELLING)),
        select(claims.c.worker_id)
        .select_from(claims.join(workers, workers.c.id == claims.c.worker_id))
        .where(
            claims.c.worker_id == worker_id,
            claims.c.family == "workflow_execution",
            claims.c.subject_id == _runs.id,
            workers.c.state.in_(("ready", "draining")),
        )
        .exists(),
    )


@lru_cache(maxsize=128)
def _run_update(columns: tuple[str, ...], *, owned: bool):  # type: ignore[no-untyped-def]
    """Write ``columns`` of one run and return its workflow.

    ``owned`` runs are written only while ``owner_worker`` still holds their
    claim. Every run is written twice with the same few sets of columns, and
    building the statement costs more than running it, so each is kept.
    """
    values: dict[str, Any] = {column: bindparam(f"new_{column}", type_=_runs[column].type) for column in columns}
    if "result" in values:
        # Already JSON text (EncodedWorkflowResult.jsonb_text): encoding a
        # large result again costs as much as the rest of its completion.
        values["result"] = cast(bindparam("new_result", type_=Text), _runs.result.type)
    if "parameters" in values:
        # The accepted row already holds them: do not store a copy.
        values["parameters"] = case(
            (_runs.parameters.is_distinct_from(values["parameters"]), values["parameters"]),
            else_=_runs.parameters,
        )
    statement = update(Execution.__table__).where(_runs.id == bindparam("run", type_=_runs.id.type)).values(values)
    if owned:
        owner = bindparam("owner_worker", type_=ExecutionWorkerClaim.__table__.c.worker_id.type)
        statement = statement.where(*owned_workflow_run_predicates(owner))
    return statement.returning(_runs.workflow_id)


async def _write_run(
    session: "AsyncSession", execution_id: str, values: dict[str, Any], owner_worker_id: UUID | None
):  # type: ignore[no-untyped-def]
    """Write ``values`` to one run; its row, or None when nothing matched."""
    parameters = {"run": UUID(execution_id), **{f"new_{column}": value for column, value in values.items()}}
    if owner_worker_id is not None:
        parameters["owner_worker"] = owner_worker_id
    statement = _run_update(tuple(values), owned=owner_worker_id is not None)
    return (await session.execute(statement, parameters)).one_or_none()


def _run_metadata(
    *,
    workflow_name: str,
    parameters: dict[str, Any],
    org_id: str | None,
    user_id: str,
    user_name: str,
    form_id: str | None,
    api_key_id: str | None,
    execution_model: str | None,
    workflow_id: str | None,
    lineage: dict[str, str] | None,
    impersonation_provenance: dict[str, str] | None,
    execution_origin: str | None,
    agent_id: str | None,
    credential_version: int | None,
) -> dict[str, Any]:
    """The columns that describe a starting run (``create_execution``)."""
    from shared.execution_provenance import execution_provenance

    provenance = execution_provenance(execution_origin, agent_id)
    organization_id = None
    if org_id and org_id != "GLOBAL":
        organization_id = UUID(org_id.removeprefix("ORG:"))
    values = {
        "workflow_name": workflow_name,
        "workflow_id": UUID(workflow_id) if workflow_id else None,
        "parameters": parameters,
        "executed_by": UUID(user_id),
        "executed_by_name": user_name,
        "organization_id": organization_id,
        "form_id": UUID(form_id) if form_id else None,
        "api_key_id": UUID(api_key_id) if api_key_id else None,
        "execution_model": execution_model,
        "started_at": datetime.now(timezone.utc),
        "execution_origin": provenance.origin,
        "agent_id": provenance.agent_id,
        "credential_version": credential_version,
    }
    # Absent on a row that already exists, these keep what it recorded.
    if lineage is not None:
        values.update(lineage_columns(lineage))
    if impersonation_provenance is not None:
        values.update(pending_durable_impersonation(impersonation_provenance).columns())
    return values


def _make_json_safe(value: Any) -> Any:
    """Return a workflow result normalized for PostgreSQL JSONB."""
    return encode_workflow_result(value).value


class ExecutionRepository(BaseRepository[Execution]):
    """Repository for execution operations."""

    model = Execution

    # =========================================================================
    # Create / Update Operations (used by workers and sync execution)
    # =========================================================================

    async def create_execution(
        self,
        execution_id: str,
        workflow_name: str,
        parameters: dict[str, Any],
        org_id: str | None,
        user_id: str,
        user_name: str,
        form_id: str | None = None,
        api_key_id: str | None = None,
        status: ExecutionStatus = ExecutionStatus.RUNNING,
        execution_model: str | None = None,
        workflow_id: str | None = None,
        check_existing: bool = True,
        *,
        lineage: dict[str, str] | None,
        impersonation_provenance: dict[str, str] | None = None,
        execution_origin: str | None = None,
        agent_id: str | None = None,
        credential_version: int | None = None,
    ) -> Execution | None:
        """
        Create a new execution record.

        Called by worker when it picks up a job from the queue,
        or by sync execution path.

        Args:
            execution_id: Execution ID (from Redis pending record)
            workflow_name: Name of workflow to execute
            parameters: Workflow input parameters
            org_id: Organization ID (None for GLOBAL scope)
            user_id: User ID who initiated execution (system user for API key executions)
            user_name: Display name of user
            form_id: Optional form ID if triggered by form
            api_key_id: Optional workflow ID whose API key triggered this execution
            status: Initial status (default RUNNING)
            execution_model: Which system ran the execution ('process' or 'thread')
            lineage: Run lineage from the pending record (RunLineage.bound).
                None leaves a pre-existing row's lineage as it is.
            credential_version: The format of the credentials this run will
                receive (``tokens.credential_version_for``); None is legacy.

        Returns:
            Created or updated Execution, or None if ownership was lost.
        """
        values = _run_metadata(
            workflow_name=workflow_name,
            parameters=parameters,
            org_id=org_id,
            user_id=user_id,
            user_name=user_name,
            form_id=form_id,
            api_key_id=api_key_id,
            execution_model=execution_model,
            workflow_id=workflow_id,
            lineage=lineage,
            impersonation_provenance=impersonation_provenance,
            execution_origin=execution_origin,
            agent_id=agent_id,
            credential_version=credential_version,
        )

        from src.worker.remote.fencing import fence_remote_owner

        if not await fence_remote_owner(self.session):
            return None
        existing = (
            await self.session.get(Execution, UUID(execution_id))
            if check_existing
            else None
        )
        if existing is not None:
            for column, value in {**values, "status": status}.items():
                setattr(existing, column, value)
            await self.session.flush()
            await self.session.refresh(existing)
            logger.info(
                f"Updated pre-existing execution record: {execution_id} "
                f"(status={status.value})"
            )
            return existing

        execution = Execution(id=UUID(execution_id), status=status, **values)

        self.session.add(execution)
        await self.session.flush()
        if check_existing:
            # Preserve the historical repository contract for callers that do
            # not know whether the row already exists. Immediate workflow
            # dispatches pass check_existing=False and do not need DB-generated
            # values before committing the known-new row.
            await self.session.refresh(execution)

        logger.info(f"Created execution record: {execution_id} (status={status.value})")
        return execution

    async def prepare_claimed_execution(
        self, execution_id: str, owner_worker_id: UUID, values: dict[str, Any]
    ) -> bool:
        """Write a claimed run's metadata; whether it was written.

        Only a live row still claimed by ``owner_worker_id`` is written, and
        its status is preserved. The update checks and locks that row, so
        recovery either ended the run before (nothing is written) or waits for
        this transaction.
        """
        from src.worker.remote.fencing import fence_remote_owner

        if not await fence_remote_owner(self.session):
            return False
        if await _write_run(self.session, execution_id, values, owner_worker_id) is None:
            return False
        logger.info(f"Updated pre-existing execution record: {execution_id} (claimed)")
        return True

    async def update_execution(
        self,
        execution_id: str,
        status: ExecutionStatus,
        result: Any = None,
        error_message: str | None = None,
        error_type: str | None = None,
        duration_ms: int | None = None,
        logs: list[dict] | None = None,
        variables: dict | None = None,
        execution_context: dict | None = None,
        metrics: dict | None = None,
        time_saved: int | None = None,
        value: float | None = None,
        owner_worker_id: UUID | None = None,
        *,
        error_details: dict[str, Any] | None = None,
        raise_on_fence_loss: bool = False,
    ) -> bool:
        """
        Update an execution record with results.

        An executor passes its incarnation as ``owner_worker_id``: its result
        is written only while the run is still running and that executor
        still holds its claim, so the late result of an executor declared
        lost never overwrites how the run ended. Returns whether the row
        was written. Remote result delivery sets ``raise_on_fence_loss`` so
        a refused owner fence stops acknowledgement and allows replay.

        Args:
            execution_id: Execution ID
            status: New status
            result: Execution result
            error_message: Error message if failed
            error_type: Error type if failed.
            error_details: Structured recovery details for a failed execution.
            duration_ms: Execution duration in milliseconds
            logs: Execution logs to persist
            variables: Runtime variables normalized for JSONB
            execution_context: Execution context normalized for JSONB
            metrics: Resource metrics (peak_memory_bytes, cpu_*_seconds)
            time_saved: Final time saved in minutes
            value: Final value generated
        """
        # Get status value if it's an enum
        status_value = status.value if hasattr(status, "value") else status

        # A remote launcher's API control owner may have been replaced while
        # its child was finishing. The fence holds the worker row's shared
        # lock through this session's transaction, so the replacement either
        # happens before this check (and refuses the result) or after this
        # write commits.
        from src.worker.remote.fencing import fence_remote_owner

        if not await fence_remote_owner(self.session):
            if raise_on_fence_loss:
                raise ConnectionError("Remote ownership was lost before writing the workflow result")
            return False

        # Build update values
        update_values: dict[str, Any] = {
            "status": status_value,
        }

        if result is not None:
            encoded = result if isinstance(result, EncodedWorkflowResult) else encode_workflow_result(result)
            update_values["result"] = encoded.jsonb_text
            # Normalize result_type to frontend-friendly values
            if encoded.python_type == "str":
                text = encoded.value
                update_values["result_type"] = "html" if isinstance(text, str) and text.strip().startswith("<") else "text"
            else:
                update_values["result_type"] = "json"

        if error_message is not None:
            update_values["error_message"] = error_message
        if error_type is not None:
            update_values["error_type"] = error_type
        if error_details is not None:
            update_values["error_details"] = _make_json_safe(error_details)

        if duration_ms is not None:
            update_values["duration_ms"] = duration_ms
            update_values["completed_at"] = datetime.now(timezone.utc)

        if variables is not None:
            update_values["variables"] = variables

        if execution_context is not None:
            update_values["execution_context"] = execution_context

        # Resource metrics
        if metrics is not None:
            if "peak_memory_bytes" in metrics:
                update_values["peak_memory_bytes"] = metrics["peak_memory_bytes"]
            if "process_rss_bytes" in metrics:
                update_values["process_rss_bytes"] = metrics["process_rss_bytes"]
            if "cpu_user_seconds" in metrics:
                update_values["cpu_user_seconds"] = metrics["cpu_user_seconds"]
            if "cpu_system_seconds" in metrics:
                update_values["cpu_system_seconds"] = metrics["cpu_system_seconds"]
            if "cpu_total_seconds" in metrics:
                update_values["cpu_total_seconds"] = metrics["cpu_total_seconds"]
            if "peak_cpu_cores" in metrics:
                update_values["peak_cpu_cores"] = metrics["peak_cpu_cores"]
            if "peak_process_rss_bytes" in metrics:
                update_values["peak_process_rss_bytes"] = metrics["peak_process_rss_bytes"]
            if "peak_memory_growth_bytes" in metrics:
                update_values["peak_memory_growth_bytes"] = metrics["peak_memory_growth_bytes"]

        # Economics
        if time_saved is not None:
            update_values["time_saved"] = time_saved
        if value is not None:
            update_values["value"] = value

        # Execute update
        written = await _write_run(self.session, execution_id, update_values, owner_worker_id)
        if written is None:
            return False
        workflow_id = written.workflow_id
        growth = (metrics or {}).get("peak_memory_growth_bytes")
        if workflow_id is not None and growth is not None:
            from src.services.memory_requests import record_peak_growth

            await record_peak_growth(
                self.session, workflow_id, growth, (metrics or {}).get("code_hash")
            )

        # Store logs in ExecutionLog table
        if logs:
            for idx, log_entry in enumerate(logs):
                log_record = ExecutionLog(
                    execution_id=UUID(execution_id),
                    sequence=idx,
                    timestamp=datetime.fromisoformat(log_entry["timestamp"]) if isinstance(log_entry.get("timestamp"), str) else datetime.now(timezone.utc),
                    level=log_entry.get("level", "info").upper(),
                    message=log_entry.get("message", ""),
                    log_metadata=log_entry.get("data"),
                )
                self.session.add(log_record)

        await self.session.flush()
        logger.debug(f"Updated execution {log_safe(execution_id)} to status {log_safe(status_value)}")
        return True

    # =========================================================================
    # Read Operations (used by API endpoints)
    # =========================================================================

    async def list_executions(
        self,
        user: UserPrincipal,
        org_id: UUID | None,
        workflow_name: str | None = None,
        status_filter: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[WorkflowExecution], str | None]:
        """List executions with filtering."""
        query = select(Execution)

        # Organization scoping
        if org_id:
            query = query.where(Execution.organization_id == org_id)

        # Non-superusers can only see their own executions
        if not user.is_superuser:
            query = query.where(Execution.executed_by == user.user_id)

        # Filters
        if workflow_name:
            query = query.where(Execution.workflow_name == workflow_name)

        if status_filter:
            query = query.where(Execution.status == status_filter)

        if start_date:
            try:
                start_dt = datetime.fromisoformat(start_date.replace("Z", "+00:00"))
                query = query.where(Execution.started_at >= start_dt)
            except ValueError as e:
                # Malformed ISO date — drop the filter rather than 500
                logger.debug(f"invalid start_date {start_date!r}, ignoring filter: {e}")

        if end_date:
            try:
                end_dt = datetime.fromisoformat(end_date.replace("Z", "+00:00"))
                query = query.where(Execution.started_at <= end_dt)
            except ValueError as e:
                # Malformed ISO date — drop the filter rather than 500
                logger.debug(f"invalid end_date {end_date!r}, ignoring filter: {e}")

        # Order by newest first
        query = query.order_by(desc(Execution.started_at))

        # Pagination
        query = query.offset(offset).limit(limit + 1)  # +1 to check for more

        result = await self.session.execute(query)
        executions = list(result.scalars().all())

        # Check if there are more results
        has_more = len(executions) > limit
        if has_more:
            executions = executions[:limit]

        # Generate continuation token
        next_token = None
        if has_more:
            next_token = str(offset + limit)

        return [self._to_pydantic(e, user) for e in executions], next_token

    async def get_execution(
        self,
        execution_id: UUID,
        user: UserPrincipal,
    ) -> tuple[WorkflowExecution | None, str | None]:
        """
        Get execution by ID with authorization.

        Returns all execution details including logs (with DEBUG filtered for non-admins),
        and admin-only fields (variables, resource metrics).

        Returns:
            Tuple of (execution, error_code) where error_code is None on success
        """
        # 1. Fetch base execution
        result = await self.session.execute(
            select(Execution).where(Execution.id == execution_id)
        )
        execution = result.scalar_one_or_none()

        if not execution:
            return None, "NotFound"

        # Check authorization - non-superusers can only see their own
        if not user.is_superuser and execution.executed_by != user.user_id:
            return None, "Forbidden"

        # 2. Fetch logs (DEBUG/TRACEBACK filtered for non-admins)
        logs_query = (
            select(ExecutionLog)
            .where(ExecutionLog.execution_id == execution_id)
            .order_by(ExecutionLog.sequence, ExecutionLog.id)
        )
        if not user.is_superuser:
            logs_query = logs_query.where(
                ExecutionLog.level.notin_(["DEBUG", "TRACEBACK"])
            )
        logs_result = await self.session.execute(logs_query)
        log_entries = logs_result.scalars().all()

        logs = [
            ExecutionLogPublic(
                id=log.id,
                timestamp=log.timestamp.isoformat() if log.timestamp else "",
                level=log.level or "info",
                message=log.message or "",
                data=log.log_metadata,
                sequence=log.sequence or 0,
            )
            for log in log_entries
        ]

        # 3. Fetch AI usage data
        ai_usage_query = (
            select(AIUsage)
            .where(AIUsage.execution_id == execution_id)
            .order_by(AIUsage.sequence)
        )
        ai_usage_result = await self.session.execute(ai_usage_query)
        ai_usage_entries = ai_usage_result.scalars().all()

        ai_usage_list = [
            AIUsagePublicSimple(
                provider=entry.provider,
                model=entry.model,
                input_tokens=entry.input_tokens,
                output_tokens=entry.output_tokens,
                cache_read_tokens=entry.cache_read_tokens,
                cache_write_tokens=entry.cache_write_tokens,
                reasoning_tokens=entry.reasoning_tokens,
                provider_cost=(str(entry.provider_cost) if entry.provider_cost is not None else None),
                cost=str(entry.cost) if entry.cost else None,
                duration_ms=entry.duration_ms,
                timestamp=entry.timestamp.isoformat() if entry.timestamp else "",
                sequence=entry.sequence,
            )
            for entry in ai_usage_entries
        ]

        # 4. Calculate AI usage totals
        ai_totals = None
        if ai_usage_entries:
            totals_query = select(
                func.coalesce(func.sum(AIUsage.input_tokens), 0).label("total_input"),
                func.coalesce(func.sum(AIUsage.output_tokens), 0).label("total_output"),
                func.coalesce(func.sum(AIUsage.cache_read_tokens), 0).label("total_cache_read"),
                func.coalesce(func.sum(AIUsage.cache_write_tokens), 0).label("total_cache_write"),
                func.coalesce(func.sum(AIUsage.reasoning_tokens), 0).label("total_reasoning"),
                func.coalesce(func.sum(AIUsage.provider_cost), Decimal("0")).label("total_provider_cost"),
                func.coalesce(func.sum(AIUsage.cost), Decimal("0")).label("total_cost"),
                func.coalesce(func.sum(AIUsage.duration_ms), 0).label("total_duration"),
                func.count(AIUsage.id).label("call_count"),
            ).where(AIUsage.execution_id == execution_id)

            totals_result = await self.session.execute(totals_query)
            totals_row = totals_result.one()

            ai_totals = AIUsageTotalsSimple(
                total_input_tokens=int(totals_row.total_input or 0),
                total_output_tokens=int(totals_row.total_output or 0),
                total_cache_read_tokens=int(totals_row.total_cache_read or 0),
                total_cache_write_tokens=int(totals_row.total_cache_write or 0),
                total_reasoning_tokens=int(totals_row.total_reasoning or 0),
                total_provider_cost=str(totals_row.total_provider_cost or Decimal("0")),
                total_cost=str(totals_row.total_cost or Decimal("0")),
                total_duration_ms=int(totals_row.total_duration or 0),
                call_count=int(totals_row.call_count or 0),
            )

        # 5. Build response with conditional admin-only fields
        return WorkflowExecution(
            execution_id=str(execution.id),
            workflow_name=execution.workflow_name,
            workflow_id=str(execution.workflow_id) if execution.workflow_id else None,
            org_id=str(execution.organization_id) if execution.organization_id else None,
            form_id=str(execution.form_id) if execution.form_id else None,
            executed_by=str(execution.executed_by),
            executed_by_name=execution.executed_by_name or str(execution.executed_by),
            status=ExecutionStatus(execution.status),
            input_data=execution.parameters or {},
            result=execution.result,
            result_type=execution.result_type,
            error_message=execution.error_message,
            error_type=execution.error_type,
            details=execution.error_details,
            duration_ms=execution.duration_ms,
            started_at=execution.started_at,
            completed_at=execution.completed_at,
            logs=[log.model_dump() for log in logs],
            # Admin-only fields (null for non-admins)
            variables=execution.variables if user.is_superuser else None,
            execution_context=execution.execution_context if user.is_superuser else None,
            peak_memory_bytes=execution.peak_memory_bytes if user.is_superuser else None,
            cpu_total_seconds=execution.cpu_total_seconds if user.is_superuser else None,
            # ROI economics
            time_saved=execution.time_saved or 0,
            value=float(execution.value or 0),
            # AI usage tracking
            ai_usage=ai_usage_list if ai_usage_list else None,
            ai_totals=ai_totals,
        ), None

    async def get_execution_result(
        self,
        execution_id: UUID,
        user: UserPrincipal,
    ) -> tuple[Any, str | None]:
        """Get execution result only."""
        result = await self.session.execute(
            select(
                Execution.result,
                Execution.result_type,
                Execution.executed_by,
            ).where(Execution.id == execution_id)
        )
        row = result.one_or_none()

        if not row:
            return None, "NotFound"

        if not user.is_superuser and row.executed_by != user.user_id:
            return None, "Forbidden"

        return {"result": row.result, "result_type": row.result_type}, None

    async def get_execution_logs(
        self,
        execution_id: UUID,
        user: UserPrincipal,
    ) -> tuple[list[ExecutionLogPublic] | None, str | None]:
        """Get execution logs from the execution_logs table."""
        # First check if execution exists and user has access
        result = await self.session.execute(
            select(Execution.executed_by).where(Execution.id == execution_id)
        )
        row = result.one_or_none()

        if not row:
            return None, "NotFound"

        if not user.is_superuser and row.executed_by != user.user_id:
            return None, "Forbidden"

        # Query logs from execution_logs table (order by sequence for guaranteed ordering)
        logs_query = (
            select(ExecutionLog)
            .where(ExecutionLog.execution_id == execution_id)
            .order_by(ExecutionLog.sequence, ExecutionLog.id)
        )

        # Filter debug logs for non-superusers
        if not user.is_superuser:
            logs_query = logs_query.where(ExecutionLog.level.notin_(["DEBUG", "TRACEBACK"]))

        logs_result = await self.session.execute(logs_query)
        log_entries = logs_result.scalars().all()

        # Convert ORM models to Pydantic models
        logs = [
            ExecutionLogPublic(
                id=log.id,
                timestamp=log.timestamp.isoformat() if log.timestamp else "",
                level=log.level or "info",
                message=log.message or "",
                data=log.log_metadata,
                sequence=log.sequence or 0,
            )
            for log in log_entries
        ]

        return logs, None

    async def get_execution_variables(
        self,
        execution_id: UUID,
        user: UserPrincipal,
    ) -> tuple[dict | None, str | None]:
        """Get execution variables (platform admin only)."""
        if not user.is_superuser:
            return None, "Forbidden"

        # Select id and variables to distinguish "not found" from "null variables"
        result = await self.session.execute(
            select(Execution.id, Execution.variables)
            .where(Execution.id == execution_id)
        )
        row = result.one_or_none()

        if row is None:
            return None, "NotFound"

        # row is a tuple of (id, variables)
        return row[1] or {}, None

    async def cancel_execution(
        self,
        execution_id: UUID,
        user: UserPrincipal,
    ) -> tuple[WorkflowExecution | None, str | None]:
        """Cancel a pending or running execution."""
        from src.core.pubsub import publish_execution_update

        result = await self.session.execute(
            select(Execution).where(Execution.id == execution_id)
        )
        execution = result.scalar_one_or_none()

        if not execution:
            return None, "NotFound"

        if not user.is_superuser and execution.executed_by != user.user_id:
            return None, "Forbidden"

        # Can only cancel pending or running executions
        if execution.status not in [ExecutionStatus.PENDING.value, ExecutionStatus.RUNNING.value]:
            return None, "BadRequest"

        # Update status
        execution.status = ExecutionStatus.CANCELLING.value  # type: ignore[assignment]

        await self.session.flush()
        await self.session.refresh(execution)

        # Publish update
        await publish_execution_update(
            execution_id=execution_id,
            status=ExecutionStatus.CANCELLING.value,
        )

        return self._to_pydantic(execution, user), None

    # =========================================================================
    # Helpers
    # =========================================================================

    def _to_pydantic(
        self, execution: Execution, user: UserPrincipal | None = None
    ) -> WorkflowExecution:
        """Convert SQLAlchemy model to Pydantic model.

        Note: logs are NOT included here - they should be fetched separately
        via the /logs endpoint to avoid loading potentially large log data.

        Args:
            execution: The SQLAlchemy execution model
            user: Optional user for permission checks. If provided, admin-only
                  fields (variables) are gated based on is_superuser.
        """
        is_admin = user.is_superuser if user else False
        return WorkflowExecution(
            execution_id=str(execution.id),
            workflow_name=execution.workflow_name,
            workflow_id=str(execution.workflow_id) if execution.workflow_id else None,
            org_id=str(execution.organization_id) if execution.organization_id else None,
            form_id=str(execution.form_id) if execution.form_id else None,
            executed_by=str(execution.executed_by),
            executed_by_name=execution.executed_by_name or str(execution.executed_by),
            status=ExecutionStatus(execution.status),
            input_data=execution.parameters or {},
            result=execution.result,
            result_type=execution.result_type,
            error_message=execution.error_message,
            error_type=execution.error_type,
            details=execution.error_details,
            duration_ms=execution.duration_ms,
            started_at=execution.started_at,
            completed_at=execution.completed_at,
            logs=None,  # Fetched separately via /logs endpoint
            variables=execution.variables if is_admin else None,
            # ROI economics
            time_saved=execution.time_saved or 0,
            value=float(execution.value or 0),
        )


# =============================================================================
# Standalone Functions (for use by workers/consumers that manage their own sessions)
# =============================================================================


async def create_execution(
    execution_id: str,
    workflow_name: str,
    parameters: dict[str, Any],
    org_id: str | None,
    user_id: str,
    user_name: str,
    form_id: str | None = None,
    api_key_id: str | None = None,
    status: ExecutionStatus = ExecutionStatus.RUNNING,
    execution_model: str | None = None,
    workflow_id: str | None = None,
    session: "AsyncSession | None" = None,
    check_existing: bool = True,
    *,
    lineage: dict[str, str] | None,
    impersonation_provenance: dict[str, str] | None = None,
    execution_origin: str | None = None,
    agent_id: str | None = None,
    credential_version: int | None = None,
    owner_worker_id: UUID | None = None,
) -> bool:
    """
    Create a new execution record in PostgreSQL.

    Standalone function for workers/consumers that manage their own DB sessions.

    Args:
        execution_model: Which system ran the execution ('process' or 'thread')
        session: Optional database session. If provided, uses it and
                 caller is responsible for commit. If None, creates own session.
        owner_worker_id: When set, update metadata only on a live row already
                 claimed by this worker, preserving its status.
    """
    from sqlalchemy.ext.asyncio import AsyncSession as AsyncSessionType

    from src.core.database import get_session_factory

    metadata: dict[str, Any] = {
        "workflow_name": workflow_name,
        "parameters": parameters,
        "org_id": org_id,
        "user_id": user_id,
        "user_name": user_name,
        "form_id": form_id,
        "api_key_id": api_key_id,
        "execution_model": execution_model,
        "workflow_id": workflow_id,
        "lineage": lineage,
        "impersonation_provenance": impersonation_provenance,
        "execution_origin": execution_origin,
        "agent_id": agent_id,
        "credential_version": credential_version,
    }

    async def _do_create(db: AsyncSessionType) -> bool:
        repo = ExecutionRepository(db)
        if owner_worker_id is not None:
            return await repo.prepare_claimed_execution(
                execution_id, owner_worker_id, _run_metadata(**metadata)
            )
        execution = await repo.create_execution(
            execution_id=execution_id, status=status, check_existing=check_existing, **metadata
        )
        return execution is not None

    if session is not None:
        # Use provided session (caller manages commit)
        return await _do_create(session)
    else:
        # Backward compatible: create own session
        session_factory = get_session_factory()
        async with session_factory() as db:
            written = await _do_create(db)
            await db.commit()
            return written


async def update_execution(
    execution_id: str,
    status: ExecutionStatus,
    result: Any = None,
    error_message: str | None = None,
    error_type: str | None = None,
    duration_ms: int | None = None,
    logs: list[dict] | None = None,
    variables: dict | None = None,
    execution_context: dict | None = None,
    metrics: dict | None = None,
    time_saved: int | None = None,
    value: float | None = None,
    session: "AsyncSession | None" = None,
    owner_worker_id: UUID | None = None,
    *,
    error_details: dict[str, Any] | None = None,
    raise_on_fence_loss: bool = False,
) -> bool:
    """
    Update an execution record with results; whether it was written.

    Standalone function for workers/consumers that manage their own DB sessions.

    Args:
        session: Optional database session. If provided, uses it and
                 caller is responsible for commit. If None, creates own session.
        owner_worker_id: The writing executor (see
                 ``ExecutionRepository.update_execution``).
    """
    from sqlalchemy.ext.asyncio import AsyncSession as AsyncSessionType

    from src.core.database import get_session_factory

    async def _do_update(db: AsyncSessionType) -> bool:
        repo = ExecutionRepository(db)
        return await repo.update_execution(
            execution_id=execution_id,
            status=status,
            result=result,
            error_message=error_message,
            error_type=error_type,
            error_details=error_details,
            raise_on_fence_loss=raise_on_fence_loss,
            duration_ms=duration_ms,
            logs=logs,
            variables=variables,
            execution_context=execution_context,
            metrics=metrics,
            time_saved=time_saved,
            value=value,
            owner_worker_id=owner_worker_id,
        )

    if session is not None:
        # Use provided session (caller manages commit)
        return await _do_update(session)
    # Backward compatible: create own session
    session_factory = get_session_factory()
    async with session_factory() as db:
        written = await _do_update(db)
        await db.commit()
    return written
