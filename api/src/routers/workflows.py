"""
Workflows Router

Handles workflow discovery, execution, and validation.

Note: Workflows are discovered by the Discovery container and synced to the
database. This router queries the database for workflow metadata, providing
fast O(1) lookups instead of file system scanning.

Organization Scoping:
- Workflows with organization_id = NULL are global (available to all orgs)
- Workflows with organization_id set are org-scoped
- Queries filter: global + user's org (unless platform admin requests all)
"""

import logging
from typing import Any
from uuid import UUID

from datetime import datetime, timezone

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import delete, distinct, func, select

# Import existing Pydantic models for API compatibility
from src.models import (
    AssignRolesToWorkflowRequest,
    CompatibleReplacement,
    CompatibleReplacementsResponse,
    DeactivateWorkflowResponse,
    DeleteWorkflowRequest,
    EntityUsage,
    OrphanedWorkflowInfo,
    OrphanedWorkflowsResponse,
    RecreateFileResponse,
    RegisterWorkflowRequest,
    RegisterWorkflowResponse,
    RemapWorkflowRequest,
    RemapWorkflowResponse,
    ReplaceWorkflowRequest,
    ReplaceWorkflowResponse,
    WorkflowExecutionRequest,
    WorkflowExecutionResponse,
    WorkflowMetadata,
    WorkflowParameter,
    WorkflowReference,
    WorkflowRolesResponse,
    WorkflowUpdateRequest,
    WorkflowUsageStats,
    WorkflowValidationRequest,
    WorkflowValidationResponse,
)
from src.models import Workflow as WorkflowORM
from src.models.orm.workflow_roles import WorkflowRole
from src.models.orm.forms import Form, FormField
from src.models.orm.applications import Application
from src.models.orm.agents import Agent, AgentTool
from src.models.orm.users import Role
from src.services.solutions.guard import (
    assert_entity_id_not_solution_managed,
    assert_not_solution_managed,
)

from src.core.auth import Context, CurrentActiveUser
from src.core.db_deps import DbSession
from src.core.log_safety import log_safe
from src.services.audit import emit_audit
from src.services.operation_catalog import operation_route
from shared.identities import validate_run_identity
from shared.run_lineage import identity_lineage
from src.models.contracts.identities import IdentityPublic
from src.models.contracts.recommended_access import RecommendedAccess
from src.models.contracts.workflow_permissions import WorkflowPermissionMode
from src.services.authorization.enforce import (
    load_caller,
    require_permission,
    user_reach,
)
from src.services.identities import list_run_identities, require_delegation
from src.services.recommended_access import recommended_access
from src.models.orm.solution_workflow_permission_requests import SolutionWorkflowPermissionRequest
from src.services.workflow_permissions import get_default_workflow_permission_mode, workflow_permission_requests

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/workflows", tags=["Workflows"])


# =============================================================================
# Helper Functions
# =============================================================================


def _sets_only_run_identity(request: WorkflowUpdateRequest) -> bool:
    """True when the request changes nothing but the run identity.

    The access panel sends ``clear_roles: false`` with the identity; that leaves
    role assignments untouched, so it does not make the request a broader edit.
    """
    fields = request.model_fields_set
    return (
        "run_identity_id" in fields
        and fields - {"run_identity_id"} <= {"clear_roles"}
        and not request.clear_roles
    )


def _convert_workflow_orm_to_schema(
    workflow: WorkflowORM,
    default_permission_mode: WorkflowPermissionMode,
    used_by_count: int = 0,
    role_ids: list[UUID] | None = None,
    permission_request: SolutionWorkflowPermissionRequest | None = None,
) -> WorkflowMetadata:
    """Convert ORM model to Pydantic schema for API response.

    Thin alias over the shared service implementation so non-extracted
    endpoints (e.g. update) share the single conversion.
    """
    from shared.sdk_execution_reads import convert_workflow_orm_to_schema

    return convert_workflow_orm_to_schema(
        workflow, default_permission_mode, used_by_count=used_by_count, role_ids=role_ids,
        permission_request=permission_request,
    )


async def _get_workflow_or_404(db: DbSession, workflow_id: UUID) -> WorkflowORM:
    workflow = await db.get(WorkflowORM, workflow_id)
    if workflow is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow with ID '{workflow_id}' not found",
        )
    return workflow


