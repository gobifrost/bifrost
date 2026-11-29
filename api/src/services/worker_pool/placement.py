"""Normal execution placement shared by the planner and transactional claims."""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import case, cast, false, func, literal, or_, select, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from shared.app_build_errors import APP_BUILD_JOB_TYPES
from shared.models import CloudflareCapacityRules, CloudflarePlacement
from src.models.orm.config import SystemConfig
from src.models.orm.execution_workers import ExecutionWorker
from src.services.worker_pool.connection import CATEGORY, KEY
from src.worker.remote.protocol import HANDLER_CONCURRENCY_LIMITS

PlacementField = Literal["workflow_placement", "agent_placement"]
WORKFLOW_HANDLER = "workflow.execute"
AGENT_HANDLERS = ("agent.run", "agent.summarize", "agent.summarize_backfill")


def placement_for(
    rules: CloudflareCapacityRules, handler: str | None, job_type: str | None = None,
    *, cloud_compute_jobs: Collection[str] = (),
) -> CloudflarePlacement:
    if handler == WORKFLOW_HANDLER:
        return rules.workflow_placement
    if handler in AGENT_HANDLERS:
        return rules.agent_placement
    if job_type is not None and job_type in cloud_compute_jobs:
        return rules.app_build_placement if job_type in APP_BUILD_JOB_TYPES else rules.other_job_placement
    return "automatic"


def _placement_config():
    # Existing installations store this column as JSON. Cast before
    # indexing so SQLAlchemy does not use PostgreSQL's JSONB-only subscript.
    return select(cast(SystemConfig.value_json, JSONB)).where(
        SystemConfig.organization_id.is_(None),
        SystemConfig.category == CATEGORY,
        SystemConfig.key == KEY,
    ).scalar_subquery()


async def load_placement_rules(db: AsyncSession) -> CloudflareCapacityRules:
    rules = await db.scalar(select(_placement_config()["rules"]))
    return CloudflareCapacityRules.model_validate(rules or {})


def allows_execution_claim(
    incarnation_id: UUID | None,
    handler: Any,
    memory_request: Any,
    *,
    execution_lane: Any = "normal",
    dispatch_id: Any = None,
    placement_field: PlacementField | None = None,
) -> ColumnElement[bool]:
    """Gate a queued claim using current policy and advertised ready capacity.

    Prefer allows local claims if no live, ready Cloudflare worker advertises
    a compatible free slot. Require only allows the connected provider's
    workers, including when the provider temporarily has no live capacity.
    Fast Path always uses its existing lane and admission rules.
    """
    handler = literal(handler) if isinstance(handler, str) else handler
    config = _placement_config()
    rules = config["rules"]
    mode = (
        rules[placement_field].astext
        if placement_field is not None
        else case(
            (handler == WORKFLOW_HANDLER, rules["workflow_placement"].astext),
            (handler.in_(AGENT_HANDLERS), rules["agent_placement"].astext),
        )
    )
    def handler_available(worker: Any) -> ColumnElement[bool]:
        slot_available = case(*(
            (
                handler == name,
                worker.active_handler_counts.is_not(None)
                & (func.coalesce(worker.active_handler_counts[name].as_integer(), 0) < limit),
            )
            for name, limit in HANDLER_CONCURRENCY_LIMITS
        ), else_=True)
        return worker.supported_handlers.op("?")(handler) & slot_available

    eligible = _allows_claim(
        incarnation_id, mode, config["scope"].astext, memory_request,
        handler_available, dispatch_id=dispatch_id,
    )
    if isinstance(execution_lane, str):
        return eligible if execution_lane == "normal" else true()
    return (execution_lane != "normal") | eligible


def _allows_claim(
    incarnation_id: UUID | None,
    mode: Any,
    scope: Any,
    memory_request: Any,
    compatible: Callable[[Any], ColumnElement[bool]],
    *,
    dispatch_id: Any = None,
) -> ColumnElement[bool]:
    worker = aliased(ExecutionWorker)
    is_cloudflare = (
        select(worker.id).where(
            worker.id == incarnation_id,
            worker.form == "external",
            worker.capacity_scope == scope,
        ).exists()
        if incarnation_id is not None else false()
    )
    ready = aliased(ExecutionWorker)
    preferred_available = select(ready.id).where(
        ready.form == "external",
        ready.capacity_scope == scope,
        ready.execution_lane == "normal",
        ready.state == "ready",
        ready.remote_owner_lease_expires_at > func.now(),
        ready.isolated_platform_job_id.is_(None),
        ~ready.memory_pressured,
        ready.memory_budget_bytes - ready.memory_reserved_bytes >= memory_request,
        or_(ready.reserved_for_dispatch_id.is_(None), ready.reserved_for_dispatch_id == dispatch_id),
        compatible(ready),
    ).exists()
    return case(
        (mode == "require_cloudflare", is_cloudflare),
        (mode == "prefer_cloudflare", is_cloudflare | ~preferred_available),
        else_=True,
    )


def allows_platform_claim(
    incarnation_id: UUID | None,
    job_type: Any,
    memory_request: Any,
) -> ColumnElement[bool]:
    from src.jobs.platform.catalog import get_platform_job_metadata
    from src.services.worker_pool.demand import EXTERNAL_COMPUTE_PLATFORM_JOB_TYPES

    config = _placement_config()
    rules = config["rules"]
    app_builds = EXTERNAL_COMPUTE_PLATFORM_JOB_TYPES & APP_BUILD_JOB_TYPES
    mode = case(
        (job_type.in_(sorted(app_builds)), rules["app_build_placement"].astext),
        (
            job_type.in_(sorted(EXTERNAL_COMPUTE_PLATFORM_JOB_TYPES - app_builds)),
            rules["other_job_placement"].astext,
        ),
    )

    def compute_available(worker: Any) -> ColumnElement[bool]:
        candidates = []
        for name in sorted(EXTERNAL_COMPUTE_PLATFORM_JOB_TYPES):
            metadata = get_platform_job_metadata(name)
            if metadata is not None:
                candidates.append(
                    (job_type == name)
                    & worker.supported_compute.contains(sorted(metadata.required_compute_capabilities))
                )
        return or_(false(), *candidates)

    return _allows_claim(
        incarnation_id, mode, config["scope"].astext, memory_request, compute_available,
    )
