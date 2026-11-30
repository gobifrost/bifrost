"""Settings -> Kubernetes: worker scaling and isolated-job policy.

One ``SystemConfig`` row (``kubernetes`` / ``remote_execution``) holds every
setting: the scaling of worker Jobs, whether build-class platform jobs run
isolated in their own pod, which types do, and per-type concurrency. A field
never stored takes its default. Every write merges into the stored payload
under a transaction advisory lock, so editing one field never erases another.

On start, before the Kubernetes loops run, each field never stored takes the
deployment variable it replaces, once (``import_kubernetes_policy_from_env``),
and records where it came from until an admin edits it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import uuid4

import httpx
from sqlalchemy import exists, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from src.jobs.platform.catalog import (
    PlatformJobMetadata,
    get_platform_job_metadata,
    list_platform_job_metadata,
)
from src.jobs.platform.policy import PlatformJobPolicy
from src.core.database import get_db_context
from src.models.contracts.kubernetes import (
    POLICY_BOUNDS,
    KubernetesExecutionJobType,
    KubernetesExecutionSettings,
    KubernetesPolicyProvenance,
    KubernetesPolicyValues,
    KubernetesStatus,
)
from src.models.orm.config import SystemConfig
from src.models.orm.work_dispatches import WorkDispatch
from src.services.deployment_environment import (
    KUBERNETES_POLICY_VARIABLES,
    set_variables,
    unread_environment_variables,
)
from src.services.worker_pool.external_client import (
    CapacityProtocolError,
    CapacityProviderUnavailable,
    ExternalCapacityClient,
)
from src.services.worker_pool.connection import load_capacity_provider_connection
from src.services.worker_pool.external_policy import validate_external_policy

logger = logging.getLogger(__name__)

KUBERNETES_CONFIG_CATEGORY = "kubernetes"
KUBERNETES_CONFIG_KEY = "remote_execution"
IMPORT_LOCK = "bifrost:kubernetes-settings:import"
PROVENANCE_KEY = "imported_from_env"

#: Job types isolated before anyone touches Settings. These are the measured
#: high-memory compilers; anything classified later defaults off until
#: explicitly enabled here.
DEFAULT_REMOTE_JOB_TYPES = frozenset(
    {
        "application.deploy",
        "application.sdk_update",
        "solution.deploy",
        "solution.export",
        "solution.git_sync",
    }
)


@dataclass(frozen=True)
class KubernetesPolicy:
    """The settings in effect: stored values, else defaults."""

    warm_workers: int = 1
    cloudflare_warm_workers: int | None = None
    max_workers: int = 6
    worker_memory_mib: int = 2048
    largest_worker_mib: int = 8192
    idle_seconds: int = 300
    isolated_jobs_enabled: bool = False
    max_isolated_pods: int = 2
    reserved_fast_path_workers: int = 0
    auto_priority_app_workflows: bool = False
    enabled_job_types: frozenset[str] = DEFAULT_REMOTE_JOB_TYPES
    max_concurrency: Mapping[str, int] = field(default_factory=dict)


def provider_warm_workers(policy: KubernetesPolicy, form: str, *, kubernetes_available: bool) -> int:
    if form == "job":
        return policy.warm_workers
    if form == "external":
        if policy.cloudflare_warm_workers is not None:
            return policy.cloudflare_warm_workers
        # Preserve the previous single pool minimum until Cloudflare is configured explicitly.
        return 0 if kubernetes_available else policy.warm_workers
    return 0


class PlatformJobPolicyView(Protocol):
    job_type: str
    policy: PlatformJobPolicy


def effective_job_max_concurrency(
    definition: PlatformJobPolicyView, policy: KubernetesPolicy,
) -> int | None:
    """Resolve the same product concurrency policy for claims and capacity."""
    return policy.max_concurrency.get(definition.job_type, definition.policy.max_concurrency)


#: The scalar settings an admin edits on the page (and the import fills).
POLICY_FIELDS = tuple(
    item.name
    for item in fields(KubernetesPolicy)
    if item.name not in ("enabled_job_types", "max_concurrency")
)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _policy_from(payload: Mapping[str, Any]) -> KubernetesPolicy:
    values: dict[str, Any] = {}
    for name in POLICY_FIELDS:
        value = payload.get(name)
        if name in ("isolated_jobs_enabled", "auto_priority_app_workflows"):
            if isinstance(value, bool):
                values[name] = value
        elif _is_int(value):
            values[name] = value
    types = payload.get("enabled_job_types")
    if isinstance(types, list):
        values["enabled_job_types"] = frozenset(
            job_type for job_type in types if isinstance(job_type, str)
        )
    concurrency = payload.get("max_concurrency")
    if isinstance(concurrency, dict):
        values["max_concurrency"] = {
            job_type: value
            for job_type, value in concurrency.items()
            if isinstance(job_type, str) and _is_int(value) and 1 <= value <= 32
        }
    return KubernetesPolicy(**values)


def _validate_consistent(policy: KubernetesPolicy) -> None:
    for name, (low, high) in POLICY_BOUNDS.items():
        value = getattr(policy, name)
        if value is not None and not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}")
    if policy.warm_workers > policy.max_workers:
        raise ValueError("Warm workers must not exceed max workers")
    if policy.warm_workers + policy.reserved_fast_path_workers > policy.max_workers:
        raise ValueError(
            "Warm workers plus reserved Fast Path workers must not exceed max workers"
        )
    if policy.reserved_fast_path_workers >= policy.max_workers:
        raise ValueError("Reserved Fast Path workers must leave capacity for Normal work")
    if policy.worker_memory_mib > policy.largest_worker_mib:
        raise ValueError("Worker memory must not exceed the largest worker")


def _memory_request_mib() -> int:
    """The deployment's worker memory request; a worker's limit is never below it."""
    from src.config import get_settings

    return get_settings().pool_worker_memory_request_mib


def validate_policy(policy: KubernetesPolicy, *, memory_request_mib: int) -> None:
    """Raise ``ValueError`` for a value out of range, an inconsistent pair, or
    Worker memory below the deployment's memory request (no worker Job or
    isolated pod could be created)."""
    _validate_consistent(policy)
    if policy.worker_memory_mib < memory_request_mib:
        raise ValueError(
            "Worker memory must be at least the worker memory request "
            f"({memory_request_mib} MiB, BIFROST_POOL_WORKER_MEMORY_REQUEST_MIB)"
        )


async def _stored_config(db: AsyncSession) -> SystemConfig | None:
    result = await db.execute(
        select(SystemConfig).where(
            SystemConfig.category == KUBERNETES_CONFIG_CATEGORY,
            SystemConfig.key == KUBERNETES_CONFIG_KEY,
            SystemConfig.organization_id.is_(None),
        ).execution_options(populate_existing=True)
    )
    return result.scalars().first()


async def _stored_payload(db: AsyncSession) -> dict[str, Any]:
    config = await _stored_config(db)
    return dict(config.value_json or {}) if config is not None else {}


async def load_kubernetes_policy(db: AsyncSession) -> KubernetesPolicy:
    """The settings in effect. Controllers read this every pass."""
    return _policy_from(await _stored_payload(db))


async def lock_kubernetes_policy(db: AsyncSession, *, shared: bool = False) -> None:
    """Serialize settings edits with admission to an exclusively reserved lane."""
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    await db.execute(
        text(f"SELECT {function}(hashtext(:key))"),
        {"key": f"{KUBERNETES_CONFIG_CATEGORY}/{KUBERNETES_CONFIG_KEY}"},
    )


async def _merge(
    db: AsyncSession,
    mutate: Callable[[dict[str, Any]], bool],
    *,
    updated_by: str,
) -> None:
    """Read, change and write the stored payload under its advisory lock.

    ``mutate`` changes the payload in place and returns whether it changed
    anything; nothing is written when it did not. The lock is held until the
    caller's transaction ends.
    """
    await lock_kubernetes_policy(db)
    config = await _stored_config(db)
    payload = dict(config.value_json or {}) if config is not None else {}
    if not mutate(payload):
        return
    if config is None:
        db.add(
            SystemConfig(
                id=uuid4(),
                category=KUBERNETES_CONFIG_CATEGORY,
                key=KUBERNETES_CONFIG_KEY,
                value_json=payload,
                organization_id=None,
                created_by=updated_by,
                updated_by=updated_by,
            )
        )
    else:
        config.value_json = payload
        config.updated_at = datetime.now(timezone.utc)
        config.updated_by = updated_by
    await db.flush()


def _edit(payload: dict[str, Any], name: str, value: Any) -> None:
    """An admin edit: store the value and forget where it was imported from."""
    payload[name] = value
    provenance = dict(payload.get(PROVENANCE_KEY) or {})
    if provenance.pop(name, None) is not None:
        payload[PROVENANCE_KEY] = provenance


def _parse_imported(name: str, raw: str) -> Any:
    """The setting's value for a deployment variable, or None when invalid."""
    value = raw.strip()
    if name in ("isolated_jobs_enabled", "auto_priority_app_workflows"):
        return {"kubernetes": True, "local": False}.get(value.lower())
    if name == "enabled_job_types":
        listed = {part.strip() for part in value.split(",") if part.strip()}
        return sorted(DEFAULT_REMOTE_JOB_TYPES & listed) if listed else None
    try:
        number = int(value)
    except ValueError:
        return None
    low, high = POLICY_BOUNDS[name]
    return number if low <= number <= high else None