async def _require_workflow_permission(
    db: DbSession, user, workflow: WorkflowORM, permission: str
) -> None:
    """Apply original-user reach and a named power at the workflow's row."""
    caller = await load_caller(db, user)
    if not user_reach(caller).covers(workflow.organization_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Workflow not found")
    require_permission(caller, permission, workflow.organization_id)


async def _require_workflow_target_permission(
    db: DbSession, user, organization_id: UUID | None, permission: str
) -> None:
    """Require a named workflow power at an intended write target."""
    caller = await load_caller(db, user)
    if not user_reach(caller).covers(organization_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Target is outside your organization reach")
    require_permission(caller, permission, organization_id)


def _extract_workflows_from_props(obj: Any, workflow_ids: set[str]) -> None:
    """Recursively extract workflowId and dataProviderId values from JSONB props.

    Modifies workflow_ids in place to collect all workflow references found in:
    - props.workflowId
    - props.onClick.workflowId
    - props.rowActions[].onClick.workflowId
    - props.headerActions[].onClick.workflowId
    - props.footerActions[].workflowId
    - Any nested structure containing workflowId or dataProviderId
    """
    if obj is None:
        return

    if isinstance(obj, dict):
        # Check for workflowId key
        if wf_id := obj.get("workflowId"):
            if isinstance(wf_id, str):
                workflow_ids.add(wf_id)

        # Check for dataProviderId key
        if dp_id := obj.get("dataProviderId"):
            if isinstance(dp_id, str):
                workflow_ids.add(dp_id)

        # Recursively process all values
        for value in obj.values():
            _extract_workflows_from_props(value, workflow_ids)

    elif isinstance(obj, list):
        for item in obj:
            _extract_workflows_from_props(item, workflow_ids)


async def _get_workflow_role_ids(db: DbSession, workflow_ids: list[UUID]) -> dict[UUID, list[UUID]]:
    """Return assigned role IDs keyed by workflow ID for a workflow batch."""
    from shared.sdk_execution_reads import get_workflow_role_ids

    return await get_workflow_role_ids(db, workflow_ids)


async def _get_form_workflow_ids(db: DbSession, form_id: UUID) -> set[UUID]:
    """
    Get all workflow IDs referenced by a form.

    Extracts from:
    - form.workflow_id (main execution workflow)
    - form.launch_workflow_id (startup/pre-execution workflow)
    - form_fields.data_provider_id (dynamic field data providers)
    """
    from shared.sdk_execution_reads import get_form_workflow_ids

    return await get_form_workflow_ids(db, form_id)


async def _get_app_workflow_ids(db: DbSession, app_id: UUID) -> set[UUID]:
    """
    Get all workflow IDs referenced by an app.

    Scans file_index for app source files and parses for workflow references.
    """
    from shared.sdk_execution_reads import get_app_workflow_ids

    return await get_app_workflow_ids(db, app_id)


async def _compute_used_by_counts(db: DbSession, workflow_ids: list[UUID]) -> dict[UUID, int]:
    """
    Batch-compute how many entities reference each workflow.

    Counts references from:
    - forms.workflow_id (main execution workflow)
    - forms.launch_workflow_id (pre-execution workflow)
    - form_fields.data_provider_id (dynamic data providers)
    - agent_tools.workflow_id (agent tool bindings)

    Returns a dict mapping workflow UUID -> count of referencing entities.
    """
    from shared.sdk_execution_reads import compute_used_by_counts

    return await compute_used_by_counts(db, workflow_ids)


# =============================================================================
# HTTP Endpoints
# =============================================================================


@router.get(
    "",
    response_model=list[WorkflowMetadata],
    summary="List all workflows",
    description="Returns metadata for all registered workflows in the system",
**operation_route("workflows.list"))
async def list_workflows(
    user: CurrentActiveUser,
    db: DbSession,
    type: str | None = None,
    is_tool: bool | None = None,  # Deprecated, use type="tool" instead
    scope: str | None = Query(
        None,
        description="Filter scope: omit for user's org + global, 'global' for global only, "
                    "'all' for all workflows (platform admins only), or org UUID for specific org."
    ),
    filter_by_form: UUID | None = Query(
        None,
        description="Filter to workflows used by a specific form"
    ),
    filter_by_app: UUID | None = Query(
        None,
        description="Filter to workflows used by a specific app"
    ),
    filter_by_agent: UUID | None = Query(
        None,
        description="Filter to workflows used by a specific agent"
    ),
) -> list[WorkflowMetadata]:
    """List all registered workflows from the database.

    Workflows are discovered by the Discovery container and synced to the
    database. This endpoint queries the database for fast lookups.

    Organization scoping (consistent with forms, agents):
    - scope omitted: All workflows (platform admins only)
    - scope='global': Only global workflows (organization_id IS NULL)
    - scope=<uuid>: Only that org's workflows (no global fallback)

    Entity filtering:
    - filter_by_form: Show only workflows used by the specified form
    - filter_by_app: Show only workflows used by the specified app
    - filter_by_agent: Show only workflows used by the specified agent

    Args:
        type: Filter by workflow type ('workflow', 'tool', 'data_provider').
        is_tool: [Deprecated] Use type="tool" instead. Filter by tool-enabled workflows.
        scope: Organization scope filter. Omit for all (platform admins only).
        filter_by_form: Form UUID to filter workflows by.
        filter_by_app: App UUID to filter workflows by.
        filter_by_agent: Agent UUID to filter workflows by.
    """
    from shared.sdk_execution_reads import SdkExecutionReadError, list_sdk_workflows

    try:
        return await list_sdk_workflows(
            db,
            user,
            type=type,
            is_tool=is_tool,
            scope=scope,
            filter_by_form=filter_by_form,
            filter_by_app=filter_by_app,
            filter_by_agent=filter_by_agent,
        )
    except SdkExecutionReadError as e:
        raise HTTPException(
            status_code=e.status_code,
            detail=e.detail,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error retrieving workflows: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve workflows",
        )


@router.get(
    "/usage-stats",
    response_model=WorkflowUsageStats,
    summary="Get workflow usage stats by entity",
    description="Returns counts of workflows used by each form, app, and agent",
)
async def get_workflow_usage_stats(
    user: CurrentActiveUser,
    db: DbSession,
    scope: str | None = Query(
        None,
        description="Filter scope: omit for all (superusers), 'global' for global only, "
                    "or org UUID for specific org only."
    ),
) -> WorkflowUsageStats:
    """Get workflow usage statistics grouped by entity type.

    Uses query-time aggregation for accurate counts (includes draft/unpublished).
    Returns counts of workflows used by each form, app, and agent.
    Useful for identifying which entities use workflows and filtering.

    Scope parameter (consistent with forms, agents):
    - Omitted: show all entities (superusers only)
    - "global": show only global entities (org_id IS NULL) - returns empty for usage stats
    - UUID string: show only that org's entities (no global fallback)
    """
    from shared.sdk_config import ScopeResolutionError, resolve_sdk_scope

    try:
        caller = await load_caller(db, user)
        try:
            org_filter = await resolve_sdk_scope(scope, caller=caller)
        except ScopeResolutionError as e:
            raise HTTPException(status_code=e.status_code, detail=e.detail) from None
        require_permission(caller, "workflows.read", org_filter)
        if scope == "global":
            # Global entities only - doesn't make sense for usage stats, return empty
            return WorkflowUsageStats(forms=[], apps=[], agents=[])

        # =========================================================================
        # Forms: workflow_id, launch_workflow_id, and fields.data_provider_id
        # =========================================================================
        # Count distinct workflows per form from all three sources
        forms_query = (
            select(Form.id, Form.name)
            .where(Form.is_active.is_(True))
            .order_by(Form.name)
        )
        if org_filter:
            forms_query = forms_query.where(Form.organization_id == org_filter)

        forms_result = await db.execute(forms_query)
        forms_list = forms_result.all()

        forms: list[EntityUsage] = []
        for form_row in forms_list:
            # Get workflow_id and launch_workflow_id from form
            form_wf_query = select(Form.workflow_id, Form.launch_workflow_id).where(
                Form.id == form_row.id
            )
            form_wf_result = await db.execute(form_wf_query)
            form_wf = form_wf_result.first()

            workflow_ids: set[str] = set()
            if form_wf:
                if form_wf.workflow_id:
                    workflow_ids.add(form_wf.workflow_id)
                if form_wf.launch_workflow_id:
                    workflow_ids.add(form_wf.launch_workflow_id)

            # Get data_provider_id from fields
            fields_query = select(FormField.data_provider_id).where(
                FormField.form_id == form_row.id,
                FormField.data_provider_id.isnot(None),
            )
            fields_result = await db.execute(fields_query)
            for field_row in fields_result.all():
                workflow_ids.add(str(field_row.data_provider_id))

            forms.append(
                EntityUsage(
                    id=str(form_row.id),
                    name=form_row.name,
                    workflow_count=len(workflow_ids),
                )
            )

        # =========================================================================
        # Agents: via agent_tools junction table
        # =========================================================================
        agents_query = (
            select(
                Agent.id,
                Agent.name,
                func.count(distinct(AgentTool.workflow_id)).label("workflow_count"),
            )
            .outerjoin(AgentTool, AgentTool.agent_id == Agent.id)
            .where(Agent.is_active.is_(True))
            .group_by(Agent.id, Agent.name)
            .order_by(Agent.name)
        )
        if org_filter:
            agents_query = agents_query.where(Agent.organization_id == org_filter)

        agents_result = await db.execute(agents_query)
        agents = [
            EntityUsage(
                id=str(row.id), name=row.name, workflow_count=row.workflow_count or 0
            )
            for row in agents_result.all()
        ]

        # =========================================================================
        # Apps: scan file_index for workflow references in source code
        # =========================================================================
        from src.models.orm.file_index import FileIndex
        from src.services.app_dependencies import parse_dependencies

        apps_base_query = (
            select(Application.id, Application.name, Application.slug, Application.repo_path)
            .order_by(Application.name)
        )
        if org_filter:
            apps_base_query = apps_base_query.where(Application.organization_id == org_filter)

        apps_base_result = await db.execute(apps_base_query)
        all_apps = apps_base_result.all()

        apps: list[EntityUsage] = []
        for app_row in all_apps:
            if app_row.repo_path is None:
                apps.append(
                    EntityUsage(
                        id=str(app_row.id),
                        name=app_row.name,
                        workflow_count=0,
                    )
                )
                continue
            prefix = app_row.repo_path.rstrip("/") + "/"
            fi_result = await db.execute(
                select(FileIndex.content).where(
                    FileIndex.path.startswith(prefix),
                )
            )
            all_refs: set[str] = set()
            for (content,) in fi_result.all():
                if content:
                    all_refs.update(parse_dependencies(content))

            apps.append(
                EntityUsage(
                    id=str(app_row.id),
                    name=app_row.name,
                    workflow_count=len(all_refs),  # Count of unique refs (approximate)
                )
            )

        return WorkflowUsageStats(forms=forms, apps=apps, agents=agents)

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error retrieving workflow usage stats: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to retrieve workflow usage stats",
        )


@router.post(
    "/execute",
    response_model=WorkflowExecutionResponse,
    summary="Execute a workflow, data provider, or script",
    description="Execute a workflow or data provider by ID. For data providers, returns options list in result field. Inline code requires the Platform-wide Execute Code permission.",
**operation_route("workflows.execute"))
async def execute_workflow(
    request: WorkflowExecutionRequest,
    ctx: Context,
    db: DbSession,
    user: CurrentActiveUser,
) -> WorkflowExecutionResponse:
    """Execute a workflow, data provider, or inline script.

    Authorization:
    - Inline code execution requires the Platform-wide Execute Code permission
    - Workflow/data provider execution requires one of:
      - Platform admin
      - User has access to a form using this workflow
      - User has access to an app using this workflow
      - Data provider is tied to an integration (any authenticated user)
    """
    from shared.sdk_workflow_execution import (
        SdkWorkflowExecutionError,
        execute_sdk_workflow,
    )

    # Embed sessions (app-embed tokens) need a jti to link the execution they
    # create back to their own session — required before dispatch, since the
    # link is what lets a later GET /api/executions/{id} succeed.
    if user.embed and not user.jti:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid embed session",
        )

    # Business orchestration lives in the shared service so the engine-local
    # dispatcher can call the same function. SdkWorkflowExecutionError carries
    # the historical status/detail; ValueError (malformed scope/UUID inputs)
    # propagates to the global 422 handler, as before extraction.
    try:
        response = await execute_sdk_workflow(
            db,
            user,
            request,
            caller_org_id=ctx.org_id,
            context_solution_id=ctx.solution_id,
            context_app_id=ctx.app_id,
            context_caller_solution_id=ctx.caller_solution_id,
            context_dev_solution_id=getattr(ctx, "dev_solution_id", None),
        )
    except SdkWorkflowExecutionError as e:
        raise HTTPException(
            status_code=e.status_code,
            detail=e.detail,
        )

    if user.embed and response.execution_id:
        from src.core.embed_middleware import register_embed_execution

        await register_embed_execution(user.jti, response.execution_id)

    return response


