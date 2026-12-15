"""Durable managed-Solution Git update handler."""

from __future__ import annotations

import logging
from uuid import UUID

from pydantic import BaseModel

from shared.app_build_errors import AppBuildMemoryError
from src.core.database import get_db_context
from src.jobs.platform.base import (
    PlatformJobContext,
    PlatformJobFailure,
    define_platform_job,
)
from src.models.orm.solutions import Solution
from src.services.solutions.deploy_authorization import (
    SolutionPermissionPrecheckFailed, solution_deploy_requester,
)

logger = logging.getLogger(__name__)


class SolutionGitSyncPayload(BaseModel):
    solution_id: UUID
    # Automatic delivery records the commit observed by its trigger. The sync
    # still checks out the configured tracking ref at execution time: a queued
    # job must never deploy an older commit after a newer push/release arrives.
    target_sha: str | None = None
    automatic: bool = False
    git_source_id: UUID | None = None
    git_source_generation: str | None = None
    git_repo_url: str | None = None
    git_tracking: str | None = None
    git_ref: str | None = None
    repo_subpath: str | None = None
    organization_id: UUID | None = None
    git_auto_deploy_user_id: UUID | None = None
    git_auto_deploy: str | None = None


async def run_solution_git_sync(
    context: PlatformJobContext,
    payload: SolutionGitSyncPayload,
) -> dict:
    """Pull one connected Solution through its existing single-writer sync."""
    from src.services.solutions.deploy import SolutionFinalizeIncomplete, SolutionTableDataConflict
    from src.services.solutions.git_sync import (
        NotASolutionWorkspace,
        StaleAutomaticDelivery,
        sync,
    )

    await context.report("Loading connected Solution", percent=5)
    async with get_db_context() as db:
        solution = await db.get(Solution, payload.solution_id)
        if solution is None:
            raise PlatformJobFailure("solution_not_found", "Solution not found.")
        if not solution.git_connected:
            raise PlatformJobFailure(
                "solution_not_git_connected",
                "This install is not git-connected; use deploy instead.",
            )
        if not solution.git_repo_url:
            raise PlatformJobFailure(
                "solution_git_remote_missing",
                "This git-connected install has no git_repo_url to pull from.",
            )
        if payload.automatic:
            from src.services.solutions.automation import (
                automatic_delivery_caller,
                delivery_source_generation,
            )

            try:
                source_generation = await delivery_source_generation(db, solution)
            except Exception:  # noqa: BLE001 - changed/disabled credentials fence this job
                source_generation = None

            if (
                solution.status != "active"
                or solution.git_auto_deploy == "off"
                or solution.git_tracking not in {"branch", "latest_release"}
                or solution.git_source_id != payload.git_source_id
                or solution.git_repo_url != payload.git_repo_url
                or solution.git_tracking != payload.git_tracking
                or solution.git_ref != payload.git_ref
                or solution.repo_subpath != payload.repo_subpath
                or solution.organization_id != payload.organization_id
                or solution.git_auto_deploy_user_id != payload.git_auto_deploy_user_id
                or str(solution.git_auto_deploy_user_id) != context.requested_by_user_id
                or solution.git_auto_deploy != payload.git_auto_deploy
                or source_generation != payload.git_source_generation
                or await automatic_delivery_caller(db, solution) is None
            ):
                raise PlatformJobFailure(
                    "automatic_delivery_stale",
                    "Automatic delivery was changed, disabled, or no longer authorized before this job started.",
                )

        await context.report("Pulling Solution repository", percent=15)
        try:
            with solution_deploy_requester(context.requested_by_user_id):
                synced = await sync(db, solution, expected_sha=payload.target_sha)
        except SolutionPermissionPrecheckFailed as exc:
            raise PlatformJobFailure(
                "solution_permissions_missing", str(exc),
                result={"missing_permissions": exc.missing},
            ) from exc
        except NotASolutionWorkspace as exc:
            raise PlatformJobFailure("invalid_solution_workspace", str(exc)) from exc
        except StaleAutomaticDelivery as exc:
            raise PlatformJobFailure("automatic_delivery_stale", str(exc)) from exc
        except SolutionTableDataConflict as exc:
            raise PlatformJobFailure("solution_table_data_conflict", str(exc)) from exc
        except SolutionFinalizeIncomplete as exc:
            raise PlatformJobFailure(
                "solution_git_finalize_incomplete",
                "Solution update committed but source storage was unavailable after "
                "retries. Retry the Git update to complete it.",
                retryable=True,
            ) from exc
        except AppBuildMemoryError as exc:
            raise PlatformJobFailure("memory_pressure", str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - job records the safe failure
            logger.exception(
                "Managed Solution Git sync failed",
                extra={"solution_id": str(payload.solution_id)},
            )
            raise PlatformJobFailure(
                "solution_git_sync_failed",
                "Solution update from Git failed; correct the repository and retry.",
                retryable=True,
            ) from exc

        if not synced:
            raise PlatformJobFailure(
                "solution_git_sync_deferred",
                "Another Solution writer is active; retrying the Git update.",
                retryable=True,
            )

        if solution.update_available_version is not None:
            solution.update_available_version = None
            await db.commit()

    await context.report("Solution update complete", percent=100)
    await context.log(
        "info",
        "solution_git_sync_completed",
        f"Solution Git update {payload.solution_id} completed",
    )
    return {"solution_id": str(payload.solution_id), "status": "synced"}


SOLUTION_GIT_SYNC_DEFINITION = define_platform_job(
    "solution.git_sync", SolutionGitSyncPayload, run_solution_git_sync,
    historical_payload_models={1: SolutionGitSyncPayload, 2: SolutionGitSyncPayload},
)