async def import_kubernetes_policy_from_env(
    db: AsyncSession, environ: Mapping[str, str]
) -> list[str]:
    """Give each setting never stored the deployment variable it replaces.

    Runs under its own blocking advisory lock, so of several replicas
    starting at once one imports and the others find the values stored.
    Records ``imported_from_env`` per field. An invalid value, a Worker memory
    below the deployment's memory request, or a value that conflicts with
    one already stored is skipped with a warning.

    The import keeps what the variables did before: the controller sized
    its largest worker as the larger of the two memory variables, and never
    launched more than max workers. So Worker memory above the largest
    worker raises the largest worker to it, and warm workers above max
    workers are lowered to max, unless that field is already stored. The
    merged result is validated; nothing is stored that a later edit would
    have to undo. Commits; returns the fields imported.
    """
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": IMPORT_LOCK}
    )
    present = set_variables(environ)
    memory_request_mib = _memory_request_mib()
    imported: list[str] = []
    at = datetime.now(timezone.utc).isoformat()

    def skip(variable: str, reason: str) -> None:
        logger.warning("Ignoring %s: %s", variable, reason)

    def mutate(payload: dict[str, Any]) -> bool:
        provenance = dict(payload.get(PROVENANCE_KEY) or {})
        values: dict[str, Any] = {}
        for name, variable in KUBERNETES_POLICY_VARIABLES.items():
            if name in payload or variable not in present:
                continue
            value = _parse_imported(name, present[variable])
            if value is None:
                skip(
                    variable, "not a valid value for this setting; the default applies"
                )
                continue
            if name == "worker_memory_mib" and value < memory_request_mib:
                skip(
                    variable,
                    f"below the worker memory request ({memory_request_mib} MiB); "
                    "the default applies",
                )
                continue
            values[name] = value
            provenance[name] = {"variable": variable, "at": at}

        merged = _policy_from({**payload, **values})
        if merged.worker_memory_mib > merged.largest_worker_mib:
            if "largest_worker_mib" in payload:
                skip(
                    KUBERNETES_POLICY_VARIABLES["worker_memory_mib"],
                    "above the largest worker stored in Settings",
                )
                del values["worker_memory_mib"]
                provenance.pop("worker_memory_mib")
            else:
                values["largest_worker_mib"] = merged.worker_memory_mib
                provenance["largest_worker_mib"] = {
                    "variable": KUBERNETES_POLICY_VARIABLES["worker_memory_mib"],
                    "at": at,
                }
        if merged.warm_workers > merged.max_workers:
            if "warm_workers" in payload:
                skip(
                    KUBERNETES_POLICY_VARIABLES["max_workers"],
                    "below the warm workers stored in Settings",
                )
                del values["max_workers"]
                provenance.pop("max_workers")
            else:
                values["warm_workers"] = merged.max_workers

        if not values:
            return False
        _validate_consistent(_policy_from({**payload, **values}))
        payload.update(values)
        payload[PROVENANCE_KEY] = provenance
        imported.extend(values)
        return True

    await _merge(db, mutate, updated_by="environment import")
    await db.commit()
    if imported:
        logger.info(
            "Imported Kubernetes settings from the environment",
            extra={"fields": imported},
        )
    return imported