@router.post(
    "/executions/{execution_id}/cancel",
    summary="Cancel a scheduled execution",
    description=(
        "Cancel a SCHEDULED execution (row not yet promoted to the queue). "
        "Returns 409 if the row is in any other status (including already PENDING). "
        "Cancelling a RUNNING execution is a separate feature and is not handled here."
    ),
)
async def cancel_scheduled_execution(
    execution_id: UUID,
    ctx: Context,
    db: DbSession,
    user: CurrentActiveUser,
) -> dict:
    """Flip a SCHEDULED execution to CANCELLED via a status-guarded UPDATE.

    Authorization:
    - Row must be in the caller's org (unless platform admin).
    - Only a caller whose own execution it is (the acting user, or the
      initiator of a root run started with Run As) or a platform admin may
      cancel.

    Race handling: the UPDATE is guarded on ``status = SCHEDULED``. If another
    caller (promoter, concurrent cancel) has already moved the row, we refetch
    and return 409 with the current status.
    """
    from shared.sdk_workflow_execution import (
        SdkWorkflowExecutionError,
        cancel_scheduled_sdk_execution,
    )

    try:
        return await cancel_scheduled_sdk_execution(
            db,
            user,
            execution_id,
            caller_org_id=ctx.org_id,
        )
    except SdkWorkflowExecutionError as e:
        raise HTTPException(
            status_code=e.status_code,
            detail=e.detail,
        )


@router.post(
    "/validate",
    response_model=WorkflowValidationResponse,
    summary="Validate a workflow file",
    description="Validate a workflow file for syntax errors and decorator issues",
**operation_route("workflows.validate"))
async def validate_workflow(
    request: WorkflowValidationRequest,
    user: CurrentActiveUser,
    db: DbSession,
) -> WorkflowValidationResponse:
    """Validate a workflow file for errors."""
    from src.services.workflow_validation import validate_workflow_file

    caller = await load_caller(db, user)
    runtime = caller.principal.runtime_authority
    target_org_id = (
        runtime.organization_id
        if runtime is not None
        else (caller.ctx.home_organization_id if caller.ctx is not None else None)
    )
    require_permission(caller, "workflows.read", target_org_id)

    try:
        result = await validate_workflow_file(
            path=request.path,
            content=request.content,
        )

        logger.info(f"Validation result for {log_safe(request.path)}: valid={result.valid}, issues={len(result.issues)}")
        return result

    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid request: {str(e)}",
        )
    except Exception as e:
        logger.exception(f"Error validating workflow: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to validate workflow",
        )


