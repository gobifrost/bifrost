"""External resource adapter for canonical physical-worker capacity."""

import asyncio
import logging
import time
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import and_, select, update

from shared.models import CloudflareCapacityRules, WorkerCapacityProfile, WorkerCapacityReservation
from shared.worker_compute import (
    WORKER_IMAGE_COMPUTE_CAPABILITY_NAMES,
    WORKER_IMAGE_HANDLER_NAMES,
)
from src.config import Settings
from src.core.database import get_db_context
from src.models.orm.execution_workers import ExecutionWorker
from src.models.orm.platform_jobs import PlatformJob
from src.jobs.platform.policy import EXTERNAL_ISOLATED_BACKEND
from src.services.kubernetes_execution import KubernetesPolicy
from src.services.worker_pool.controller import (
    CapacityProfileRefreshRequired, LIVE_STATES, RECONCILE_SECONDS, SWEEP_SECONDS, WorkerCapacityController, _now, _withdraw_live,
)
from src.services.worker_pool.external_client import CapacityProtocolError, ExternalCapacityClient
from src.services.worker_pool.demand import EXTERNAL_COMPUTE_PLATFORM_JOB_TYPES
from src.services.worker_pool.external_policy import validate_external_policy
from src.services.worker_pool.liveness import silent_executor
from src.services.worker_pool.recovery import announce_lost_runs, end_runs_of_lost_worker
from src.services.worker_pool.sizing import JobSizing
from src.worker.remote.protocol import WORKER_DRAIN_GRACE_SECONDS
from src.services.work_dispatch import (
    DISPATCH_WAKE_FAMILIES,
    WAKE_PLATFORM_JOB,
    WAKE_SERVICE,
    listen_for_pool_wake,
    wait_for_next_pass,
)

logger = logging.getLogger(__name__)

