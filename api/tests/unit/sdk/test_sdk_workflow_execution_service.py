"""Focused unit tests for the SDK workflow-mutations shared service.

Covers ``shared.sdk_workflow_execution`` — the single implementation behind
``workflows.execute()`` (``POST /api/workflows/execute``) and
``workflows.cancel()`` (``POST /api/workflows/executions/{id}/cancel``):

- auth decisions: inline-code Execute Code permission, org_id scope gate, run_as
  decided by ``authorize_run_as``, Solution inbound denial, cross-org and
  role denials,
- execution-org priority (explicit override > workflow org > caller org),
- scheduled insert (DB row, no queue dispatch),
- dispatch forms: inline code, data-provider cache hit, data-provider
  sync dispatch, normal queue dispatch, transient/sync variants,
- error mapping: 404/400/500 from the execution service,
- publish ordering (execution update before history update) and the
  transient skip,
- cancel 404/403/409 precedence and the status-guarded UPDATE,
- router thin-boundary delegation for both handlers.

DB-backed via the ``db_session`` fixture. Queue/Redis/WebSocket side
effects are patched at their source modules (the service imports them
lazily, so source-level patches apply). Tests that commit (scheduled
insert, cancel) clean up their rows explicitly.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.sdk_workflow_execution import (
    SdkWorkflowExecutionError,
    cancel_scheduled_sdk_execution,
    execute_sdk_workflow,
    is_uuid_workflow_ref,
    should_publish_request_execution_update,
)
from src.core.constants import PROVIDER_ORG_ID
from src.core.principal import UserPrincipal
from src.models.enums import ExecutionStatus
from src.services.authorization.context import AuthorizationContext, Boundary, BoundaryKind, RoleGrant
from src.services.authorization.enforce import Caller
from src.services.authorization.explain import RunAsTarget
from src.services.authorization.impersonation import DENIED_MESSAGE, RunAsError


@pytest_asyncio.fixture
async def db_session(async_engine):
    """Keep service commits visible in each test without persisting fixtures."""
    async with async_engine.connect() as connection:
        transaction = await connection.begin()
        async with AsyncSession(
            bind=connection,
            expire_on_commit=False,
            join_transaction_mode="create_savepoint",
        ) as session:
            try:
                yield session
            finally:
                await session.rollback()
                await transaction.rollback()


@pytest.fixture(autouse=True)
def _synthetic_principals_have_current_role_context():
    """Keep legacy dispatch-shape cases focused on the service branch they name.

    Authority-specific cases below create durable rows; these older cases use
    lightweight principals only to exercise queue and error mapping paths.
    """
    async def load_caller(_session, principal):
        grants = ()
        if principal.is_superuser:
            grants = (
                RoleGrant(
                    uuid4(), frozenset({"*"}), (Boundary(BoundaryKind.PLATFORM),)
                ),
            )
        return Caller(
            principal,
            AuthorizationContext(
                user_id=principal.user_id,
                home_organization_id=principal.organization_id,
                base_role_id=uuid4(),
                is_external=principal.is_external,
                base_permissions=frozenset({"workflows.execute"}),
                role_grants=grants,
            ),
        )

    with patch("src.services.authorization.enforce.load_caller", load_caller):
        yield


def _admin(org_id=None, **kwargs) -> UserPrincipal:
    return UserPrincipal(
        user_id=kwargs.get("user_id", uuid4()),
        email=kwargs.get("email", "sdk-wfexec-admin@test.local"),
        organization_id=org_id,
        name="SDK WfExec Admin",
        is_superuser=True,
        is_verified=True,
    )


def _user(org_id, **kwargs) -> UserPrincipal:
    return UserPrincipal(
        user_id=kwargs.get("user_id", uuid4()),
        email=kwargs.get("email", "sdk-wfexec-user@test.local"),
        organization_id=org_id,
        name="SDK WfExec User",
        is_superuser=False,
        is_verified=True,
    )


def _request(**kwargs):
    from src.models import WorkflowExecutionRequest

    return WorkflowExecutionRequest(**kwargs)


async def _seed_org(db_session):
    from src.models.orm.organizations import Organization as OrganizationModel

    row = OrganizationModel(
        name=f"sdk-wfexec-org-{uuid4().hex[:8]}",
        is_active=True,
        created_by="sdk-wfexec-test",
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def _seed_user(db_session, *, org_id=None, is_superuser=False, identity_kind=None):
    from src.models import User as UserORM

    row = UserORM(
        email=f"sdk-wfexec-{uuid4().hex[:8]}@example.com",
        name="SDK WfExec",
        is_superuser=is_superuser,
        organization_id=org_id,
        identity_kind=identity_kind,
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def _seed_workflow(db_session, name, *, org_id=None, **kwargs):
    from src.models.orm.workflows import Workflow as WorkflowModel

    row = WorkflowModel(
        name=name,
        function_name=kwargs.get("function_name", f"{name}_fn"),
        path=kwargs.get("path", f"workflows/{name}.py"),
        type=kwargs.get("type", "workflow"),
        organization_id=org_id,
        is_active=kwargs.get("is_active", True),
        access_level=kwargs.get("access_level", "authenticated"),
        cache_ttl_seconds=kwargs.get("cache_ttl_seconds", 0),
    )
    db_session.add(row)
    await db_session.flush()
    return row


async def _seed_app(db_session, *, org_id=None, solution_id=None):
    from src.models.orm.applications import Application

    app = Application(
        name=f"sdk-wfexec-app-{uuid4().hex[:8]}",
        slug=f"sdk-wfexec-app-{uuid4().hex[:8]}",
        organization_id=org_id,
        solution_id=solution_id,
        app_model="inline_v1",
    )
    db_session.add(app)
    await db_session.flush()
    return app


async def _ensure_default_identity(db_session, organization):
    from shared.identities import ensure_default_identity

    return await ensure_default_identity(db_session, organization)


def _app_embed_principal(app) -> UserPrincipal:
    return UserPrincipal(
        user_id=uuid4(),
        email="embed@internal.gobifrost.com",
        organization_id=app.organization_id,
        name="Embedded app",
        is_verified=True,
        is_external=True,
        embed=True,
        embed_kind="app",
        app_id=str(app.id),
    )


async def _seed_execution(db_session, name, *, user_id, org_id=None, **kwargs):
    from src.models.orm.executions import Execution as ExecutionModel

    row = ExecutionModel(
        workflow_name=name,
        workflow_id=kwargs.get("workflow_id"),
        status=kwargs.get("status", ExecutionStatus.SCHEDULED),
        parameters={},
        executed_by=user_id,
        executed_by_name="Seed User",
        organization_id=org_id,
        scheduled_at=kwargs.get("scheduled_at"),
    )
    db_session.add(row)
    await db_session.flush()
    return row


def _pending_response(execution_id="exec-1", **kwargs):
    from src.models import WorkflowExecutionResponse

    return WorkflowExecutionResponse(
        execution_id=execution_id,
        workflow_id=kwargs.get("workflow_id"),
        workflow_name=kwargs.get("workflow_name", "wf"),
        status=kwargs.get("status", ExecutionStatus.PENDING),
        result=kwargs.get("result"),
    )


def _patch_dispatch(run_result=None, **kwargs):
    """Patch queue/cache/publish seams at their source modules."""
    run_workflow = AsyncMock(return_value=run_result or _pending_response())
    run_code = AsyncMock(return_value=run_result or _pending_response())
    get_meta = AsyncMock(
        return_value={
            "name": "wf",
            "timeout_seconds": 60,
            "type": "workflow",
            "cache_ttl_seconds": 0,
        }
    )
    return (
        patch("src.services.execution.service.run_workflow", run_workflow),
        patch("src.services.execution.service.run_code", run_code),
        patch(
            "src.services.execution.service.get_workflow_for_execution", get_meta
        ),
        patch("src.core.pubsub.publish_execution_update", AsyncMock()),
        patch("src.core.pubsub.publish_history_update", AsyncMock()),
        patch("src.core.cache.data_provider_cache.get_cached_result", AsyncMock(return_value=None)),
    )


def _start_patches(patches):
    mocks = [p.start() for p in patches]
    return mocks


def _stop_patches(patches):
    for p in patches:
        p.stop()


def _run_as_target(user) -> RunAsTarget:
    return RunAsTarget(
        user_id=user.id,
        organization_id=user.organization_id,
        is_active=True,
        is_system=False,
        identity_kind=None,
        is_superuser=user.is_superuser,
        is_external=False,
        is_provider_org=False,
        email=user.email,
        name=user.name,
        privileged=False,
    )


def _patch_authorize_run_as(*, returns: RunAsTarget | None = None, raises: RunAsError | None = None):
    """Stand in for ``authorize_run_as`` with its real signature, recording each call."""
    calls: list[tuple[UserPrincipal, UUID]] = []

    async def authorize_run_as(
        db: AsyncSession, principal: UserPrincipal, run_as_user_id: UUID
    ) -> RunAsTarget | None:
        calls.append((principal, run_as_user_id))
        if raises is not None:
            raise raises
        return returns

    return patch("src.services.authorization.impersonation.authorize_run_as", authorize_run_as), calls


@pytest.mark.asyncio
class TestExecuteAuthDecisions:
    async def test_inline_code_requires_execute_code_permission(self, db_session):
        org = await _seed_org(db_session)
        principal = _user(org.id)
        req = _request(code="Y29kZQ==", input_data={})
        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        assert exc_info.value.status_code == 403

    async def test_inline_code_runs_with_only_platform_execute_code_permission(self, db_session):
        from src.services.authorization.context import AuthorizationContext
        from src.services.authorization.enforce import Caller

        org = await _seed_org(db_session)
        principal = _user(org.id)
        caller = Caller(
            principal,
            AuthorizationContext(
                user_id=principal.user_id,
                home_organization_id=org.id,
                base_role_id=uuid4(),
                is_external=False,
                base_permissions=frozenset(),
                role_grants=(
                    RoleGrant(
                        uuid4(),
                        frozenset({"code.execute"}),
                        (Boundary(BoundaryKind.PLATFORM),),
                    ),
                ),
            ),
        )
        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            with (
                patch(
                    "src.services.authorization.enforce.load_caller",
                    AsyncMock(return_value=caller),
                ),
                patch("shared.sdk_workflow_execution.access_checks.note_launch") as note_launch,
            ):
                await execute_sdk_workflow(
                    db_session,
                    principal,
                    _request(code="Y29kZQ==", input_data={}),
                    caller_org_id=org.id,
                )
        finally:
            _stop_patches(patches)
        mocks[1].assert_awaited_once()
        assert mocks[1].call_args.kwargs["context"].org_id == str(org.id)
        note_launch.assert_called_once_with(
            "code.execute", org.id, org.id, subject="inline_code"
        )

    async def test_inline_code_rejects_workflow_and_repository_permissions_without_execute_code(
        self, db_session
    ):
        from src.services.authorization.context import AuthorizationContext
        from src.services.authorization.enforce import Caller

        org = await _seed_org(db_session)
        principal = _user(org.id)
        caller = Caller(
            principal,
            AuthorizationContext(
                user_id=principal.user_id,
                home_organization_id=org.id,
                base_role_id=uuid4(),
                is_external=False,
                base_permissions=frozenset({"workflows.execute", "repository.readwrite"}),
            ),
        )

        with (
            patch(
                "src.services.authorization.enforce.load_caller",
                AsyncMock(return_value=caller),
            ),
            pytest.raises(SdkWorkflowExecutionError) as exc_info,
        ):
            await execute_sdk_workflow(
                db_session,
                principal,
                _request(code="Y29kZQ==", input_data={}),
                caller_org_id=org.id,
            )

        assert exc_info.value.status_code == 403

    async def test_normal_workflow_requires_workflows_execute_not_execute_code(
        self, db_session
    ):
        from src.services.authorization.context import AuthorizationContext
        from src.services.authorization.enforce import Caller

        org = await _seed_org(db_session)
        principal = _user(org.id)
        workflow = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        caller = Caller(
            principal,
            AuthorizationContext(
                user_id=principal.user_id,
                home_organization_id=org.id,
                base_role_id=uuid4(),
                is_external=False,
                base_permissions=frozenset(),
                role_grants=(
                    RoleGrant(
                        uuid4(),
                        frozenset({"code.execute"}),
                        (Boundary(BoundaryKind.PLATFORM),),
                    ),
                ),
            ),
        )

        with (
            patch(
                "src.services.authorization.enforce.load_caller",
                AsyncMock(return_value=caller),
            ),
            pytest.raises(SdkWorkflowExecutionError) as exc_info,
        ):
            await execute_sdk_workflow(
                db_session,
                principal,
                _request(workflow_id=str(workflow.id), input_data={}),
                caller_org_id=org.id,
            )

        assert exc_info.value.status_code == 403

    async def test_missing_workflow_and_code_is_400(self, db_session):
        from src.models import WorkflowExecutionRequest

        org = await _seed_org(db_session)
        principal = _admin(org.id)
        req = WorkflowExecutionRequest.model_construct(
            workflow_id=None, code=None, input_data={}
        )
        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        assert exc_info.value.status_code == 400

    async def test_org_id_override_requires_reachable_named_workflow_permission(self, db_session):
        org = await _seed_org(db_session)
        target = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _user(org.id)
        req = _request(workflow_id=str(wf.id), input_data={}, org_id=str(target.id))
        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        assert exc_info.value.status_code == 403

    async def test_org_override_uses_role_reach_not_provider_or_admin_flags(self, db_session):
        from src.services.authorization.context import AuthorizationContext, Boundary, BoundaryKind, RoleGrant
        from src.services.authorization.enforce import Caller

        home = await _seed_org(db_session)
        target = await _seed_org(db_session)
        principal = _user(home.id)
        caller = Caller(
            principal,
            AuthorizationContext(
                user_id=principal.user_id,
                home_organization_id=home.id,
                base_role_id=uuid4(),
                is_external=False,
                base_permissions=frozenset({"workflows.execute"}),
                role_grants=(
                    RoleGrant(
                        uuid4(),
                        frozenset({"workflows.execute"}),
                        (Boundary(BoundaryKind.ORGANIZATION, target.id),),
                    ),
                ),
            ),
        )
        workflow = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            with patch("src.services.authorization.enforce.load_caller", AsyncMock(return_value=caller)):
                await execute_sdk_workflow(
                    db_session,
                    principal,
                    _request(workflow_id=str(workflow.id), input_data={}, org_id=str(target.id)),
                    caller_org_id=home.id,
                )
        finally:
            _stop_patches(patches)
        assert mocks[0].call_args.kwargs["context"].org_id == str(target.id)

    async def test_explicit_global_scope_does_not_use_callers_home(self, db_session):
        home = await _seed_org(db_session)
        workflow = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            await execute_sdk_workflow(
                db_session, _admin(home.id),
                _request(workflow_id=str(workflow.id), input_data={}, org_id="global"),
                caller_org_id=home.id,
            )
        finally:
            _stop_patches(patches)
        assert mocks[0].call_args.kwargs["context"].org_id is None

    async def test_explicit_global_scope_still_requires_global_authority(self, db_session):
        home = await _seed_org(db_session)
        workflow = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        with pytest.raises(SdkWorkflowExecutionError) as error:
            await execute_sdk_workflow(
                db_session, _user(home.id),
                _request(workflow_id=str(workflow.id), input_data={}, org_id="global"),
                caller_org_id=home.id,
            )
        assert error.value.status_code == 403

    async def test_unknown_workflow_is_404_with_scope_detail(self, db_session):
        org = await _seed_org(db_session)
        principal = _admin(org.id)
        missing = str(uuid4())
        req = _request(workflow_id=missing, input_data={})
        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail["workflow_ref"] == missing
        assert exc_info.value.detail["derived_solution_scope"] is None

    async def test_solution_inbound_denied_is_404(self, db_session):
        org = await _seed_org(db_session)
        from src.models.orm.solutions import Solution

        stem = f"sealed-{uuid4().hex[:8]}"
        path = f"workflows/{stem}.py"
        # A loose workflow would resolve if the sealed target were allowed to
        # fall back to the shared namespace.
        await _seed_workflow(
            db_session,
            stem,
            path=path,
            function_name="main",
        )
        sealed_solution = Solution(
            id=uuid4(),
            slug=f"sealed-{uuid4().hex[:8]}",
            name="Sealed SDK workflow test",
            organization_id=org.id,
            allow_inbound_access=False,
        )
        db_session.add(sealed_solution)
        await db_session.flush()

        principal = _admin(org.id)
        req = _request(
            workflow_id=f"{path}::main",
            input_data={},
            solution_id=str(sealed_solution.id),
        )

        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == {
            "message": f"Workflow '{path}::main' not found"
        }

    async def test_cross_org_uuid_ref_is_404(self, db_session):
        org_a = await _seed_org(db_session)
        org_b = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}", org_id=org_a.id)
        principal = _user(org_b.id)
        req = _request(workflow_id=str(wf.id), input_data={})
        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org_b.id
            )
        assert exc_info.value.status_code == 404

    async def test_portable_ref_without_role_is_403(self, db_session):
        org = await _seed_org(db_session)
        stem = f"gated-{uuid4().hex[:8]}"
        await _seed_workflow(
            db_session,
            stem,
            org_id=org.id,
            access_level="role_based",
            path=f"workflows/{stem}.py",
            function_name="gated_fn",
        )
        principal = _user(org.id)
        # Path refs resolve without role checks; the explicit can_access
        # assertion then denies with 403.
        req = _request(workflow_id=f"workflows/{stem}.py::gated_fn", input_data={})
        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        assert exc_info.value.status_code == 403


@pytest.mark.asyncio
class TestAppEmbedCapability:
    async def test_human_app_context_must_be_visible_in_the_execution_scope_for_priority(self, db_session):
        org = await _seed_org(db_session)
        foreign_org = await _seed_org(db_session)
        workflow = await _seed_workflow(
            db_session, f"app-priority-{uuid4().hex[:8]}", org_id=org.id,
            execution_lane="auto",
        )
        valid_app = await _seed_app(db_session, org_id=org.id)
        global_app = await _seed_app(db_session)
        forged_app = await _seed_app(db_session, org_id=foreign_org.id)
        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            for app_id in (None, "not-a-uuid", str(forged_app.id), str(valid_app.id), str(global_app.id)):
                await execute_sdk_workflow(
                    db_session,
                    _admin(org.id),
                    _request(workflow_id=str(workflow.id), input_data={}),
                    caller_org_id=org.id,
                    context_app_id=app_id,
                )
        finally:
            _stop_patches(patches)

        assert [call.kwargs["trusted_app_context"] for call in mocks[0].await_args_list] == [
            False, False, False, True, True,
        ]

    async def test_bound_app_executes_an_authenticated_workflow_as_its_default_identity(
        self, db_session
    ):
        org = await _seed_org(db_session)
        identity = await _ensure_default_identity(db_session, org)
        app = await _seed_app(db_session, org_id=org.id)
        workflow = await _seed_workflow(
            db_session,
            f"app-embed-{uuid4().hex[:8]}",
            org_id=org.id,
            access_level="authenticated",
        )
        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            await execute_sdk_workflow(
                db_session,
                _app_embed_principal(app),
                _request(workflow_id=str(workflow.id), input_data={}),
                caller_org_id=None,
            )
        finally:
            _stop_patches(patches)

        context = mocks[0].call_args.kwargs["context"]
        assert context.user_id == str(identity.id)
        assert context.org_id == str(org.id)

    async def test_bound_app_scheduling_records_its_default_identity(self, db_session):
        from src.models.orm.executions import Execution

        org = await _seed_org(db_session)
        identity = await _ensure_default_identity(db_session, org)
        app = await _seed_app(db_session, org_id=org.id)
        workflow = await _seed_workflow(
            db_session,
            f"app-embed-scheduled-{uuid4().hex[:8]}",
            org_id=org.id,
            access_level="authenticated",
        )

        result = await execute_sdk_workflow(
            db_session,
            _app_embed_principal(app),
            _request(
                workflow_id=str(workflow.id), input_data={}, delay_seconds=60
            ),
            caller_org_id=None,
        )

        row = await db_session.get(Execution, UUID(result.execution_id))
        assert row is not None
        assert row.executed_by == identity.id

    async def test_bound_app_refuses_a_forged_parent_app_before_dispatch(self, db_session):
        org = await _seed_org(db_session)
        await _ensure_default_identity(db_session, org)
        app = await _seed_app(db_session, org_id=org.id)
        forged_parent = await _seed_app(db_session, org_id=org.id)
        workflow = await _seed_workflow(
            db_session,
            f"app-embed-{uuid4().hex[:8]}",
            org_id=org.id,
            access_level="authenticated",
        )
        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            with pytest.raises(SdkWorkflowExecutionError) as exc_info:
                await execute_sdk_workflow(
                    db_session,
                    _app_embed_principal(app),
                    _request(
                        workflow_id=str(workflow.id),
                        input_data={},
                    ),
                    caller_org_id=None,
                    context_app_id=str(forged_parent.id),
                )
        finally:
            _stop_patches(patches)

        assert exc_info.value.status_code == 404
        mocks[0].assert_not_awaited()

    async def test_signed_app_org_mismatch_is_forbidden(self, db_session):
        app_org = await _seed_org(db_session)
        signed_org = await _seed_org(db_session)
        app = await _seed_app(db_session, org_id=app_org.id)
        principal = _app_embed_principal(app)
        principal.organization_id = signed_org.id

        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session,
                principal,
                _request(workflow_id=str(uuid4()), input_data={}),
                caller_org_id=signed_org.id,
            )

        assert exc_info.value.status_code == 403

    async def test_bound_app_cannot_execute_a_cross_org_workflow(self, db_session):
        app_org = await _seed_org(db_session)
        workflow_org = await _seed_org(db_session)
        await _ensure_default_identity(db_session, app_org)
        app = await _seed_app(db_session, org_id=app_org.id)
        workflow = await _seed_workflow(
            db_session,
            f"app-embed-cross-org-{uuid4().hex[:8]}",
            org_id=workflow_org.id,
            access_level="authenticated",
        )

        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session,
                _app_embed_principal(app),
                _request(workflow_id=str(workflow.id), input_data={}),
                caller_org_id=None,
            )

        assert exc_info.value.status_code == 404

    async def test_bound_app_cannot_execute_a_role_based_workflow(self, db_session):
        org = await _seed_org(db_session)
        await _ensure_default_identity(db_session, org)
        app = await _seed_app(db_session, org_id=org.id)
        workflow = await _seed_workflow(
            db_session,
            f"app-embed-role-{uuid4().hex[:8]}",
            org_id=org.id,
            access_level="role_based",
        )

        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session,
                _app_embed_principal(app),
                _request(workflow_id=str(workflow.id), input_data={}),
                caller_org_id=None,
            )

        assert exc_info.value.status_code == 404


@pytest.mark.asyncio
class TestExecuteRunAs:
    async def _dispatched_context(self, db_session, principal, **request):
        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            await execute_sdk_workflow(
                db_session, principal, _request(input_data={}, **request), caller_org_id=principal.organization_id
            )
        finally:
            _stop_patches(patches)
        return mocks[0].call_args[1]

    @pytest.mark.parametrize(
        "error",
        [
            RunAsError(403, DENIED_MESSAGE),
            RunAsError(404, "Run As user 'someone' not found"),
            RunAsError(400, "Run As user 'someone' is inactive"),
        ],
        ids=["refused", "unknown", "inactive"],
    )
    async def test_a_refused_run_as_keeps_the_status_and_message(self, db_session, error):
        org = await _seed_org(db_session)
        other = await _seed_user(db_session, org_id=org.id)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _user(org.id)
        authorize, calls = _patch_authorize_run_as(raises=error)

        with authorize, pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await execute_sdk_workflow(
                db_session,
                principal,
                _request(workflow_id=str(wf.id), input_data={}, run_as=str(other.id)),
                caller_org_id=org.id,
            )

        assert (exc_info.value.status_code, exc_info.value.detail) == (error.status_code, error.detail)
        assert calls == [(principal, other.id)]

    async def test_an_allowed_run_as_acts_as_the_user_and_keeps_the_caller_as_run_user(self, db_session):
        from shared.run_lineage import person_lineage

        org = await _seed_org(db_session)
        target = await _seed_user(db_session, org_id=org.id)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _user(org.id)
        authorize, calls = _patch_authorize_run_as(returns=_run_as_target(target))

        with authorize:
            dispatched = await self._dispatched_context(
                db_session, principal, workflow_id=str(wf.id), run_as=str(target.id)
            )

        acting = dispatched["context"]
        expected_lineage = person_lineage(principal.user_id)
        expected = (str(target.id), target.email, target.name, False)
        assert (acting.user_id, acting.email, acting.name, acting.is_platform_admin) == expected
        assert dispatched["lineage"] == expected_lineage
        assert calls == [(principal, target.id)]

    async def test_agent_runtime_keeps_origin_for_a_nested_workflow(self, db_session, monkeypatch):
        from src.services.authorization.explain import RunUser
        from src.services.authorization.runtime import RuntimeAuthority

        org = await _seed_org(db_session)
        principal = _user(org.id)
        agent_id = uuid4()
        from shared.execution_provenance import ExecutionProvenance
        monkeypatch.setattr("src.services.authorization.runtime.load_execution_provenance", AsyncMock(return_value=ExecutionProvenance("agent", agent_id)))
        authority_context = AuthorizationContext(
            user_id=principal.user_id,
            home_organization_id=org.id,
            base_role_id=uuid4(),
            is_external=False,
            base_permissions=frozenset({"workflows.execute"}),
        )
        principal.runtime_authority = RuntimeAuthority(
            kind="agent_run",
            credential_id=uuid4(),
            run_user=RunUser(principal.user_id, authority_context, None, is_active=True),
            powers=None,
            acting_user_id=principal.user_id,
            organization_id=org.id,
            workflow_id=None,
            started_by_user_id=None,
            root_execution_id=None,
        )
        workflow = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")

        dispatched = await self._dispatched_context(
            db_session, principal, workflow_id=str(workflow.id)
        )

        context = dispatched["context"]
        assert context.execution_origin == "agent"
        assert context.agent_id == str(agent_id)

    async def test_agent_runtime_sdk_dispatch_preserves_provenance_at_the_queue_boundary(
        self, db_session, monkeypatch
    ):
        """The SDK execution path must serialize agent provenance for the worker."""
        from src.services.authorization.explain import RunUser
        from src.services.authorization.runtime import RuntimeAuthority

        org = await _seed_org(db_session)
        principal = _user(org.id)
        agent_id = uuid4()
        from shared.execution_provenance import ExecutionProvenance
        monkeypatch.setattr("src.services.authorization.runtime.load_execution_provenance", AsyncMock(return_value=ExecutionProvenance("agent", agent_id)))
        authority_context = AuthorizationContext(
            user_id=principal.user_id,
            home_organization_id=org.id,
            base_role_id=uuid4(),
            is_external=False,
            base_permissions=frozenset({"workflows.execute"}),
        )
        principal.runtime_authority = RuntimeAuthority(
            kind="agent_run",
            credential_id=uuid4(),
            run_user=RunUser(principal.user_id, authority_context, None, is_active=True),
            powers=None,
            acting_user_id=principal.user_id,
            organization_id=org.id,
            workflow_id=None,
            started_by_user_id=None,
            root_execution_id=None,
        )
        workflow = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        import hashlib
        from src.services.file_index_service import FileIndexService

        source = b"def run(): pass\n"
        await FileIndexService(db_session).index(
            workflow.path, source, hashlib.sha256(source).hexdigest(), "test",
        )
        with (
            patch("src.services.execution.async_executor._accept", new=AsyncMock()) as accept,
            patch("src.core.pubsub.publish_execution_update", new=AsyncMock()),
            patch("src.core.pubsub.publish_history_update", new=AsyncMock()),
        ):
            await execute_sdk_workflow(
                db_session,
                principal,
                _request(workflow_id=str(workflow.id), input_data={}),
                caller_org_id=org.id,
            )

        pending = accept.await_args.args[0]
        assert pending["is_agent"] is True
        assert pending["execution_origin"] == "agent"
        assert pending["agent_id"] == str(agent_id)

    @pytest.mark.parametrize("identity_kind", [None, "custom"], ids=["person", "managed_identity"])
    async def test_a_workflow_naming_its_run_user_acts_as_the_run_user(self, db_session, identity_kind):
        from src.core.constants import SYSTEM_USER_ID
        from src.models.contracts.workflow_permissions import WorkflowPermissionMode
        from src.services.authorization.explain import Powers, RunUser
        from src.services.authorization.runtime import RuntimeAuthority

        org = await _seed_org(db_session)
        person = await _seed_user(db_session, org_id=org.id, identity_kind=identity_kind)
        parent = await _seed_execution(db_session, "parent", user_id=person.id, org_id=org.id)
        parent.run_user_id = person.id
        parent.started_by_user_id = person.id
        await db_session.flush()
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        engine = UserPrincipal(
            user_id=UUID(SYSTEM_USER_ID),
            email="engine@internal",
            organization_id=org.id,
            is_superuser=True,
            engine_execution_id=str(parent.id),
            run_user_id=person.id,
        )
        context = AuthorizationContext(
            user_id=person.id,
            home_organization_id=org.id,
            base_role_id=uuid4(),
            is_external=False,
            base_permissions=frozenset({"workflows.execute"}),
        )
        engine.runtime_authority = RuntimeAuthority(
            kind="workflow_execution",
            credential_id=uuid4(),
            run_user=RunUser(person.id, context, None, is_active=True),
            powers=Powers(WorkflowPermissionMode.FULL, ()),
            acting_user_id=person.id,
            organization_id=org.id,
            workflow_id=wf.id,
            started_by_user_id=person.id,
            root_execution_id=parent.id,
        )

        dispatched = await self._dispatched_context(
            db_session, engine, workflow_id=str(wf.id), run_as=str(person.id)
        )

        acting = dispatched["context"]
        expected = (str(person.id), person.email, False)
        assert (acting.user_id, acting.email, acting.is_platform_admin) == expected

    async def test_a_person_naming_themselves_runs_exactly_as_without_run_as(self, db_session):
        org = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _user(org.id)

        plain = await self._dispatched_context(db_session, principal, workflow_id=str(wf.id))
        named = await self._dispatched_context(
            db_session, principal, workflow_id=str(wf.id), run_as=str(principal.user_id)
        )

        acting = [(c.user_id, c.email, c.name, c.is_platform_admin) for c in (plain["context"], named["context"])]
        assert acting[0] == acting[1]
        assert named["lineage"] == plain["lineage"]

    async def test_without_run_as_the_caller_acts_and_nothing_is_authorized(self, db_session):
        org = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _user(org.id)
        authorize, calls = _patch_authorize_run_as()

        with authorize:
            dispatched = await self._dispatched_context(db_session, principal, workflow_id=str(wf.id))

        acting = dispatched["context"]
        expected = (str(principal.user_id), principal.email, False)
        assert (acting.user_id, acting.email, acting.is_platform_admin) == expected
        assert calls == []


@pytest.mark.asyncio
class TestExecuteScheduling:
    async def test_delay_seconds_inserts_scheduled_row_without_dispatch(
        self, db_session
    ):
        from src.models.orm.executions import Execution as ExecutionModel

        org = await _seed_org(db_session)
        admin_row = await _seed_user(db_session, org_id=org.id, is_superuser=True)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _admin(org.id, user_id=admin_row.id)
        req = _request(workflow_id=str(wf.id), input_data={"a": 1}, delay_seconds=300)

        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            before = datetime.now(timezone.utc)
            result = await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        finally:
            _stop_patches(patches)

        assert result.status == ExecutionStatus.SCHEDULED
        assert result.workflow_id == str(wf.id)
        assert result.scheduled_at is not None
        assert result.scheduled_at >= before
        mocks[0].assert_not_awaited()  # run_workflow
        mocks[2].assert_not_awaited()  # get_workflow_for_execution

        row = (
            await db_session.execute(
                select(ExecutionModel).where(
                    ExecutionModel.id == UUID(result.execution_id)
                )
            )
        ).scalar_one()
        assert row.status == ExecutionStatus.SCHEDULED
        assert row.parameters == {"a": 1}
        assert row.organization_id == org.id
        assert row.executed_by == principal.user_id
        assert (row.run_user_id, row.started_by_user_id, row.root_execution_id) == (
            admin_row.id,
            admin_row.id,
            row.id,
        )
        # Without run_as the row keeps nothing to decide again when it fires.
        assert row.execution_context == {"is_platform_admin": True}

        await db_session.execute(
            delete(ExecutionModel).where(ExecutionModel.id == row.id)
        )
        await db_session.commit()

    async def test_run_as_applies_to_scheduled_row(self, db_session):
        from src.models.orm.executions import Execution as ExecutionModel

        org = await _seed_org(db_session)
        target = await _seed_user(db_session, org_id=org.id)
        admin_row = await _seed_user(db_session, org_id=org.id, is_superuser=True)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _admin(org.id, user_id=admin_row.id)
        req = _request(
            workflow_id=str(wf.id),
            input_data={},
            delay_seconds=300,
            run_as=str(target.id),
        )
        authorize, _calls = _patch_authorize_run_as(returns=_run_as_target(target))
        with authorize:
            result = await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        assert result.status == ExecutionStatus.SCHEDULED
        row = (
            await db_session.execute(
                select(ExecutionModel).where(
                    ExecutionModel.id == UUID(result.execution_id)
                )
            )
        ).scalar_one()
        assert row.executed_by == target.id
        # The run is for the admin who called; run_as changes the acting user only.
        assert (row.run_user_id, row.started_by_user_id, row.root_execution_id) == (
            admin_row.id,
            admin_row.id,
            row.id,
        )
        # A person decided it, so the promoter judges it again on their roles.
        run_as = {
            "user_id": str(target.id),
            "authorized_by": str(admin_row.id),
            "enforced": True,
            "workflow_id": None,
        }
        assert row.execution_context == {"is_platform_admin": False, "run_as": run_as}

        await db_session.execute(
            delete(ExecutionModel).where(ExecutionModel.id == row.id)
        )
        await db_session.commit()


@pytest.mark.asyncio
class TestExecuteLineage:
    async def _dispatched_lineage(self, db_session, principal, **request):
        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            await execute_sdk_workflow(
                db_session, principal, _request(**request), caller_org_id=principal.organization_id
            )
        finally:
            _stop_patches(patches)
        run_workflow, run_code = mocks[0], mocks[1]
        call = run_workflow.await_args or run_code.await_args
        return call.kwargs["lineage"]

    async def test_person_run_is_for_the_person(self, db_session):
        from shared.run_lineage import person_lineage

        org = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _admin(org.id)

        lineage = await self._dispatched_lineage(db_session, principal, workflow_id=str(wf.id))

        assert lineage == person_lineage(principal.user_id)

    async def test_child_run_copies_the_parent_lineage(self, db_session):
        from shared.run_lineage import RunLineage
        from src.core.constants import SYSTEM_USER_ID

        org = await _seed_org(db_session)
        person = await _seed_user(db_session, org_id=org.id)
        root = uuid4()
        parent = await _seed_execution(db_session, "parent", user_id=person.id, org_id=org.id)
        parent.run_user_id = person.id
        parent.started_by_user_id = person.id
        parent.root_execution_id = root
        await db_session.flush()
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        engine = UserPrincipal(
            user_id=UUID(SYSTEM_USER_ID),
            email="engine@internal",
            organization_id=org.id,
            is_superuser=True,
            engine_execution_id=str(parent.id),
        )

        lineage = await self._dispatched_lineage(db_session, engine, workflow_id=str(wf.id))

        assert lineage == RunLineage(person.id, person.id, root)

    async def test_inline_code_run_is_for_the_person(self, db_session):
        from shared.run_lineage import person_lineage

        org = await _seed_org(db_session)
        principal = _admin(org.id)

        lineage = await self._dispatched_lineage(db_session, principal, code="print(1)")

        assert lineage == person_lineage(principal.user_id)


@pytest.mark.asyncio
class TestExecuteDispatch:
    async def test_normal_enqueue_calls_run_workflow(self, db_session):
        org = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _admin(org.id)
        req = _request(workflow_id=str(wf.id), input_data={"x": 1})

        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            result = await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        finally:
            _stop_patches(patches)

        run_workflow, _, get_meta, pub_exec, pub_hist, _ = mocks
        assert result.status == ExecutionStatus.PENDING
        get_meta.assert_awaited_once_with(str(wf.id), db=db_session)
        run_workflow.assert_awaited_once()
        assert run_workflow.call_args[1]["workflow_id"] == str(wf.id)
        assert run_workflow.call_args[1]["sync"] is False
        pub_exec.assert_awaited_once()
        pub_hist.assert_awaited_once()

    async def test_publish_order_is_execution_then_history(self, db_session):
        org = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _admin(org.id)
        req = _request(workflow_id=str(wf.id), input_data={})

        order: list[str] = []
        run_workflow = AsyncMock(return_value=_pending_response())
        pub_exec = AsyncMock(side_effect=lambda **kw: order.append("execution"))
        pub_hist = AsyncMock(side_effect=lambda **kw: order.append("history"))
        patches = [
            patch("src.services.execution.service.run_workflow", run_workflow),
            patch(
                "src.services.execution.service.get_workflow_for_execution",
                AsyncMock(return_value={"name": "wf", "timeout_seconds": 60}),
            ),
            patch("src.core.pubsub.publish_execution_update", pub_exec),
            patch("src.core.pubsub.publish_history_update", pub_hist),
            patch(
                "src.core.cache.data_provider_cache.get_cached_result",
                AsyncMock(return_value=None),
            ),
        ]
        _start_patches(patches)
        try:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        finally:
            _stop_patches(patches)
        assert order == ["execution", "history"]

    async def test_transient_skips_publish(self, db_session):
        org = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _admin(org.id)
        req = _request(workflow_id=str(wf.id), input_data={}, transient=True)

        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        finally:
            _stop_patches(patches)

        mocks[3].assert_not_awaited()
        mocks[4].assert_not_awaited()

    async def test_terminal_sync_result_marks_transient(self, db_session):
        org = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _admin(org.id)
        req = _request(workflow_id=str(wf.id), input_data={}, sync=True)

        patches = _patch_dispatch(
            run_result=_pending_response(status=ExecutionStatus.SUCCESS)
        )
        _start_patches(patches)
        try:
            result = await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        finally:
            _stop_patches(patches)
        assert result.is_transient is True

    async def test_inline_code_dispatches_to_run_code(self, db_session):
        org = await _seed_org(db_session)
        principal = _admin(org.id)
        req = _request(code="Y29kZQ==", input_data={}, script_name="probe")

        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            result = await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        finally:
            _stop_patches(patches)

        run_workflow, run_code, _, _, _, _ = mocks
        run_code.assert_awaited_once()
        assert run_code.call_args[1]["script_name"] == "probe"
        run_workflow.assert_not_awaited()
        assert result.status == ExecutionStatus.PENDING

    async def test_data_provider_cache_hit_returns_inline(self, db_session):
        org = await _seed_org(db_session)
        wf = await _seed_workflow(
            db_session,
            f"dp-{uuid4().hex[:8]}",
            type="data_provider",
            cache_ttl_seconds=300,
        )
        principal = _admin(org.id)
        req = _request(workflow_id=str(wf.id), input_data={}, transient=True)

        run_workflow = AsyncMock(return_value=_pending_response())
        cached = AsyncMock(return_value={"data": [{"id": 1}]})
        patches = [
            patch("src.services.execution.service.run_workflow", run_workflow),
            patch(
                "src.services.execution.service.get_workflow_for_execution",
                AsyncMock(),
            ),
            patch(
                "shared.sdk_provider_cache.build_provider_cache_scope",
                AsyncMock(return_value=SimpleNamespace(
                    workflow_id=wf.id, authority_fingerprint="current-authority", ttl_seconds=300,
                )),
            ),
            patch("src.core.cache.data_provider_cache.get_cached_result", cached),
        ]
        _start_patches(patches)
        try:
            result = await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        finally:
            _stop_patches(patches)

        assert result.status == ExecutionStatus.SUCCESS
        assert result.result == [{"id": 1}]
        assert result.is_transient is True
        run_workflow.assert_not_awaited()

    async def test_data_provider_non_transient_dispatches(self, db_session):
        org = await _seed_org(db_session)
        wf = await _seed_workflow(
            db_session,
            f"dp-{uuid4().hex[:8]}",
            type="data_provider",
            cache_ttl_seconds=300,
        )
        principal = _admin(org.id)
        req = _request(workflow_id=str(wf.id), input_data={}, transient=False)

        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            result = await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=org.id
            )
        finally:
            _stop_patches(patches)

        mocks[0].assert_awaited_once()
        assert mocks[0].call_args[1]["sync"] is True
        assert result.is_transient is False

    async def test_execution_error_mapping(self, db_session):
        from src.services.execution.service import (
            WorkflowLoadError,
            WorkflowNotFoundError,
        )

        org = await _seed_org(db_session)
        wf = await _seed_workflow(db_session, f"wf-{uuid4().hex[:8]}")
        principal = _admin(org.id)
        req = _request(workflow_id=str(wf.id), input_data={})

        cases = [
            (WorkflowNotFoundError("gone"), 404),
            (WorkflowLoadError("broken"), 500),
            (ValueError("is a service"), 400),
            (RuntimeError("boom"), 500),
        ]
        for error, status_code in cases:
            patches = _patch_dispatch()
            _start_patches(patches)
            try:
                # Stop this nested patch before stopping the outer patches;
                # otherwise its exit restores the outer AsyncMock globally.
                with patch(
                    "src.services.execution.service.run_workflow",
                    new=AsyncMock(side_effect=error),
                ):
                    with pytest.raises(SdkWorkflowExecutionError) as exc_info:
                        await execute_sdk_workflow(
                            db_session, principal, req, caller_org_id=org.id
                        )
            finally:
                _stop_patches(patches)
            assert exc_info.value.status_code == status_code
            if isinstance(error, RuntimeError):
                assert "Failed to execute workflow" in exc_info.value.detail

    async def test_org_scoped_workflow_pins_execution_org(self, db_session):
        wf_org = await _seed_org(db_session)
        caller_org = await _seed_org(db_session)
        wf = await _seed_workflow(
            db_session, f"wf-{uuid4().hex[:8]}", org_id=wf_org.id
        )
        principal = _admin(caller_org.id)
        req = _request(workflow_id=str(wf.id), input_data={})

        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=caller_org.id
            )
        finally:
            _stop_patches(patches)

        shared_ctx = mocks[0].call_args[1]["context"]
        assert shared_ctx.org_id == str(wf_org.id)

    async def test_explicit_org_id_override_wins(self, db_session):
        wf_org = await _seed_org(db_session)
        target_org = await _seed_org(db_session)
        admin = await _seed_user(db_session, org_id=PROVIDER_ORG_ID, is_superuser=True)
        principal = _admin(org_id=admin.organization_id, user_id=admin.id)
        wf = await _seed_workflow(
            db_session, f"wf-{uuid4().hex[:8]}", org_id=wf_org.id
        )
        req = _request(
            workflow_id=str(wf.id), input_data={}, org_id=str(target_org.id)
        )

        patches = _patch_dispatch()
        mocks = _start_patches(patches)
        try:
            await execute_sdk_workflow(
                db_session, principal, req, caller_org_id=None
            )
        finally:
            _stop_patches(patches)

        shared_ctx = mocks[0].call_args[1]["context"]
        assert shared_ctx.org_id == str(target_org.id)


@pytest.mark.asyncio
class TestCancelScheduled:
    async def test_runtime_cancellation_uses_the_original_run_user(self, db_session):
        from src.models.contracts.workflow_permissions import WorkflowPermissionMode
        from src.services.authorization.context import AuthorizationContext
        from src.services.authorization.enforce import Caller
        from src.services.authorization.explain import Powers, RunUser
        from src.services.authorization.runtime import RuntimeAuthority

        org = await _seed_org(db_session)
        original = await _seed_user(db_session, org_id=org.id)
        actor = await _seed_user(db_session, org_id=org.id)
        effects_user = await _seed_user(db_session, org_id=org.id)
        row = await _seed_execution(db_session, "wf", user_id=effects_user.id, org_id=org.id)
        row.run_user_id = original.id
        row.started_by_user_id = original.id
        row.root_execution_id = row.id
        await db_session.commit()
        context = AuthorizationContext(
            user_id=original.id,
            home_organization_id=org.id,
            base_role_id=uuid4(),
            is_external=False,
            base_permissions=frozenset({"workflows.execute"}),
        )
        principal = _user(org.id, user_id=actor.id)
        principal.runtime_authority = RuntimeAuthority(
            kind="workflow_execution",
            credential_id=uuid4(),
            run_user=RunUser(original.id, context, None, is_active=True),
            powers=Powers(WorkflowPermissionMode.RESTRICTED, ()),
            acting_user_id=actor.id,
            organization_id=org.id,
            workflow_id=uuid4(),
            started_by_user_id=original.id,
            root_execution_id=row.id,
        )
        try:
            with patch(
                "src.services.authorization.enforce.load_caller",
                AsyncMock(return_value=Caller(principal, context)),
            ):
                result = await cancel_scheduled_sdk_execution(
                    db_session, principal, row.id
                )
            assert result["status"] == ExecutionStatus.CANCELLED.value
        finally:
            await db_session.execute(delete(row.__class__).where(row.__class__.id == row.id))
            await db_session.commit()

    async def test_missing_row_is_404(self, db_session):
        principal = _admin()
        with pytest.raises(SdkWorkflowExecutionError) as exc_info:
            await cancel_scheduled_sdk_execution(
                db_session, principal, uuid4(), caller_org_id=None
            )
        assert exc_info.value.status_code == 404

    async def test_cross_org_non_admin_is_403(self, db_session):
        org_a = await _seed_org(db_session)
        org_b = await _seed_org(db_session)
        submitter = await _seed_user(db_session, org_id=org_a.id)
        row = await _seed_execution(
            db_session, "wf", user_id=submitter.id, org_id=org_a.id
        )
        await db_session.commit()
        try:
            principal = _user(org_b.id)
            with pytest.raises(SdkWorkflowExecutionError) as exc_info:
                await cancel_scheduled_sdk_execution(
                    db_session, principal, row.id, caller_org_id=org_b.id
                )
            assert exc_info.value.status_code == 403
        finally:
            await db_session.execute(
                delete(row.__class__).where(row.__class__.id == row.id)
            )
            await db_session.commit()

    async def test_non_submitter_non_admin_is_403(self, db_session):
        org = await _seed_org(db_session)
        submitter = await _seed_user(db_session, org_id=org.id)
        other = await _seed_user(db_session, org_id=org.id)
        row = await _seed_execution(
            db_session, "wf", user_id=submitter.id, org_id=org.id
        )
        await db_session.commit()
        try:
            principal = _user(org.id, user_id=other.id)
            with pytest.raises(SdkWorkflowExecutionError) as exc_info:
                await cancel_scheduled_sdk_execution(
                    db_session, principal, row.id, caller_org_id=org.id
                )
            assert exc_info.value.status_code == 403
        finally:
            await db_session.execute(
                delete(row.__class__).where(row.__class__.id == row.id)
            )
            await db_session.commit()

    async def test_happy_path_flips_to_cancelled(self, db_session):
        from src.models.orm.executions import Execution as ExecutionModel

        org = await _seed_org(db_session)
        submitter = await _seed_user(db_session, org_id=org.id)
        row = await _seed_execution(
            db_session, "wf", user_id=submitter.id, org_id=org.id
        )
        await db_session.commit()
        try:
            principal = _user(org.id, user_id=submitter.id)
            result = await cancel_scheduled_sdk_execution(
                db_session, principal, row.id, caller_org_id=org.id
            )
            assert result == {
                "execution_id": str(row.id),
                "status": ExecutionStatus.CANCELLED.value,
            }
            await db_session.rollback()
            fresh = (
                await db_session.execute(
                    select(ExecutionModel).where(ExecutionModel.id == row.id)
                )
            ).scalar_one()
            assert fresh.status == ExecutionStatus.CANCELLED
            assert fresh.completed_at is not None
        finally:
            await db_session.execute(
                delete(ExecutionModel).where(ExecutionModel.id == row.id)
            )
            await db_session.commit()

    async def test_already_terminal_is_409(self, db_session):
        org = await _seed_org(db_session)
        submitter = await _seed_user(db_session, org_id=org.id)
        row = await _seed_execution(
            db_session,
            "wf",
            user_id=submitter.id,
            org_id=org.id,
            status=ExecutionStatus.CANCELLED,
        )
        await db_session.commit()
        try:
            principal = _user(org.id, user_id=submitter.id)
            with pytest.raises(SdkWorkflowExecutionError) as exc_info:
                await cancel_scheduled_sdk_execution(
                    db_session, principal, row.id, caller_org_id=org.id
                )
            assert exc_info.value.status_code == 409
            assert "Cancelled" in exc_info.value.detail
        finally:
            from src.models.orm.executions import Execution as ExecutionModel

            await db_session.execute(
                delete(ExecutionModel).where(ExecutionModel.id == row.id)
            )
            await db_session.commit()

    async def test_admin_may_cancel_foreign_row(self, db_session):
        from src.models.orm.executions import Execution as ExecutionModel

        org = await _seed_org(db_session)
        submitter = await _seed_user(db_session, org_id=org.id)
        row = await _seed_execution(
            db_session, "wf", user_id=submitter.id, org_id=org.id
        )
        await db_session.commit()
        try:
            principal = _admin()
            result = await cancel_scheduled_sdk_execution(
                db_session, principal, row.id, caller_org_id=None
            )
            assert result["status"] == ExecutionStatus.CANCELLED.value
        finally:
            await db_session.execute(
                delete(ExecutionModel).where(ExecutionModel.id == row.id)
            )
            await db_session.commit()

    async def _run_as_row(self, db_session, *, root_of_its_own: bool):
        """A scheduled row acting as a Contoso colleague, started by a Contoso initiator."""
        org = await _seed_org(db_session)
        initiator = await _seed_user(db_session, org_id=org.id)
        colleague = await _seed_user(db_session, org_id=org.id)
        unrelated = await _seed_user(db_session, org_id=org.id)
        row = await _seed_execution(db_session, "wf", user_id=colleague.id, org_id=org.id)
        row.run_user_id = initiator.id
        row.started_by_user_id = initiator.id
        row.root_execution_id = row.id if root_of_its_own else uuid4()
        await db_session.commit()
        return org, row, {"initiator": initiator, "colleague": colleague, "unrelated": unrelated}

    async def test_the_initiator_may_cancel_a_run_they_started_as_someone_else(self, db_session):
        from src.models.orm.executions import Execution as ExecutionModel

        org, row, people = await self._run_as_row(db_session, root_of_its_own=True)
        try:
            principal = _user(org.id, user_id=people["initiator"].id)
            result = await cancel_scheduled_sdk_execution(db_session, principal, row.id, caller_org_id=org.id)
            assert result["status"] == ExecutionStatus.CANCELLED.value
        finally:
            await db_session.execute(delete(ExecutionModel).where(ExecutionModel.id == row.id))
            await db_session.commit()

    @pytest.mark.parametrize(
        ("caller", "root_of_its_own"),
        [("initiator", False), ("unrelated", True)],
        ids=["initiator_of_a_child_run", "unrelated_caller"],
    )
    async def test_a_run_as_row_is_not_cancellable_by_anyone_else(self, db_session, caller, root_of_its_own):
        from src.models.orm.executions import Execution as ExecutionModel

        org, row, people = await self._run_as_row(db_session, root_of_its_own=root_of_its_own)
        try:
            principal = _user(org.id, user_id=people[caller].id)
            with pytest.raises(SdkWorkflowExecutionError) as exc_info:
                await cancel_scheduled_sdk_execution(db_session, principal, row.id, caller_org_id=org.id)
            refusal = (exc_info.value.status_code, exc_info.value.detail)
            assert refusal == (403, "Access denied")
        finally:
            await db_session.execute(delete(ExecutionModel).where(ExecutionModel.id == row.id))
            await db_session.commit()

    async def test_the_acting_user_still_cancels_a_run_as_row(self, db_session):
        from src.models.orm.executions import Execution as ExecutionModel

        org, row, people = await self._run_as_row(db_session, root_of_its_own=True)
        try:
            principal = _user(org.id, user_id=people["colleague"].id)
            result = await cancel_scheduled_sdk_execution(db_session, principal, row.id, caller_org_id=org.id)
            assert result["status"] == ExecutionStatus.CANCELLED.value
        finally:
            await db_session.execute(delete(ExecutionModel).where(ExecutionModel.id == row.id))
            await db_session.commit()


class TestHelpers:
    def test_is_uuid_workflow_ref(self):
        assert is_uuid_workflow_ref(str(uuid4())) is True
        assert is_uuid_workflow_ref("workflows/x.py::fn") is False
        assert is_uuid_workflow_ref("my-workflow") is False

    def test_should_publish_request_execution_update(self):
        assert should_publish_request_execution_update(ExecutionStatus.PENDING)
        assert should_publish_request_execution_update(ExecutionStatus.RUNNING)
        assert not should_publish_request_execution_update(ExecutionStatus.SUCCESS)
        assert not should_publish_request_execution_update(ExecutionStatus.FAILED)


@pytest.mark.asyncio
class TestRouterBoundaries:
    """Handlers delegate to the shared service and map its errors."""

    async def test_execute_delegates_and_maps_errors(self):
        from src.routers.workflows import execute_workflow

        principal = _admin()
        request = _request(workflow_id=str(uuid4()), input_data={})
        ctx = SimpleNamespace(
            user=principal,
            org_id=None,
            solution_id=None,
            app_id=None,
            caller_solution_id=None,
        )
        sentinel = _pending_response()
        with patch(
            "shared.sdk_workflow_execution.execute_sdk_workflow",
            new=AsyncMock(return_value=sentinel),
        ) as mock_exec:
            result = await execute_workflow(request, ctx, AsyncMock(), principal)
        assert result == sentinel
        mock_exec.assert_awaited_once()
        assert mock_exec.call_args[1]["caller_org_id"] is None

        with patch(
            "shared.sdk_workflow_execution.execute_sdk_workflow",
            new=AsyncMock(
                side_effect=SdkWorkflowExecutionError(404, {"message": "nope"})
            ),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await execute_workflow(request, ctx, AsyncMock(), principal)
        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == {"message": "nope"}

    async def test_cancel_delegates_and_maps_errors(self):
        from src.routers.workflows import cancel_scheduled_execution

        principal = _admin()
        execution_id = uuid4()
        ctx = SimpleNamespace(user=principal, org_id=None)
        sentinel = {"execution_id": str(execution_id), "status": "Cancelled"}
        with patch(
            "shared.sdk_workflow_execution.cancel_scheduled_sdk_execution",
            new=AsyncMock(return_value=sentinel),
        ) as mock_cancel:
            result = await cancel_scheduled_execution(
                execution_id, ctx, AsyncMock(), principal
            )
        assert result == sentinel
        mock_cancel.assert_awaited_once()
        assert mock_cancel.call_args[1]["caller_org_id"] is None

        for status_code in (404, 403, 409):
            with patch(
                "shared.sdk_workflow_execution.cancel_scheduled_sdk_execution",
                new=AsyncMock(
                    side_effect=SdkWorkflowExecutionError(status_code, "err")
                ),
            ):
                with pytest.raises(HTTPException) as exc_info:
                    await cancel_scheduled_execution(
                        execution_id, ctx, AsyncMock(), principal
                    )
            assert exc_info.value.status_code == status_code

    async def test_scheduled_insert_is_shared_with_forms(self):
        """forms.py consumes the same canonical insert (no router import)."""
        import ast
        from pathlib import Path

        import src.routers.forms as forms_module

        tree = ast.parse(Path(forms_module.__file__).read_text())
        imports = [
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        assert not any(
            "src.routers.workflows" in (node.module or "")
            for node in imports
            if isinstance(node, ast.ImportFrom)
        )


def test_shared_service_has_no_transport_imports():
    """The shared service must stay callable without FastAPI/router imports."""
    import ast
    from pathlib import Path

    import shared.sdk_workflow_execution as service

    tree = ast.parse(Path(service.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module.split(".")[0])
    assert "fastapi" not in imported
    assert not any("routers" in (m or "") for m in imported)