@router.post(
    "/register",
    response_model=RegisterWorkflowResponse,
    status_code=201,
    summary="Register a workflow function",
    description="Register a decorated function from an existing .py file as a workflow.",
**operation_route("workflows.register"))
async def register_workflow(
    request: RegisterWorkflowRequest,
    db: DbSession,
    user: CurrentActiveUser,
) -> RegisterWorkflowResponse:
    """Register a workflow function from an existing Python file."""
    import ast
    from uuid import uuid4
    from src.services.file_storage import FileStorageService
    from src.services.file_storage.indexers.workflow import WorkflowIndexer

    # Include inactive rows so omission can preserve their stored scope.
    existing = await db.execute(
        select(WorkflowORM).where(
            WorkflowORM.path == request.path,
            WorkflowORM.function_name == request.function_name,
        )
    )
    existing_wf = existing.scalar_one_or_none()
    if existing_wf and not existing_wf.is_active:
        await _require_workflow_permission(db, user, existing_wf, "workflows.readwrite")

    # Resolve and authorize the final destination before revealing whether a source
    # file exists.  The actor only supplies attribution; Caller keeps original
    # user reach and current roles for this write decision.
    if "organization_id" in (request.model_fields_set or set()):
        try:
            org_uuid = UUID(request.organization_id) if request.organization_id else None
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="organization_id must be a UUID or null") from None
    elif existing_wf and not existing_wf.is_active:
        org_uuid = existing_wf.organization_id
    else:
        caller = await load_caller(db, user)
        runtime = caller.principal.runtime_authority
        org_uuid = (
            runtime.organization_id
            if runtime is not None
            else (caller.ctx.home_organization_id if caller.ctx is not None else None)
        )
    await _require_workflow_target_permission(db, user, org_uuid, "workflows.readwrite")

    service = FileStorageService(db)

    # 1. Verify file exists
    try:
        content_tuple = await service.read_file(request.path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"File not found: {request.path}")

    if not request.path.endswith(".py"):
        raise HTTPException(status_code=400, detail="Path must be a .py file")

    # read_file returns tuple[bytes, None]
    content = content_tuple[0]

    # 2. AST parse and find the function with a decorator
    content_str = content.decode("utf-8", errors="replace")
    try:
        tree = ast.parse(content_str, filename=request.path)
    except SyntaxError as e:
        raise HTTPException(status_code=400, detail=f"Syntax error: {e}")

    # Find the target function
    target_node = None
    target_decorator_type = None
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name != request.function_name:
            continue
        for dec in node.decorator_list:
            dec_name = None
            if isinstance(dec, ast.Name):
                dec_name = dec.id
            elif isinstance(dec, ast.Call) and isinstance(dec.func, ast.Name):
                dec_name = dec.func.id
            if dec_name in ("workflow", "tool", "data_provider", "service"):
                target_node = node
                target_decorator_type = dec_name
                break
        if target_node:
            break

    if not target_node:
        raise HTTPException(
            status_code=404,
            detail=f"No decorated function '{request.function_name}' found in {request.path}",
        )

    wf_type = "data_provider" if target_decorator_type == "data_provider" else (
        "tool" if target_decorator_type == "tool" else (
            "service" if target_decorator_type == "service" else "workflow"
        )
    )

    # Services hold a connection indefinitely on the event loop — a sync
    # function would block its worker forever. Reject at registration.
    if wf_type == "service" and not isinstance(target_node, ast.AsyncFunctionDef):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Service '{request.function_name}' must be declared with "
            "'async def'. Long-lived services run on the worker event loop.",
        )

    # Validate access_level early so we don't half-register on a typo
    if request.access_level is not None and request.access_level not in ("authenticated", "everyone", "role_based"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid access_level: '{request.access_level}'. Must be 'authenticated', 'everyone', or 'role_based'",
        )

    # Parse role_ids and verify they exist before any DB mutation
    role_uuids: list[UUID] = []
    if request.role_ids:
        for rid_str in request.role_ids:
            try:
                role_uuids.append(UUID(rid_str))
            except (ValueError, AttributeError):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid role ID: '{rid_str}' (expected a UUID)",
                )
        role_check = await db.execute(
            select(Role.id).where(Role.id.in_(role_uuids))
        )
        found_role_ids = set(role_check.scalars().all())
        missing_roles = [str(rid) for rid in role_uuids if rid not in found_role_ids]
        if missing_roles:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Role(s) not found: {', '.join(missing_roles)}",
            )

    if existing_wf and existing_wf.is_active:
        raise HTTPException(status_code=409, detail="Workflow already registered")
    elif existing_wf and not existing_wf.is_active:
        # Reactivate the existing inactive workflow, preserving its UUID
        workflow_id = existing_wf.id
        existing_wf.is_active = True
        existing_wf.is_orphaned = False
        existing_wf.type = wf_type
        existing_wf.organization_id = org_uuid
        if existing_wf.run_identity_id is not None:
            try:
                await validate_run_identity(
                    db, workflow_organization_id=org_uuid, identity_id=existing_wf.run_identity_id
                )
            except ValueError as e:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail={"run_identity_id": str(e)},
                ) from None
        if request.access_level is not None:
            existing_wf.access_level = request.access_level
        existing_wf.updated_at = datetime.now(timezone.utc)
        await db.flush()
    else:
        # 4. Create minimal DB record
        workflow_id = uuid4()
        new_wf = WorkflowORM(
            id=workflow_id,
            name=request.function_name,
            function_name=request.function_name,
            path=request.path,
            type=wf_type,
            is_active=True,
            organization_id=org_uuid,
            access_level=request.access_level if request.access_level is not None else "role_based",
        )
        db.add(new_wf)
        await db.flush()

    # Apply role assignments. Replaces any pre-existing rows when reactivating
    # an inactive workflow, so the caller's role list is authoritative.
    if request.role_ids is not None:
        await db.execute(
            delete(WorkflowRole).where(WorkflowRole.workflow_id == workflow_id)
        )
        now = datetime.now(timezone.utc)
        for role_uuid in role_uuids:
            db.add(
                WorkflowRole(
                    workflow_id=workflow_id,
                    role_id=role_uuid,
                    assigned_by=user.email,
                    assigned_at=now,
                )
            )
        await db.flush()

    # 5. Run indexer to enrich with content-derived fields
    indexer = WorkflowIndexer(db)
    await indexer.index_python_file(request.path, content)

    # 6. Re-fetch enriched record
    result = await db.execute(
        select(WorkflowORM).where(WorkflowORM.id == workflow_id)
    )
    workflow = result.scalar_one()

    # 6b. Reconcile the service definition with the registered row: service
    # rows get an ensured definition; rows converting away from service are
    # parked (disabled + stopped) so stale desire can never launch them.
    from src.services.service_lifecycle import ServiceConflictError, sync_definition_for_registration

    try:
        await sync_definition_for_registration(db, workflow, created_by=user.email)
    except ServiceConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    await emit_audit(
        db,
        "workflow.register",
        resource_type="workflow",
        resource_id=workflow.id,
        details={
            "name": workflow.name,
            "path": workflow.path,
            "function_name": workflow.function_name,
            "type": workflow.type,
            "organization_id": str(workflow.organization_id) if workflow.organization_id else None,
        },
    )

    # Commit before refreshing MCP tools. refresh_workflow_tools() opens its
    # own session via get_db_context(), and at READ COMMITTED it cannot see
    # this request's still-uncommitted INSERT — leaving the freshly-registered
    # workflow missing from FastMCP's in-memory registry until the next API
    # restart. update_workflow / delete_workflow already follow this pattern.
    await db.commit()

    try:
        from src.services.mcp_server.server import refresh_workflow_tools
        await refresh_workflow_tools()
    except Exception as e:
        logger.warning(f"Failed to refresh MCP workflow tools: {e}")

    return RegisterWorkflowResponse(
        id=str(workflow.id),
        name=workflow.name,
        function_name=workflow.function_name,
        path=workflow.path,
        type=workflow.type,
        description=workflow.description,
        organization_id=str(workflow.organization_id) if workflow.organization_id else None,
    )