class ExternalWorkerPoolController(WorkerCapacityController):
    def __init__(
        self, client: ExternalCapacityClient, settings: Settings, profile: WorkerCapacityProfile,
        *, hybrid: bool = False, rules: CloudflareCapacityRules | None = None,
    ) -> None:
        super().__init__(settings, worker_form="external")
        if profile.worker_version != self.version:
            raise CapacityProtocolError("Capacity provider build must match the running API build")
        self.client = client
        self.profile = profile
        self.hybrid = hybrid
        self.rules = rules or CloudflareCapacityRules()
        self.cleanup_states = ("lost", "retired")
        # Whether this pass has read the provider's capabilities.
        self._profile_read = False

    def _memory_environment(self, generation: int) -> dict[str, Any]:
        return {**super()._memory_environment(generation), "scope": self.profile.scope}

    def _managed_scope(self) -> Any:
        return and_(ExecutionWorker.form == "external", ExecutionWorker.capacity_scope == self.profile.scope)

    def _live_scope(self) -> str:
        return f"external:{self.profile.scope}"

    def _owns_managed_worker(self, worker: ExecutionWorker) -> bool:
        return worker.form == "external" and worker.capacity_scope == self.profile.scope

    def _cleanup_scope(self) -> Any:
        # An outage must not turn an unconfirmed physical deletion into an orphan.
        return and_(
            ExecutionWorker.state.in_(self.cleanup_states),
            ExecutionWorker.capacity_resource_deleted_at.is_(None),
        )

    def _binding_fields(self, worker_id: UUID) -> dict[str, Any]:
        if not self._profile_read:
            raise CapacityProfileRefreshRequired(self.refresh_profile)
        return {"capacity_scope": self.profile.scope, "version": self.profile.worker_version}

    def _planner_execution_handlers(self) -> tuple[str, ...]:
        return WORKER_IMAGE_HANDLER_NAMES

    def _planner_platform_job_types(self) -> frozenset[str]:
        return EXTERNAL_COMPUTE_PLATFORM_JOB_TYPES

    def _max_managed_workers(self, policy: KubernetesPolicy) -> int:
        return min(policy.max_workers, self.profile.max_workers)

    def _worker_contributes_to_planner(self, worker: ExecutionWorker) -> bool:
        return bool(
            set(worker.supported_handlers).intersection(WORKER_IMAGE_HANDLER_NAMES)
            or set(worker.supported_compute).intersection(WORKER_IMAGE_COMPUTE_CAPABILITY_NAMES)
        )

    def _sizing(self, policy: KubernetesPolicy, workers: Any) -> JobSizing:
        try:
            validate_external_policy(
                policy, self.profile, max_lifetime_seconds=self.settings.pool_max_lifetime_seconds,
                hybrid=self.hybrid,
            )
        except ValueError as exc:
            raise CapacityProtocolError(f"Worker policy differs from provider capabilities: {exc}") from exc
        fixed_mib = self.profile.memory_limit_bytes // 2**20
        return super()._sizing(
            replace(policy, worker_memory_mib=fixed_mib, largest_worker_mib=fixed_mib), workers,
        )

    async def reconcile(self) -> None:
        # Capabilities change only when the provider is redeployed. While this
        # provider holds no resource and no demand needs one, a pass sends it
        # nothing, so a provider that scales on request traffic can stop.
        # Every other pass reads them first, exactly as before.
        self._profile_read = False
        async with get_db_context() as db:
            held = await db.scalar(select(ExecutionWorker.id).where(
                self._managed_scope(), ExecutionWorker.state.in_(LIVE_STATES) | self._cleanup_scope(),
            ).limit(1))
        if held is not None:
            await self.refresh_profile()
        await super().reconcile()

    async def refresh_profile(self) -> None:
        current = await self.client.profile()
        if current.scope != self.profile.scope:
            raise CapacityProtocolError("Capacity provider scope changed; drain the original provider first")
        if current.worker_version != self.version:
            raise CapacityProtocolError("Capacity provider build must match the running API build")
        self.profile = current
        self._profile_read = True

    async def launch_for_demand(self, policy: KubernetesPolicy) -> list[UUID]:
        if self._profile_read:
            return await super().launch_for_demand(policy)
        # Plan with cached capabilities, but unwind the transaction at the
        # first reservation. Provider I/O happens only after releasing the
        # admission lock, then the normal planner rechecks demand and limits.
        try:
            return await super().launch_for_demand(policy)
        except (CapacityProfileRefreshRequired, CapacityProtocolError):
            await self.refresh_profile()
            return await super().launch_for_demand(policy)

    async def reconcile_worker(self, worker_id: UUID, policy: KubernetesPolicy) -> None:
        self._sizing(policy, [])
        if await self._settle_isolated_reservation(worker_id):
            return
        # Provider I/O never holds a DB connection or worker row lock. UUID
        # addressing and conditional commits make concurrent reconcilers safe.
        async with get_db_context() as db:
            worker = await db.scalar(select(ExecutionWorker).where(
                ExecutionWorker.id == worker_id, self._managed_scope(),
            ))
            if worker is None:
                return
            state, uid, limit = worker.state, worker.capacity_resource_uid, worker.memory_limit_bytes
            version = worker.version
            created_at = worker.created_at
            authenticated = worker.remote_launcher_id is not None
            deleted_at = worker.capacity_resource_deleted_at
        if state == "reserved" and version != self.profile.worker_version:
            # A provider rollout cannot relabel an already reserved incarnation.
            # Fence it before cleanup; queued demand may reserve a fresh UUID.
            await self._record_loss(worker_id, uid, "provider_version_changed", False)
            return
        if state in self.cleanup_states and deleted_at is not None:
            return
        resource = await self.client.get(worker_id, self.profile.scope)
        if uid is not None and resource is not None and resource.resource_uid != uid:
            raise CapacityProtocolError("Provider resource UID changed for an existing incarnation")
        if state in self.cleanup_states:
            if resource is None and uid is None:
                # Seal an unbound incarnation with a prepared tombstone. A
                # bare 404 cannot fence an earlier delayed PUT. Prepare never
                # starts a process; the exact-UID delete below prevents that
                # delayed mutation from ever resurrecting this worker.
                resource = await self.client.prepare(WorkerCapacityReservation(
                    worker_id=worker_id, worker_version=self.profile.worker_version,
                    memory_limit_bytes=self.profile.memory_limit_bytes,
                    max_lifetime_seconds=self.settings.pool_max_lifetime_seconds,
                    drain_grace_seconds=WORKER_DRAIN_GRACE_SECONDS,
                ), self.profile.scope)
            if resource is not None and resource.state != "deleted":
                await self.client.remove(worker_id, self.profile.scope, resource.resource_uid)
            # GET absence/a deleted tombstone or a validated DELETE response confirms
            # cleanup. Persist only for this still-terminal, unchanged incarnation.
            async with get_db_context() as db:
                receipt: dict[str, Any] = {"capacity_resource_deleted_at": _now()}
                if uid is None and resource is not None:
                    receipt["capacity_resource_uid"] = resource.resource_uid
                await db.execute(update(ExecutionWorker).where(
                    ExecutionWorker.id == worker_id, self._managed_scope(),
                    ExecutionWorker.state.in_(self.cleanup_states),
                    ExecutionWorker.capacity_resource_uid == uid,
                    ExecutionWorker.capacity_resource_deleted_at.is_(None),
                ).values(**receipt))
                await db.commit()
            return
        if resource is not None and resource.worker_version != version:
            raise CapacityProtocolError("Provider resource build changed for an existing incarnation")
        if state == "reserved":
            created = resource is None
            if resource is None:
                if limit is None:
                    raise CapacityProtocolError("Reserved worker has no immutable memory limit")
                resource = await self.client.prepare(WorkerCapacityReservation(
                    worker_id=worker_id, worker_version=version,
                    memory_limit_bytes=limit,
                    max_lifetime_seconds=self.settings.pool_max_lifetime_seconds,
                    drain_grace_seconds=WORKER_DRAIN_GRACE_SECONDS,
                ), self.profile.scope)
            if resource.state != "prepared":
                async with get_db_context() as db:
                    fresh = await db.scalar(select(ExecutionWorker.state).where(ExecutionWorker.id == worker_id))
                if fresh != "reserved":
                    return
                reason = "provider_started_before_binding" if resource.state in ("starting", "running") else "provider_resource_stopped"
                await self._record_loss(worker_id, uid, reason, False)
                return
            async with get_db_context() as db:
                bound = await db.scalar(update(ExecutionWorker).where(
                    ExecutionWorker.id == worker_id, self._managed_scope(),
                    ExecutionWorker.state == "reserved", ExecutionWorker.capacity_resource_uid.is_(None),
                ).values(
                    capacity_resource_uid=resource.resource_uid, state="starting",
                    launched_by=self.id if created else None,
                ).returning(ExecutionWorker.id))
                await db.commit()
            if bound is not None:
                await self.client.start(worker_id, self.profile.scope, resource.resource_uid)
            return
        if state not in ("starting", "ready", "draining"):
            return
        reason = None
        awaiting_launcher = state == "starting" and not authenticated
        if resource is None or resource.state in ("deleted", "stopped"):
            if resource is None and awaiting_launcher:
                if _now() - created_at >= timedelta(seconds=self.settings.pool_start_timeout_seconds):
                    reason = "start_timeout"
                elif _now() - created_at < timedelta(
                    seconds=self.settings.pool_provisioning_grace_seconds
                ):
                    # A provider read can lag a successful start. Only an
                    # absent resource during its bounded visibility window is
                    # ambiguous; explicit terminal reports still fence now.
                    return
                else:
                    reason = "provider_resource_stopped"
            else:
                reason = "provider_resource_stopped"
        elif awaiting_launcher:
            if _now() - created_at >= timedelta(seconds=self.settings.pool_start_timeout_seconds):
                reason = "start_timeout"
            elif resource.state == "prepared":
                assert uid is not None
                await self.client.start(worker_id, self.profile.scope, uid)
                return
        elif resource.state == "prepared":
            reason = "provider_resource_regressed"
        elif self.reachability.steady():
            reason = "heartbeat_lost"
        if reason is not None:
            await self._record_loss(worker_id, uid, reason, resource is not None and resource.out_of_memory)

    async def _settle_isolated_reservation(self, worker_id: UUID) -> bool:
        """Retire an orphan/finished one-job resource through this lifecycle."""
        async with get_db_context() as db:
            worker = await db.scalar(select(ExecutionWorker).where(
                ExecutionWorker.id == worker_id, self._managed_scope(),
                ExecutionWorker.isolated_platform_job_id.is_not(None),
                ExecutionWorker.state.in_(("reserved", "starting", "ready")),
            ).with_for_update())
            if worker is None:
                return False
            job = await db.get(PlatformJob, worker.isolated_platform_job_id)
            queued = bool(
                job is not None and job.execution_backend == EXTERNAL_ISOLATED_BACKEND
                and job.status == "queued"
                and job.attempt + 1 == worker.isolated_platform_job_attempt
            )
            running = bool(
                job is not None and job.execution_backend == EXTERNAL_ISOLATED_BACKEND
                and job.status in ("running", "cancel_requested")
                and job.attempt == worker.isolated_platform_job_attempt
                and job.executor_worker_id == worker.id
            )
            if queued and (
                worker.memory_budget_bytes is None
                or worker.memory_budget_bytes >= job.memory_required_bytes
            ):
                return False
            if running:
                return False
            worker.end_reason = "isolated_capacity_unfit" if queued else "isolated_job_finished"
            if worker.remote_launcher_id is None:
                worker.state, worker.ended_at = "retired", _now()
            else:
                worker.state = "draining"
            await db.commit()
            return True

    async def _record_loss(self, worker_id: UUID, uid: str | None, reason: str, out_of_memory: bool) -> None:
        isolated_claim: tuple[UUID, UUID] | None = None
        async with get_db_context() as db:
            worker = await db.scalar(select(ExecutionWorker).where(
                ExecutionWorker.id == worker_id, self._managed_scope(),
                ExecutionWorker.capacity_resource_uid == uid,
                ExecutionWorker.state.in_(("reserved", "starting", "ready", "draining")),
            ).with_for_update())
            if worker is None:
                return
            if reason == "heartbeat_lost" and not await db.scalar(select(ExecutionWorker.id).where(
                ExecutionWorker.id == worker_id, silent_executor(),
            )):
                return
            if reason == "start_timeout" and (worker.state != "starting" or worker.remote_launcher_id is not None):
                return
            self._lose(worker, "out_of_memory" if out_of_memory else reason, _now())
            if worker.isolated_platform_job_id is not None:
                job = await db.get(PlatformJob, worker.isolated_platform_job_id)
                if (job is not None and job.status in ("running", "cancel_requested")
                        and job.attempt == worker.isolated_platform_job_attempt
                        and job.executor_worker_id == worker.id and job.lease_token is not None):
                    isolated_claim = job.id, job.lease_token
            ended = await end_runs_of_lost_worker(db, worker.id, out_of_memory=out_of_memory)
            await db.commit()
        await announce_lost_runs(ended)
        if isolated_claim is not None:
            from src.jobs.schedulers.platform_jobs import _handle_runner_loss

            await _handle_runner_loss(
                *isolated_claim,
                error_code="memory_pressure" if out_of_memory else "runner_lost",
                error_message=("The isolated worker exceeded its memory limit." if out_of_memory
                               else "The isolated physical worker stopped before the job completed."),
            )