class KubernetesExecutionService:
    def __init__(self, db: AsyncSession) -> None:
        self.session = db

    @staticmethod
    def _require_build_class(job_type: str) -> PlatformJobMetadata:
        definition = get_platform_job_metadata(job_type)
        if definition is None or definition.policy.execution_class != "build":
            raise KeyError(f"Not a remotely-eligible job type: {job_type}")
        return definition

    async def enabled_job_types(self) -> frozenset[str]:
        return (await load_kubernetes_policy(self.session)).enabled_job_types

    async def is_remote_enabled(self, job_type: str) -> bool:
        return job_type in await self.enabled_job_types()

    async def set_job_type_enabled(
        self, job_type: str, enabled: bool, *, updated_by: str
    ) -> None:
        """Toggle one build-class job type."""
        self._require_build_class(job_type)

        def mutate(payload: dict[str, Any]) -> bool:
            current = set(_policy_from(payload).enabled_job_types)
            if enabled:
                current.add(job_type)
            else:
                current.discard(job_type)
            _edit(payload, "enabled_job_types", sorted(current))
            return True

        await _merge(self.session, mutate, updated_by=updated_by)

    async def set_job_type_concurrency(
        self, job_type: str, value: int | None, *, updated_by: str
    ) -> None:
        """Override one build-class job type's concurrency (None clears it)."""
        self._require_build_class(job_type)
        if value is not None and not 1 <= value <= 32:
            raise ValueError("max_concurrency must be between 1 and 32")

        def mutate(payload: dict[str, Any]) -> bool:
            current = dict(_policy_from(payload).max_concurrency)
            if value is None:
                current.pop(job_type, None)
            else:
                current[job_type] = value
            payload["max_concurrency"] = dict(sorted(current.items()))
            return True

        await _merge(self.session, mutate, updated_by=updated_by)

    async def update_policy(
        self, changes: Mapping[str, Any], *, updated_by: str
    ) -> None:
        """Change some scaling and isolation settings.

        The resulting settings are validated as a whole; ``ValueError``
        leaves everything as it was.
        """
        unknown = set(changes) - set(POLICY_FIELDS)
        if unknown:
            raise ValueError(f"Unknown settings: {', '.join(sorted(unknown))}")
        missing = sorted(
            name for name, value in changes.items() if value is None and name != "cloudflare_warm_workers"
        )
        if missing:
            raise ValueError(f"A value is required for: {', '.join(missing)}")

        memory_request_mib = _memory_request_mib()
        from src.config import get_settings

        settings = get_settings()
        profile = None
        kubernetes_available = False
        # The connection read must finish before provider I/O so no database
        # transaction stays open while the remote capacity endpoint is slow.
        async with get_db_context() as connection_db:
            connection = await load_capacity_provider_connection(connection_db, settings)
        if connection is not None:
            from src.services.kubernetes_control import kubernetes_capacity_available

            kubernetes_available = await kubernetes_capacity_available(settings)
            # Fetch before the policy advisory lock; a slow provider must not
            # block other administrators while holding the settings lock.
            try:
                async with httpx.AsyncClient() as http:
                    client = ExternalCapacityClient(
                        connection.endpoint, connection.token,
                        http=http,
                    )
                    profile = await client.profile()
            except (httpx.HTTPError, CapacityProtocolError, ValueError) as exc:
                raise CapacityProviderUnavailable(
                    "Cannot verify capacity provider limits; worker settings were not saved"
                ) from exc

        await lock_kubernetes_policy(self.session)
        current = await load_kubernetes_policy(self.session)
        requested_reserved = changes.get("reserved_fast_path_workers", current.reserved_fast_path_workers)
        if current.reserved_fast_path_workers and requested_reserved == 0:
            from shared.execution_lanes import has_static_fast_path_capacity
            from src.models.enums import ExecutionStatus
            from src.models.orm.executions import Execution

            if not await has_static_fast_path_capacity(self.session):
                # One statement sees one snapshot while the promoter moves
                # SCHEDULED -> dispatch atomically; separate reads could miss both.
                waiting = await self.session.scalar(select(
                    exists().where(WorkDispatch.execution_lane == "fast_path")
                    | exists().where(
                        Execution.execution_lane == "fast_path",
                        Execution.status == ExecutionStatus.SCHEDULED,
                    )
                ))
                if waiting:
                    raise ValueError("Dedicated Fast Path capacity is still needed by queued or scheduled runs")

        def mutate(payload: dict[str, Any]) -> bool:
            for name, value in changes.items():
                _edit(payload, name, value)
            updated = _policy_from(payload)
            validate_policy(updated, memory_request_mib=memory_request_mib)
            if profile is not None:
                validate_external_policy(
                    updated, profile, max_lifetime_seconds=settings.pool_max_lifetime_seconds,
                    hybrid=kubernetes_available,
                )
                cloud_warm = updated.cloudflare_warm_workers
                if cloud_warm is not None:
                    if cloud_warm > profile.max_workers:
                        raise ValueError("Cloudflare warm workers must not exceed the Cloudflare worker limit")
                    local_floor = updated.warm_workers + updated.reserved_fast_path_workers if kubernetes_available else 0
                    if cloud_warm + local_floor > updated.max_workers:
                        raise ValueError("Provider warm and Fast Path workers must fit within Max Workers")
            return bool(changes)

        await _merge(self.session, mutate, updated_by=updated_by)

    async def effective_max_concurrency(
        self, definition: PlatformJobPolicyView
    ) -> int | None:
        """UI override wins when set, otherwise the code policy default."""
        return effective_job_max_concurrency(definition, await load_kubernetes_policy(self.session))

    async def describe(self, environ: Mapping[str, str]) -> KubernetesExecutionSettings:
        """Everything Settings -> Kubernetes shows."""
        from src.services.legacy_broker_drain import legacy_broker_drained

        payload = await _stored_payload(self.session)
        policy = _policy_from(payload)
        provenance: dict[str, KubernetesPolicyProvenance] = {}
        stored_provenance = payload.get(PROVENANCE_KEY)
        if isinstance(stored_provenance, dict):
            for name, entry in stored_provenance.items():
                if isinstance(entry, dict):
                    provenance[name] = KubernetesPolicyProvenance(
                        variable=entry.get("variable"),
                        imported_at=entry.get("at"),
                    )
        items = [
            KubernetesExecutionJobType(
                job_type=definition.job_type,
                title=definition.display_name or definition.job_type,
                description=definition.description or "",
                enabled=definition.job_type in policy.enabled_job_types,
                default_enabled=definition.job_type in DEFAULT_REMOTE_JOB_TYPES,
                max_concurrency=policy.max_concurrency.get(definition.job_type),
                default_max_concurrency=definition.policy.max_concurrency,
            )
            for definition in sorted(
                (
                    definition
                    for definition in list_platform_job_metadata()
                    if definition.policy.execution_class == "build"
                ),
                key=lambda definition: definition.job_type,
            )
        ]
        from src.models.orm.execution_workers import ExecutionWorker

        ready_fast = await self.session.scalar(select(func.count()).select_from(ExecutionWorker).where(
            ExecutionWorker.form == "job",
            ExecutionWorker.execution_lane == "fast_path",
            ExecutionWorker.state == "ready",
            ExecutionWorker.memory_budget_bytes > 0,
        ))
        return KubernetesExecutionSettings(
            fast_path_ready_workers=ready_fast or 0,
            policy=KubernetesPolicyValues(
                **{name: getattr(policy, name) for name in POLICY_FIELDS}
            ),
            imported_from_env=provenance,
            job_types=items,
            unread_variables=unread_environment_variables(
                environ, broker_drained=await legacy_broker_drained(self.session)
            ),
        )

    @staticmethod
    async def status() -> KubernetesStatus:
        from src.config import get_settings
        from src.services.kubernetes_control import kubernetes_capacity_available

        return KubernetesStatus(configured=await kubernetes_capacity_available(get_settings()))