@router.patch(
    "/{workflow_id}",
    response_model=WorkflowMetadata,
    summary="Update a workflow",
    description="Update editable workflow properties like organization scope (Platform admin only)",
**operation_route("workflows.update"))
async def update_workflow(
    workflow_id: UUID,
    request: WorkflowUpdateRequest,
    user: CurrentActiveUser,
    db: DbSession,
) -> WorkflowMetadata:
    """Update a workflow's editable properties.

    Supports updating:
    - organization_id: Set to null for global scope, or an org UUID for org-scoped
    - access_level: 'authenticated' or 'role_based'
    - clear_roles: If true, clear all role assignments
    - name: MCP tool name (defaults to the Python function name on registration)
    - display_name: User-facing display name (can be set to null to fall back to name)
    - timeout_seconds: Max execution time (0-86400 seconds, where 0 disables the timeout)
    - execution_mode: 'sync' or 'async'
    - time_saved: Minutes saved per execution (for ROI reporting)
    - value: Flexible value unit per execution
    - tool_description: Description for AI tool selection (can be set to null)
    - cache_ttl_seconds: Cache TTL for data providers (0-86400 seconds)
    - endpoint_enabled: Whether workflow is exposed as HTTP endpoint
    - allowed_methods: Allowed HTTP methods when endpoint is enabled

    Requires platform admin access.
    """
    try:
        workflow_query = select(WorkflowORM).where(WorkflowORM.id == workflow_id)
        if {"run_identity_id", "organization_id"} & request.model_fields_set:
            # Serialize scope and identity changes, including moves of a Solution.
            workflow_query = workflow_query.with_for_update(key_share=True)
        workflow = (await db.execute(workflow_query)).scalar_one_or_none()

        if not workflow:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Workflow with ID '{workflow_id}' not found",
            )
        await _require_workflow_permission(db, user, workflow, "workflows.readwrite")

        # Solution-managed workflows are read-only here; deploy is the writer.
        # Who a workflow runs as is install-local, like its endpoint keys, so a
        # request that sets only that may change a managed workflow.
        if not _sets_only_run_identity(request):
            assert_not_solution_managed(workflow)

        # Update organization_id - use model_fields_set to distinguish "not provided" from "explicitly null"
        if "organization_id" in request.model_fields_set:
            if request.organization_id is not None:
                # Validate organization exists if not setting to global
                from src.models.orm.organizations import Organization
                org_result = await db.execute(
                    select(Organization).where(Organization.id == UUID(request.organization_id))
                )
                if not org_result.scalar_one_or_none():
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Organization with ID '{request.organization_id}' not found",
                    )
                target_organization_id = UUID(request.organization_id)
                await _require_workflow_target_permission(
                    db, user, target_organization_id, "workflows.readwrite"
                )
                workflow.organization_id = target_organization_id
            else:
                # Explicitly set to global scope
                await _require_workflow_target_permission(db, user, None, "workflows.readwrite")
                workflow.organization_id = None

        # The identity must suit the workflow's organization, whichever of
        # the two changed.
        previous_identity_id = workflow.run_identity_id
        if "run_identity_id" in request.model_fields_set:
            workflow.run_identity_id = request.run_identity_id
        if workflow.run_identity_id is not None and (
            {"run_identity_id", "organization_id"} & request.model_fields_set
        ):
            try:
                await validate_run_identity(
                    db,
                    workflow_organization_id=workflow.organization_id,
                    identity_id=workflow.run_identity_id,
                )
            except ValueError as e:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail={"run_identity_id": str(e)},
                ) from None
        # Running as the organization's default identity is what naming none
        # already does, so only another identity's powers need handing out.
        if workflow.run_identity_id is not None and workflow.run_identity_id != (
            await identity_lineage(db, workflow.organization_id)
        ).run_user_id and (
            workflow.run_identity_id != previous_identity_id
            or "organization_id" in request.model_fields_set
        ):
            await require_delegation(db, await load_caller(db, user), workflow.run_identity_id)

        # Update access_level if provided
        if request.access_level is not None:
            if request.access_level not in ("authenticated", "everyone", "role_based"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid access_level: '{request.access_level}'. Must be 'authenticated', 'everyone', or 'role_based'",
                )
            workflow.access_level = request.access_level

        # Role assignment edits. ``role_ids`` (when explicitly provided) bulk-replaces
        # the assignment set; ``clear_roles`` is the legacy single-purpose flag and
        # wipes assignments when ``role_ids`` was not supplied. If both are provided,
        # ``role_ids`` wins because it carries the more specific intent.
        if request.role_ids is not None:
            target_role_uuids: list[UUID] = []
            for rid_str in request.role_ids:
                try:
                    target_role_uuids.append(UUID(rid_str))
                except (ValueError, AttributeError):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Invalid role ID: '{rid_str}' (expected a UUID)",
                    )

            if target_role_uuids:
                role_check = await db.execute(
                    select(Role.id).where(Role.id.in_(target_role_uuids))
                )
                found_role_ids = set(role_check.scalars().all())
                missing_roles = [str(rid) for rid in target_role_uuids if rid not in found_role_ids]
                if missing_roles:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Role(s) not found: {', '.join(missing_roles)}",
                    )

            await db.execute(
                delete(WorkflowRole).where(WorkflowRole.workflow_id == workflow_id)
            )
            now = datetime.now(timezone.utc)
            for role_uuid in target_role_uuids:
                db.add(
                    WorkflowRole(
                        workflow_id=workflow_id,
                        role_id=role_uuid,
                        assigned_by=user.email,
                        assigned_at=now,
                    )
                )
            logger.info(
                f"Replaced role assignments for workflow '{log_safe(workflow.name)}' "
                f"({len(target_role_uuids)} role(s))"
            )
        elif request.clear_roles:
            await db.execute(
                delete(WorkflowRole).where(WorkflowRole.workflow_id == workflow_id)
            )
            # Also set to role_based access level (effectively no access)
            workflow.access_level = "role_based"
            logger.info(f"Cleared all role assignments for workflow '{log_safe(workflow.name)}'")

        # Update MCP tool name if provided. ``function_name`` remains the
        # source-code identity used for path::function references.
        if "name" in request.model_fields_set:
            if request.name is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="name cannot be null",
                )
            new_name = request.name.strip()
            if not new_name:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="name cannot be empty",
                )
            workflow.name = new_name

        # Update display_name if provided
        if "display_name" in request.model_fields_set:
            workflow.display_name = request.display_name

        # Update description if provided
        if "description" in request.model_fields_set:
            workflow.description = request.description

        # Update category if provided (category is non-nullable, fallback to "General")
        if "category" in request.model_fields_set:
            workflow.category = request.category or "General"

        # Update timeout_seconds if provided
        if request.timeout_seconds is not None:
            if request.timeout_seconds < 0 or request.timeout_seconds > 86400:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="timeout_seconds must be between 0 and 86400",
                )
            workflow.timeout_seconds = request.timeout_seconds

        # Declared memory request; an explicit null returns to the learned value.
        if "memory_request_mib" in request.model_fields_set:
            workflow.memory_request_mib = request.memory_request_mib

        # Update execution_mode if provided
        if request.execution_mode is not None:
            if request.execution_mode not in ("sync", "async"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="execution_mode must be 'sync' or 'async'",
                )
            workflow.execution_mode = request.execution_mode

        if "execution_lane" in request.model_fields_set:
            workflow.execution_lane = request.execution_lane or "auto"

        # Update time_saved if provided
        if request.time_saved is not None:
            if request.time_saved < 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="time_saved must be non-negative",
                )
            workflow.time_saved = request.time_saved

        # Update value if provided
        if request.value is not None:
            if request.value < 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="value must be non-negative",
                )
            workflow.value = request.value

        # Update tool_description if provided
        if "tool_description" in request.model_fields_set:
            workflow.tool_description = request.tool_description

        # Update cache_ttl_seconds if provided
        if request.cache_ttl_seconds is not None:
            if request.cache_ttl_seconds < 0 or request.cache_ttl_seconds > 86400:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="cache_ttl_seconds must be between 0 and 86400",
                )
            workflow.cache_ttl_seconds = request.cache_ttl_seconds

        # Update endpoint_enabled if provided
        if request.endpoint_enabled is not None:
            workflow.endpoint_enabled = request.endpoint_enabled

        # Update allowed_methods if provided
        if request.allowed_methods is not None:
            valid_methods = {"GET", "POST", "PUT", "PATCH", "DELETE"}
            for method in request.allowed_methods:
                if method.upper() not in valid_methods:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Invalid HTTP method: {method}. Must be one of: {', '.join(valid_methods)}",
                    )
            workflow.allowed_methods = [m.upper() for m in request.allowed_methods]

        # Update public_endpoint if provided
        if request.public_endpoint is not None:
            workflow.public_endpoint = request.public_endpoint

        # Update disable_global_key if provided
        if request.disable_global_key is not None:
            workflow.disable_global_key = request.disable_global_key

        # Update tags if provided
        if request.tags is not None:
            workflow.tags = request.tags

        if workflow.type == "service" and "organization_id" in request.model_fields_set:
            from src.services.service_lifecycle import ServiceConflictError, sync_service_organization

            try:
                await sync_service_organization(db, workflow)
            except ServiceConflictError as exc:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

        await db.flush()
        await emit_audit(
            db,
            "workflow.update",
            resource_type="workflow",
            resource_id=workflow.id,
            details={
                "name": workflow.name,
                "organization_id": str(workflow.organization_id) if workflow.organization_id else None,
                "access_level": workflow.access_level,
                "run_identity_id": str(workflow.run_identity_id) if workflow.run_identity_id else None,
            },
        )
        await db.commit()
        await db.refresh(workflow)

        # Invalidate Redis caches so changes take effect immediately
        try:
            from src.core.redis_client import get_redis_client
            redis_client = get_redis_client()
            await redis_client.invalidate_endpoint_workflow_cache(str(workflow.id))
            await redis_client.invalidate_workflow_metadata_cache(str(workflow.id))
        except Exception as e:
            logger.warning(f"Failed to invalidate caches for workflow {log_safe(workflow.name)}: {e}")

        # Refresh MCP tool registry so updated signatures appear immediately
        try:
            from src.services.mcp_server.server import refresh_workflow_tools
            await refresh_workflow_tools()
        except Exception as e:
            logger.warning(f"Failed to refresh MCP workflow tools: {e}")

        logger.info(f"Updated workflow '{log_safe(workflow.name)}' organization_id={log_safe(workflow.organization_id)}, access_level={log_safe(workflow.access_level)}")
        role_ids = (await _get_workflow_role_ids(db, [workflow.id])).get(workflow.id, [])
        return _convert_workflow_orm_to_schema(
            workflow, await get_default_workflow_permission_mode(db), role_ids=role_ids,
            permission_request=(await workflow_permission_requests(db, [workflow])).get(workflow.id),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error updating workflow: {str(e)}", exc_info=True)
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to update workflow",
        )


# =============================================================================
# Orphan Management Endpoints
# =============================================================================


