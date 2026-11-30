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
from src.config import get_settings
from src.models.orm.config import SystemConfig
from src.models.orm.execution_workers import ExecutionWorker
from src.services.worker_pool.connection import CATEGORY, KEY, lock_connection
from src.worker.remote.protocol import HANDLER_CONCURRENCY_LIMITS

PlacementField = Literal["workflow_placement", "agent_placement"]
WORKFLOW_HANDLER = "workflow.execute"
AGENT_HANDLERS = ("agent.run", "agent.summarize", "agent.summarize_backfill")


def placement_for(
    rules: CloudflareCapacityRules, handler: str | None, job_type: str | None = None,
    *, cloud_compute_jobs: Collection[str] = (),
) -> CloudflarePlacement:
    if handler == WORKFLOW_HANDLER:
        mode = rules.workflow_placement
    elif handler in AGENT_HANDLERS:
        mode = rules.agent_placement
    elif job_type is not None and job_type in cloud_compute_jobs:
        mode = rules.app_build_placement if job_type in APP_BUILD_JOB_TYPES else rules.other_job_placement
    else:
        mode = "automatic"
    return "automatic" if mode == "prefer_cloudflare" else mode


PLACEMENT_KEY = "placement"


def _config_value(key: str):
    return select(cast(SystemConfig.value_json, JSONB)).where(
        SystemConfig.organization_id.is_(None),
        SystemConfig.category == CATEGORY,
        SystemConfig.key == key,
    ).scalar_subquery()


def _rules_config():
    return func.coalesce(_config_value(PLACEMENT_KEY), _config_value(KEY)["rules"], type_=JSONB())


async def load_placement_rules(db: AsyncSession) -> CloudflareCapacityRules:
    rules = await db.scalar(select(_rules_config()))
    return CloudflareCapacityRules.model_validate(rules or {})


async def save_placement_rules(db: AsyncSession, changes: CloudflareCapacityRules) -> None:
    await lock_connection(db)
    current = await load_placement_rules(db)
    rules = CloudflareCapacityRules.model_validate({
        **current.model_dump(), **changes.model_dump(exclude_unset=True),
    })
    row = await db.scalar(select(SystemConfig).where(
        SystemConfig.organization_id.is_(None), SystemConfig.category == CATEGORY,
        SystemConfig.key == PLACEMENT_KEY,
    ))
    if row is None:
        row = SystemConfig(category=CATEGORY, key=PLACEMENT_KEY, organization_id=None)
        db.add(row)
    row.value_json = rules.model_dump()
    await db.flush()


def has_legacy_capacity_configuration() -> bool:
    settings = get_settings()
    return bool(settings.worker_capacity_url and settings.worker_capacity_token)


def allows_execution_claim(
    incarnation_id: UUID | ColumnElement[UUID] | None,
    handler: Any,
    memory_request: Any,
    *,
    environment_scope: bool,
    execution_lane: Any = "normal",
    dispatch_id: Any = None,
    placement_field: PlacementField | None = None,
) -> ColumnElement[bool]:
    """Gate a queued claim using current policy and advertised ready capacity.

    Automatic gives compatible ready local workers first claim. A provider
    pin requires that provider even when it is temporarily unavailable.
    Fast Path always uses its existing lane and admission rules.
    """
    handler = literal(handler) if isinstance(handler, str) else handler
    rules = _rules_config()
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
        incarnation_id, mode, _config_value(KEY)["scope"].astext, memory_request,
        handler_available, dispatch_id=dispatch_id, environment_scope=environment_scope,
    )
    if isinstance(execution_lane, str):
        return eligible if execution_lane == "normal" else true()
    return (execution_lane != "normal") | eligible


def _allows_claim(
    incarnation_id: UUID | ColumnElement[UUID] | None,
    mode: Any,
    scope: Any,
    memory_request: Any,
    compatible: Callable[[Any], ColumnElement[bool]],
    *,
    environment_scope: bool,
    dispatch_id: Any = None,
) -> ColumnElement[bool]:
    if incarnation_id is None:
        return case(
            (mode.in_(("require_kubernetes", "require_cloudflare")), false()),
            else_=true(),
        )
    worker = aliased(ExecutionWorker)
    form = select(worker.form).where(worker.id == incarnation_id).scalar_subquery()
    same_provider = worker.capacity_scope == scope
    if environment_scope:
        # Legacy external configuration authenticates the worker against the
        # deployment token and has no onboarding scope row.
        same_provider = same_provider | scope.is_(None)
    is_cloudflare = select(worker.id).where(
        worker.id == incarnation_id, worker.form == "external", same_provider,
    ).exists()
    ready = aliased(ExecutionWorker)
    local_available = select(ready.id).where(
        ready.form.in_(("static", "job")),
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
        (mode == "require_kubernetes", func.coalesce(form == "job", false())),
        (form == "external", ~local_available),
        else_=True,
    )


def allows_platform_claim(
    incarnation_id: UUID | None,
    job_type: Any,
    memory_request: Any,
) -> ColumnElement[bool]:
    from src.jobs.platform.catalog import get_platform_job_metadata
    from src.services.worker_pool.demand import EXTERNAL_COMPUTE_PLATFORM_JOB_TYPES

    rules = _rules_config()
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
        incarnation_id, mode, _config_value(KEY)["scope"].astext, memory_request, compute_available,
        environment_scope=has_legacy_capacity_configuration(),
    )