async def decide_execution_backend(
    db: AsyncSession, definition: PlatformJobPolicyView
) -> str:
    """Local or isolated placement for one enqueue.

    A build-class job runs isolated when isolated jobs are on and its type
    is enabled in Settings -> Kubernetes.
    """
    if definition.policy.execution_class != "build":
        return "local"
    policy = await load_kubernetes_policy(db)
    if policy.isolated_jobs_enabled and definition.job_type in policy.enabled_job_types:
        from src.config import get_settings
        from src.jobs.platform.catalog import get_platform_job_metadata
        from src.jobs.platform.policy import EXTERNAL_ISOLATED_BACKEND
        from src.services.kubernetes_control import kubernetes_capacity_available
        from src.services.worker_pool.connection import load_capacity_provider_connection
        from src.services.worker_pool.demand import EXTERNAL_COMPUTE_PLATFORM_JOB_TYPES
        from src.services.worker_pool.placement import load_placement_rules, placement_for
        from shared.worker_compute import WORKER_IMAGE_COMPUTE_CAPABILITY_NAMES

        settings = get_settings()
        connection = await load_capacity_provider_connection(db, settings)
        rules = await load_placement_rules(db)
        mode = placement_for(
            rules, None, definition.job_type, cloud_compute_jobs=EXTERNAL_COMPUTE_PLATFORM_JOB_TYPES,
        )
        if mode == "require_cloudflare":
            return EXTERNAL_ISOLATED_BACKEND
        if mode == "require_kubernetes" or await kubernetes_capacity_available(settings):
            return "kubernetes"
        metadata = get_platform_job_metadata(definition.job_type)
        if (connection is not None and metadata is not None
                and metadata.compute_capability is not None
                and metadata.required_compute_capabilities.issubset(WORKER_IMAGE_COMPUTE_CAPABILITY_NAMES)):
            return EXTERNAL_ISOLATED_BACKEND
        return "kubernetes"
    return "local"