@router.get(
    "/orphaned",
    response_model=OrphanedWorkflowsResponse,
    summary="List orphaned workflows",
    description="Get all orphaned workflows with their references",
)
async def list_orphaned_workflows(
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> OrphanedWorkflowsResponse:
    """
    List all orphaned workflows.

    Orphaned workflows are workflows whose backing file has been deleted or
    modified to no longer contain the workflow function.

    Returns:
        OrphanedWorkflowsResponse with list of orphaned workflows
    """
    from src.services.workflow_orphan import WorkflowOrphanService

    try:
        orphan_service = WorkflowOrphanService(db)
        orphans = await orphan_service.get_orphaned_workflows()
        caller = await load_caller(db, user)
        visible_orphans = []
        for orphan in orphans:
            workflow = await _get_workflow_or_404(db, UUID(orphan.id))
            if user_reach(caller).covers(workflow.organization_id):
                try:
                    require_permission(caller, "workflows.read", workflow.organization_id)
                except HTTPException:
                    continue
                visible_orphans.append(orphan)

        return OrphanedWorkflowsResponse(
            workflows=[
                OrphanedWorkflowInfo(
                    id=o.id,
                    name=o.name,
                    function_name=o.function_name,
                    last_path=o.last_path,
                    code=o.code,
                    used_by=[
                        WorkflowReference(
                            type=r.type,
                            id=r.id,
                            name=r.name,
                        )
                        for r in o.used_by
                    ],
                    orphaned_at=o.orphaned_at,
                )
                for o in visible_orphans
            ]
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(f"Error listing orphaned workflows: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to list orphaned workflows",
        )


@router.get(
    "/{workflow_id}/compatible-replacements",
    response_model=CompatibleReplacementsResponse,
    summary="Get compatible replacements",
    description="Get list of files/functions that could replace an orphaned workflow",
)
async def get_compatible_replacements(
    workflow_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> CompatibleReplacementsResponse:
    """
    Get compatible replacements for an orphaned workflow.

    Finds functions with compatible signatures that could replace
    the orphaned workflow.

    Args:
        workflow_id: UUID of the orphaned workflow

    Returns:
        CompatibleReplacementsResponse with list of replacements
    """
    from src.services.workflow_orphan import WorkflowOrphanService

    try:
        workflow = await _get_workflow_or_404(db, workflow_id)
        await _require_workflow_permission(db, user, workflow, "workflows.read")
        orphan_service = WorkflowOrphanService(db)
        replacements = await orphan_service.get_compatible_replacements(workflow_id)

        return CompatibleReplacementsResponse(
            replacements=[
                CompatibleReplacement(
                    path=r.path,
                    function_name=r.function_name,
                    signature=r.signature,
                    compatibility=r.compatibility,
                )
                for r in replacements
                if r.compatibility != "incompatible"
            ]
        )

    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.exception(f"Error getting compatible replacements: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to get compatible replacements",
        )


@router.post(
    "/{workflow_id}/replace",
    response_model=ReplaceWorkflowResponse,
    summary="Replace orphaned workflow",
    description="Replace an orphaned workflow with content from an existing file",
)
async def replace_workflow(
    workflow_id: UUID,
    request: ReplaceWorkflowRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> ReplaceWorkflowResponse:
    """
    Replace an orphaned workflow with content from an existing file.

    Links the orphaned workflow to an existing function in another file,
    updating its path, code, and clearing the orphaned flag.

    Args:
        workflow_id: UUID of the orphaned workflow
        request: Source file and function details

    Returns:
        ReplaceWorkflowResponse with result
    """
    from src.services.workflow_orphan import WorkflowOrphanService

    existing_workflow = await _get_workflow_or_404(db, workflow_id)
    await _require_workflow_permission(db, user, existing_workflow, "workflows.readwrite")
    await assert_entity_id_not_solution_managed(db, WorkflowORM, workflow_id)
    try:
        orphan_service = WorkflowOrphanService(db)
        workflow = await orphan_service.replace_workflow(
            workflow_id=workflow_id,
            source_path=request.source_path,
            function_name=request.function_name,
            allow_type_change=request.allow_type_change,
        )

        logger.info(
            f"Replaced orphaned workflow {log_safe(workflow_id)} with "
            f"{log_safe(request.source_path)}::{log_safe(request.function_name)}"
        )

        return ReplaceWorkflowResponse(
            success=True,
            workflow_id=str(workflow.id),
            new_path=workflow.path,
        )

    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.exception(f"Error replacing workflow: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to replace workflow",
        )


@router.post(
    "/{workflow_id}/remap",
    response_model=RemapWorkflowResponse,
    summary="Remap workflow references",
    description="Move references from one workflow ID to another active workflow ID",
)
async def remap_workflow_references(
    workflow_id: UUID,
    request: RemapWorkflowRequest,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> RemapWorkflowResponse:
    """Move references from ``workflow_id`` to ``target_workflow_id``."""
    from src.services.workflow_orphan import WorkflowOrphanService

    try:
        target_workflow_id = UUID(request.target_workflow_id)
        source_workflow = await _get_workflow_or_404(db, workflow_id)
        target_workflow = await _get_workflow_or_404(db, target_workflow_id)
        await _require_workflow_permission(db, user, source_workflow, "workflows.readwrite")
        await _require_workflow_permission(db, user, target_workflow, "workflows.readwrite")
        orphan_service = WorkflowOrphanService(db)
        result = await orphan_service.remap_workflow_references(
            source_workflow_id=workflow_id,
            target_workflow_id=target_workflow_id,
        )

        return RemapWorkflowResponse(
            success=True,
            source_workflow_id=result.source_workflow_id,
            target_workflow_id=result.target_workflow_id,
            updated=result.updated,
        )

    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.exception(f"Error remapping workflow references: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to remap workflow references",
        )


@router.post(
    "/{workflow_id}/recreate",
    response_model=RecreateFileResponse,
    summary="Recreate file from orphaned workflow",
    description="Recreate the file from the orphaned workflow's stored code",
)
async def recreate_workflow_file(
    workflow_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> RecreateFileResponse:
    """
    Recreate the file from orphaned workflow's stored code.

    Writes the workflow's code snapshot back to the filesystem at its
    last known path, then clears the orphaned flag.

    Args:
        workflow_id: UUID of the orphaned workflow

    Returns:
        RecreateFileResponse with result
    """
    from src.services.workflow_orphan import WorkflowOrphanService
    from src.services.file_storage import FileStorageService

    existing_workflow = await _get_workflow_or_404(db, workflow_id)
    await _require_workflow_permission(db, user, existing_workflow, "workflows.readwrite")
    await assert_entity_id_not_solution_managed(db, WorkflowORM, workflow_id)
    try:
        orphan_service = WorkflowOrphanService(db)

        prepared = await orphan_service.recreate_file(workflow_id)
        workflow = prepared.workflow
        file_storage = FileStorageService(db)
        written = await file_storage.write_file(
            path=workflow.path,
            content=prepared.content,
            updated_by=user.email,
        )
        if written.pending_deactivations:
            raise HTTPException(status_code=409, detail="Workflow recreation requires deactivation confirmation")
        await db.commit()

        logger.info(f"Recreated file for workflow {log_safe(workflow_id)} at {log_safe(workflow.path)}")

        return RecreateFileResponse(
            success=True,
            workflow_id=str(workflow.id),
            path=workflow.path,
        )

    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.exception(f"Error recreating workflow file: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to recreate workflow file",
        )


@router.post(
    "/{workflow_id}/deactivate",
    response_model=DeactivateWorkflowResponse,
    summary="Deactivate orphaned workflow",
    description="Deactivate an orphaned workflow",
)
async def deactivate_workflow(
    workflow_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> DeactivateWorkflowResponse:
    """
    Deactivate an orphaned workflow.

    Marks the workflow as inactive. Forms and apps using it will need
    to be updated to use a different workflow.

    Args:
        workflow_id: UUID of the workflow

    Returns:
        DeactivateWorkflowResponse with result
    """
    from src.services.workflow_orphan import WorkflowOrphanService

    existing_workflow = await _get_workflow_or_404(db, workflow_id)
    await _require_workflow_permission(db, user, existing_workflow, "workflows.readwrite")
    await assert_entity_id_not_solution_managed(db, WorkflowORM, workflow_id)
    try:
        orphan_service = WorkflowOrphanService(db)
        workflow, ref_count = await orphan_service.deactivate_workflow(workflow_id)

        warning = None
        if ref_count > 0:
            warning = f"{ref_count} {'form/app still references' if ref_count == 1 else 'forms/apps still reference'} this workflow"

        logger.info(f"Deactivated workflow {log_safe(workflow_id)} (refs: {log_safe(ref_count)})")

        return DeactivateWorkflowResponse(
            success=True,
            workflow_id=str(workflow.id),
            warning=warning,
        )

    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.exception(f"Error deactivating workflow: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to deactivate workflow",
        )


# =============================================================================
# Workflow Role Endpoints
# =============================================================================


@router.get(
    "/{workflow_id}/roles",
    response_model=WorkflowRolesResponse,
    summary="Get workflow roles",
    description="Get all roles assigned to a workflow (Platform admin only)",
)
async def get_workflow_roles(
    workflow_id: UUID,
    user: CurrentActiveUser,
    db: DbSession,
) -> WorkflowRolesResponse:
    """Get all roles assigned to a workflow.

    Args:
        workflow_id: UUID of the workflow

    Returns:
        WorkflowRolesResponse with list of role IDs
    """
    # Verify workflow exists
    workflow = await _get_workflow_or_404(db, workflow_id)
    await _require_workflow_permission(db, user, workflow, "workflows.read")

    # Get role IDs assigned to this workflow
    result = await db.execute(
        select(WorkflowRole.role_id).where(WorkflowRole.workflow_id == workflow_id)
    )
    role_ids = [str(rid) for rid in result.scalars().all()]

    return WorkflowRolesResponse(role_ids=role_ids)


@router.post(
    "/{workflow_id}/roles",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Assign roles to workflow",
    description="Assign roles to a workflow (batch operation, Platform admin only)",
**operation_route("workflows.roles.grant"))
async def assign_roles_to_workflow(
    workflow_id: UUID,
    request: AssignRolesToWorkflowRequest,
    user: CurrentActiveUser,
    db: DbSession,
) -> None:
    """Assign roles to a workflow.

    This is a batch operation that adds the specified roles to the workflow.
    Roles that are already assigned will be skipped.

    Args:
        workflow_id: UUID of the workflow
        request: Request containing list of role IDs to assign
    """
    # Verify workflow exists
    workflow = await _get_workflow_or_404(db, workflow_id)
    await _require_workflow_permission(db, user, workflow, "workflows.readwrite")
    # Roles are solution-owned and portable — locked for managed workflows.
    # The before_flush backstop can't see this (we add WorkflowRole rows, never
    # dirtying the Workflow itself), so the explicit guard is load-bearing here.
    await assert_entity_id_not_solution_managed(db, WorkflowORM, workflow_id)

    now = datetime.now(timezone.utc)

    for role_id_str in request.role_ids:
        role_uuid = UUID(role_id_str)

        # Verify role exists
        role_result = await db.execute(
            select(Role.id).where(Role.id == role_uuid)
        )
        if not role_result.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Role with ID '{role_id_str}' not found",
            )

        # Check if already assigned
        existing = await db.execute(
            select(WorkflowRole).where(
                WorkflowRole.workflow_id == workflow_id,
                WorkflowRole.role_id == role_uuid,
            )
        )
        if existing.scalar_one_or_none():
            continue

        # Create new assignment
        workflow_role = WorkflowRole(
            workflow_id=workflow_id,
            role_id=role_uuid,
            assigned_by=user.email,
            assigned_at=now,
        )
        db.add(workflow_role)

    await db.flush()
    await emit_audit(
        db,
        "workflow.roles.grant",
        resource_type="workflow",
        resource_id=workflow_id,
        details={"role_ids": request.role_ids},
    )
    logger.info(f"Assigned roles to workflow {log_safe(workflow_id)}")


@router.delete(
    "/{workflow_id}/roles/{role_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove role from workflow",
    description="Remove a role from a workflow (Platform admin only)",
**operation_route("workflows.roles.revoke"))
async def remove_role_from_workflow(
    workflow_id: UUID,
    role_id: UUID,
    user: CurrentActiveUser,
    db: DbSession,
) -> None:
    """Remove a role from a workflow.

    Args:
        workflow_id: UUID of the workflow
        role_id: UUID of the role to remove
    """
    # Locked for managed workflows. This is a Core delete() that bypasses the
    # ORM unit-of-work, so the before_flush backstop never sees it — the guard
    # is the only protection here.
    workflow = await _get_workflow_or_404(db, workflow_id)
    await _require_workflow_permission(db, user, workflow, "workflows.readwrite")
    await assert_entity_id_not_solution_managed(db, WorkflowORM, workflow_id)
    result = await db.execute(
        delete(WorkflowRole).where(
            WorkflowRole.workflow_id == workflow_id,
            WorkflowRole.role_id == role_id,
        )
    )

    if result.rowcount == 0:  # type: ignore[union-attr]
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workflow-role assignment not found",
        )

    await emit_audit(
        db,
        "workflow.roles.revoke",
        resource_type="workflow",
        resource_id=workflow_id,
        details={"role_id": str(role_id)},
    )
    logger.info(f"Removed role {log_safe(role_id)} from workflow {log_safe(workflow_id)}")


@router.get(
    "/{workflow_id}/parameters",
    response_model=list[WorkflowParameter],
    summary="Get launchable Workflow parameters",
    description=(
        "Returns current input parameters for a Workflow the caller may execute. "
        "Uses the same sharing, organization reach, and Solution scope checks as execution."
    ),
**operation_route("workflows.parameters"))
async def get_workflow_parameters(
    workflow_id: UUID,
    ctx: Context,
    user: CurrentActiveUser,
    db: DbSession,
) -> list[WorkflowParameter]:
    """Return signature metadata without granting broader Workflow read access."""
    from shared.sdk_workflow_execution import (
        SdkWorkflowExecutionError,
        resolve_sdk_workflow_for_execution,
    )

    try:
        resolved = await resolve_sdk_workflow_for_execution(
            db,
            user,
            WorkflowExecutionRequest(workflow_id=str(workflow_id)),
            context_solution_id=ctx.solution_id,
            context_app_id=ctx.app_id,
            context_caller_solution_id=ctx.caller_solution_id,
            context_dev_solution_id=getattr(ctx, "dev_solution_id", None),
        )
    except SdkWorkflowExecutionError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)

    assert resolved.workflow is not None
    return [
        WorkflowParameter(**parameter)
        for parameter in resolved.workflow.parameters_schema or []
        if isinstance(parameter, dict)
    ]


@router.get(
    "/{workflow_id}",
    response_model=WorkflowMetadata,
    summary="Get a workflow by ID",
    description="Get one workflow's metadata by ID, from any organization (Platform admin only)",
**operation_route("workflows.get"))
async def get_workflow(
    workflow_id: UUID,
    user: CurrentActiveUser,
    db: DbSession,
) -> WorkflowMetadata:
    """Get a single workflow by ID, regardless of organization.

    Same gate as list (platform admin only): admins can read any org's
    workflow by id. There is no name-cascade lookup here — id lookups are
    exact. Registered after the static single-segment GET routes (``/orphaned``,
    ``/usage-stats``) so ``/{workflow_id}`` doesn't shadow them.
    """
    result = await db.execute(
        select(WorkflowORM).where(WorkflowORM.id == workflow_id)
    )
    workflow = result.scalar_one_or_none()
    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow with ID '{workflow_id}' not found",
        )
    await _require_workflow_permission(db, user, workflow, "workflows.read")

    used_by_counts = await _compute_used_by_counts(db, [workflow.id])
    role_ids = (await _get_workflow_role_ids(db, [workflow.id])).get(workflow.id, [])
    return _convert_workflow_orm_to_schema(
        workflow,
        await get_default_workflow_permission_mode(db),
        used_by_count=used_by_counts.get(workflow.id, 0),
        role_ids=role_ids,
        permission_request=(await workflow_permission_requests(db, [workflow])).get(workflow.id),
    )


@router.get(
    "/{workflow_id}/run-identities",
    response_model=list[IdentityPublic],
    summary="List the identities a workflow may run as",
    description=(
        "The identities this workflow may run as when no person starts it: its organization's identities "
        "(a global or provider-organization workflow: the global and provider-organization ones), including "
        "the default (Platform admin only)"
    ),
)
async def list_workflow_run_identities(
    workflow_id: UUID,
    user: CurrentActiveUser,
    db: DbSession,
) -> list[IdentityPublic]:
    workflow = await _get_workflow_or_404(db, workflow_id)
    await _require_workflow_permission(db, user, workflow, "workflows.read")
    return await list_run_identities(db, workflow.organization_id)


@router.get(
    "/{workflow_id}/recommended-access",
    response_model=RecommendedAccess,
    summary="Recommended Access for a workflow's identity",
    description=(
        "What the identity the workflow runs as would also need, based on the access checks its runs recorded "
        "in the audit log's hot window: reach into other organizations, roles its policies look for, and the "
        "workflow's own roles. Computed for identity_id, else the identity it runs as now. Empty until runs are "
        "observed (Platform admin only)"
    ),
)
async def get_workflow_recommended_access(
    workflow_id: UUID,
    user: CurrentActiveUser,
    db: DbSession,
    identity_id: UUID | None = Query(None, description="Compute for this identity instead of the current one"),
) -> RecommendedAccess:
    workflow = await _get_workflow_or_404(db, workflow_id)
    await _require_workflow_permission(db, user, workflow, "workflows.read")
    if identity_id is None:
        identity_id = workflow.run_identity_id or (await identity_lineage(db, workflow.organization_id)).run_user_id
    else:
        try:
            await validate_run_identity(db, workflow_organization_id=workflow.organization_id, identity_id=identity_id)
        except ValueError as e:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={"identity_id": str(e)},
            ) from None
    return await recommended_access(db, workflow, identity_id)


@router.delete(
    "/{workflow_id}",
    summary="Delete a workflow",
    description="Delete a workflow by removing its function from the source file. "
                "Returns 409 with deactivation details if the workflow has history or dependencies.",
    responses={
        200: {"description": "Workflow deleted successfully"},
        404: {"description": "Workflow not found"},
        409: {"description": "Workflow has dependencies or history, confirmation required"},
    },
    response_model=None,
**operation_route("workflows.delete"))
async def delete_workflow(
    workflow_id: UUID,
    user: CurrentActiveUser,
    db: DbSession,
    request: DeleteWorkflowRequest | None = None,
) -> dict[str, str] | JSONResponse:
    """Delete a workflow by removing its function from the workspace source file.

    Two-phase flow (same pattern as the code editor's deactivation protection):
    1. First call (no flags): checks for dependencies/history and returns 409
       with PendingDeactivation details if any are found.
    2. Second call (with force_deactivation=True or replacements): performs the
       actual deletion — either deleting the file (single-function) or removing
       the function block (multi-function file).
    """
    from fastapi.responses import JSONResponse
    from src.services.file_storage.deactivation import DeactivationProtectionService
    from src.services.file_storage.code_surgery import remove_function_from_source

    if request is None:
        request = DeleteWorkflowRequest()

    # 1. Find the workflow
    result = await db.execute(
        select(WorkflowORM).where(WorkflowORM.id == workflow_id)
    )
    workflow = result.scalar_one_or_none()

    if not workflow:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow with ID '{workflow_id}' not found",
        )
    await _require_workflow_permission(db, user, workflow, "workflows.readwrite")

    # Solution-managed workflows are read-only here; deploy is the writer.
    assert_not_solution_managed(workflow)

    if not workflow.path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Workflow has no source file path — cannot delete",
        )

    # 2. Run deactivation check (unless force or replacements provided)
    if not request.force_deactivation and not request.replacements:
        deactivation_svc = DeactivationProtectionService(db)

        # We're removing this one function, so the "new" function names are
        # all existing functions at this path minus the target
        from src.models import Workflow as WfORM
        path_wf_result = await db.execute(
            select(WfORM).where(
                WfORM.path == workflow.path,
                WfORM.is_active == True,  # noqa: E712
            )
        )
        path_workflows = list(path_wf_result.scalars().all())
        remaining_names = {
            wf.function_name for wf in path_workflows
            if wf.id != workflow_id
        }

        # Build decorator info for remaining functions (for replacement suggestions)
        new_decorator_info: dict[str, tuple[str, str]] = {}
        for wf in path_workflows:
            if wf.id != workflow_id:
                new_decorator_info[wf.function_name] = (
                    wf.type or "workflow",
                    wf.name,
                )

        pending, replacements_available = await deactivation_svc.detect_pending_deactivations(
            path=workflow.path,
            new_function_names=remaining_names,
            new_decorator_info=new_decorator_info,
        )

        # Only return 409 when there are actual entity references (affected_entities).
        # Execution history alone is not a conflict — it's linked by workflow_name
        # and doesn't break when the record is deactivated.
        conflicted = [pd for pd in pending if pd.affected_entities]
        if conflicted:
            from src.models.contracts.editor import (
                PendingDeactivation,
                AvailableReplacement,
                AffectedEntity,
            )

            conflict_response = {
                "reason": "workflows_would_deactivate",
                "message": f"Workflow '{workflow.name}' has dependencies that need resolution.",
                "pending_deactivations": [
                    PendingDeactivation(
                        id=pd.id,
                        name=pd.name,
                        function_name=pd.function_name,
                        path=pd.path,
                        description=pd.description,
                        decorator_type=pd.decorator_type,
                        has_executions=pd.has_executions,
                        last_execution_at=pd.last_execution_at,
                        endpoint_enabled=pd.endpoint_enabled,
                        affected_entities=[
                            AffectedEntity(**e) for e in pd.affected_entities
                        ],
                    ).model_dump()
                    for pd in conflicted
                ],
                "available_replacements": [
                    AvailableReplacement(
                        function_name=r.function_name,
                        name=r.name,
                        decorator_type=r.decorator_type,
                        similarity_score=r.similarity_score,
                    ).model_dump()
                    for r in replacements_available
                ],
            }
            return JSONResponse(status_code=409, content=conflict_response)

    # 3. Apply replacements if provided
    if request.replacements:
        deactivation_svc = DeactivationProtectionService(db)
        await deactivation_svc.apply_workflow_replacements(request.replacements)

    # 4. Perform the actual file surgery
    from src.services.file_storage import FileStorageService

    file_svc = FileStorageService(db)

    # Read the current file content from storage (the authoritative version)
    try:
        content_bytes, _ = await file_svc.read_file(workflow.path)
        source_content = content_bytes.decode("utf-8", errors="replace")
    except FileNotFoundError:
        # File already gone — just deactivate the workflow record
        workflow.is_active = False
        await emit_audit(
            db,
            "workflow.delete",
            resource_type="workflow",
            resource_id=workflow.id,
            details={"name": workflow.name, "path": workflow.path},
        )
        await db.commit()
        return {"status": "deleted", "detail": "Source file not found, workflow deactivated"}

    # Determine: single-function file or multi-function file
    new_source = remove_function_from_source(source_content, workflow.function_name)

    if new_source is None:
        # Only function in file — delete the entire file
        await file_svc.delete_file(workflow.path)
        logger.info(f"Deleted file {workflow.path} (contained only workflow '{workflow.name}')")
    else:
        # Multi-function file — write back without the removed function
        await file_svc.write_file(
            path=workflow.path,
            content=new_source.encode("utf-8"),
            force_deactivation=True,
        )
        logger.info(f"Removed function '{workflow.function_name}' from {workflow.path}")

    await emit_audit(
        db,
        "workflow.delete",
        resource_type="workflow",
        resource_id=workflow.id,
        details={"name": workflow.name, "path": workflow.path},
    )
    await db.commit()

    # Refresh MCP tool registry so deleted tools disappear immediately
    try:
        from src.services.mcp_server.server import refresh_workflow_tools
        await refresh_workflow_tools()
    except Exception as e:
        logger.warning(f"Failed to refresh MCP workflow tools: {e}")

    return {"status": "deleted", "detail": f"Workflow '{workflow.name}' has been removed"}