async def external_worker_pool_loop(stop_event: asyncio.Event, settings: Settings) -> None:
    """Run Cloud capacity alone, refreshing the canonical connection each pass."""
    async with httpx.AsyncClient() as http:
        client: ExternalCapacityClient | None = None
        controller: ExternalWorkerPoolController | None = None
        connection_identity: tuple[str, str, object] | None = None
        wake = asyncio.Event()
        listener = asyncio.create_task(
            listen_for_pool_wake(
                settings.redis_url,
                {
                    **{family: wake for family in DISPATCH_WAKE_FAMILIES},
                    WAKE_PLATFORM_JOB: wake,
                    WAKE_SERVICE: wake,
                },
            )
        )
        try:
            while not stop_event.is_set():
                started = time.monotonic()
                try:
                    from src.services.worker_pool.connection import load_capacity_provider_connection

                    async with get_db_context() as db:
                        connection = await load_capacity_provider_connection(db, settings)
                    if connection is None:
                        controller = None
                        client = None
                        connection_identity = None
                        await wait_for_next_pass(
                            stop_event, wake, since=started, spacing=RECONCILE_SECONDS, sweep=SWEEP_SECONDS,
                        )
                        continue
                    identity = (connection.endpoint, connection.token, connection.generation)
                    if identity != connection_identity:
                        client = ExternalCapacityClient(connection.endpoint, connection.token, http=http)
                        controller = None
                        connection_identity = identity
                    assert client is not None
                    if controller is None:
                        controller = ExternalWorkerPoolController(
                            client, settings, await client.profile(), rules=connection.rules,
                        )
                    else:
                        controller.rules = connection.rules
                    if await controller.reachability.check():
                        await controller.reconcile()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("External worker capacity reconciliation failed")
                await wait_for_next_pass(
                    stop_event, wake, since=started, spacing=RECONCILE_SECONDS, sweep=SWEEP_SECONDS,
                )
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
            if controller is not None:
                await _withdraw_live(controller.id)
