"""Review-fingerprint contracts for workflow permission conversion."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4
from dataclasses import replace
import hashlib

import pytest

from shared.models import (
    WorkflowConversionApplyPayload,
    WorkflowConversionCutoverPayload,
    WorkflowConversionSelection,
)
from src.jobs.platform.base import PlatformJobFailure
from src.models.contracts.workflow_permissions import WorkflowPermissionMode
from src.core.principal import UserPrincipal
from src.core.storage.contracts import StorageError
from src.services.authorization.context import AuthorizationContext
from src.services.authorization.enforce import Caller
from shared import workflow_conversions as conversion
from shared.workflow_conversion_analysis import SourceFile, summarize_source
from shared.runtime_modules import RuntimeModuleInventory


@pytest.mark.asyncio
async def test_persistent_parse_summary_is_reused_until_the_file_version_changes(
    db_session, monkeypatch
):
    from shared import workflow_conversion_analysis as analysis
    from unittest.mock import Mock

    parse = Mock(wraps=summarize_source)
    monkeypatch.setattr(analysis, "summarize_source", parse)
    source = (
        "from bifrost import integrations, tables\n\n"
        "class Helper:\n"
        "    def method(self, value):\n"
        "        return value\n\n"
        "def run():\n    return 1\n\n"
        "async def typed_sdk():\n"
        "    connection = await integrations.get('Contoso')\n"
        "    oauth = connection.oauth\n"
        "    await oauth.refresh()\n"
        "    return await tables.get('Contoso', 'order', scope='global')\n"
    )
    file = SourceFile(
        key=f"workflows/{uuid4()}.py",
        path="workflows/example.py",
        source=source,
        content_hash=hashlib.sha256(source.encode()).hexdigest(),
    )
    first = await conversion._summary(db_session, file)
    assert await conversion._summary(db_session, file) == first
    assert parse.call_count == 1
    changed = source.replace("return 1", "return 2")
    await conversion._summary(
        db_session,
        replace(
            file,
            source=changed,
            content_hash=hashlib.sha256(changed.encode()).hexdigest(),
        ),
    )
    assert parse.call_count == 2

    monkeypatch.setattr(conversion, "_sdk_permission_fingerprint", lambda: "b" * 64)
    await conversion._summary(db_session, file)
    assert parse.call_count == 3


def _workflow():
    return SimpleNamespace(
        id=uuid4(),
        is_active=True,
        path="workflows/example.py",
        function_name="run",
        access_level="authenticated",
        organization_id=None,
        solution_id=None,
        permission_mode="full",
        run_identity_id=None,
        updated_at=datetime(2026, 10, 18, tzinfo=UTC),
    )


@pytest.mark.parametrize(
    ("identity", "authority", "expected"),
    [
        (None, {"identity_is_active": None}, ["The workflow run identity is unavailable."]),
        ({"id": str(uuid4())}, {"identity_is_active": False}, ["The workflow run identity is inactive."]),
        ({"id": str(uuid4())}, {"identity_is_active": True}, []),
    ],
)
def test_current_identity_status_is_informational_only(
    identity, authority, expected
) -> None:
    assert conversion._identity_warnings(identity, authority) == expected


@pytest.mark.asyncio
async def test_target_solution_admission_changes_invalidate_the_review_inputs(db_session):
    from src.models.orm.solutions import Solution

    target = Solution(slug=f"contoso-{uuid4()}", name="Contoso", allow_inbound_access=True)
    db_session.add(target)
    await db_session.flush()
    workflow = _workflow()
    first = await conversion._policy_revision_snapshot(db_session, workflow)

    target.allow_inbound_access = False
    await db_session.flush()
    second = await conversion._policy_revision_snapshot(db_session, workflow)

    assert first["solutions"] != second["solutions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("solution_id", [None, UUID("00000000-0000-0000-0000-000000000011")])
async def test_runtime_namespace_import_remains_a_resolved_analysis_dependency(
    monkeypatch: pytest.MonkeyPatch, solution_id: UUID | None
) -> None:
    workflow = _workflow()
    workflow.solution_id = solution_id
    resolve = AsyncMock(return_value={"kind": "namespace", "path": "modules/contoso"})
    monkeypatch.setattr(conversion, "resolve_module_name", resolve)
    source = SourceFile("workflows/example.py", "workflows/example.py", "", "a" * 64)

    result = await conversion._resolve_import(
        source, "modules.contoso", 0, workflow=workflow, allow_outbound_access=False
    )

    assert result is not None
    assert result.kind == "namespace"
    assert result.path == "modules/contoso"
    assert result.source == ""
    assert len(result.content_hash) == 64
    scope = resolve.call_args.kwargs["scope"]
    assert scope.solution_id == (str(solution_id) if solution_id else None)
    assert scope.global_repo_access is False


class _Result:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalars(self):
        return iter(self.value)

    def all(self):
        return self.value


class _Database:
    def __init__(self, *, rows: list[object] | None = None, job=None):
        self.rows = list(rows or [])
        self.job = job
        self.added = []
        self.commit = AsyncMock()

    def add(self, value):
        self.added.append(value)

    async def execute(self, _query):
        assert self.rows, "unexpected database query"
        return _Result(self.rows.pop(0))

    async def get(self, _model, _id):
        return self.job


def _context():
    return SimpleNamespace(
        job_id=uuid4(),
        lease_token=uuid4(),
        requested_by_user_id=str(uuid4()),
        requested_by_email="admin@example.test",
        requested_by_name="Admin",
        checkpoint=None,
        save_checkpoint=AsyncMock(),
        file_compute=AsyncMock(),
        checkpoint_in_transaction=AsyncMock(),
        report=AsyncMock(),
    )


def _caller(*, is_platform_admin: bool) -> Caller:
    """Build a real authorization context for durable reauthorization gates."""
    user_id = uuid4()
    return Caller(
        UserPrincipal(
            user_id=user_id,
            email="admin@example.test",
            organization_id=None,
        ),
        AuthorizationContext(
            user_id=user_id,
            home_organization_id=None,
            base_role_id=uuid4(),
            is_external=False,
            base_permissions=frozenset({"*"}) if is_platform_admin else frozenset(),
        ),
    )


def _admin() -> Caller:
    return _caller(is_platform_admin=True)


def _patch_db_context(monkeypatch: pytest.MonkeyPatch, db: _Database) -> None:
    @asynccontextmanager
    async def context():
        yield db

    monkeypatch.setattr(conversion, "get_db_context", context)
    monkeypatch.setattr(
        conversion, "read_runtime_modules",
        AsyncMock(return_value=RuntimeModuleInventory(frozenset(), True)),
    )

    @asynccontextmanager
    async def no_deployment(_solution_id):
        yield

    monkeypatch.setattr(conversion, "solution_write_lock", no_deployment)


def test_review_fingerprint_changes_when_observed_operations_or_unknowns_change() -> (
    None
):
    """A previously reviewed selection cannot apply a changed proposal."""
    stable_workflow = _workflow()
    common = {
        "source_hash": "a" * 64,
        "dependencies": {"_repo/workflows/example.py": "b" * 64},
        "workflow": stable_workflow,
        "grants": [],
        "request": None,
        "authority": {"identity_id": str(uuid4())},
        "policies": {},
        "proposed_permissions": ["secrets.read"],
    }
    reviewed = conversion._fingerprint(
        **common,
        observed_operations=["configs.get"],
        unknowns=[],
    )
    changed_observation = conversion._fingerprint(
        **common,
        observed_operations=["configs.get", "configs.list"],
        unknowns=[],
    )
    changed_review_requirement = conversion._fingerprint(
        **common,
        observed_operations=["configs.get"],
        unknowns=["Resource policy must be reviewed"],
    )

    assert reviewed != changed_observation
    assert reviewed != changed_review_requirement
    assert reviewed != conversion._fingerprint(
        **{**common, "policies": {"tables": [("table-id", "new-revision")]}},
        observed_operations=["configs.get"],
        unknowns=[],
    )
    assert reviewed != conversion._fingerprint(
        **common,
        observed_operations=["configs.get"],
        unknowns=[],
        runtime_modules_hash="changed-worker-import-context",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("source,function_name,expected_status,has_warning", [
    ("def existing():\n    return 1\n", "absent", "blocked", False),
    (
        "from bifrost import organizations\n"
        "async def run():\n"
        "    record = await organizations.get('contoso')\n"
        "    return record.get('name')\n",
        "run", "ready", True,
    ),
])
async def test_report_distinguishes_missing_entrypoints_from_data_method_diagnostics(
    db_session, monkeypatch, source, function_name, expected_status, has_warning,
):
    from src.models.orm.workflows import Workflow

    workflow = Workflow(
        id=uuid4(), name="contoso_conversion", path="workflows/contoso.py",
        function_name=function_name, permission_mode="full", is_active=True,
    )
    db_session.add(workflow)
    await db_session.flush()
    monkeypatch.setattr(conversion, "_authority_snapshot", AsyncMock(return_value=(
        {"identity_is_active": True}, {"name": "Contoso identity", "shared": True},
    )))
    monkeypatch.setattr(conversion, "_policy_revision_snapshot", AsyncMock(return_value={}))
    report = await conversion._report_for_workflow(
        db_session, workflow,
        source=SourceFile(
            "workflows/contoso.py", "workflows/contoso.py", source,
            hashlib.sha256(source.encode()).hexdigest(),
        ),
        module_inventory=RuntimeModuleInventory(frozenset(), True),
    )
    assert report["status"] == expected_status
    assert bool(report["error"]) is (expected_status == "blocked")
    assert bool(report["warnings"]) is has_warning
    if has_warning:
        assert report["unknowns"] == []
        assert report["proposed_permissions"] == ["organizations.read"]


@pytest.mark.asyncio
async def test_apply_resumes_after_commit_without_replaying_the_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A persisted applied selection is the idempotency fence before checkpointing."""
    workflow_id = uuid4()
    fingerprint = "a" * 64
    workflow = SimpleNamespace(id=workflow_id, solution_id=None)
    report = SimpleNamespace(
        source_fingerprint=fingerprint,
        status="already_declared",
        review={"applied_selection_fingerprint": fingerprint},
    )
    db = _Database(rows=[workflow, report])
    _patch_db_context(monkeypatch, db)
    monkeypatch.setattr(
        conversion, "load_human_caller", AsyncMock(return_value=_admin())
    )
    report_for_workflow = AsyncMock()
    monkeypatch.setattr(conversion, "_report_for_workflow", report_for_workflow)
    context = _context()
    payload = WorkflowConversionApplyPayload(
        analysis_job_id=uuid4(),
        selections=[
            WorkflowConversionSelection(
                workflow_id=workflow_id, source_fingerprint=fingerprint
            )
        ],
    )

    result = await conversion.run_apply(context, payload)

    assert result == {"completed": [str(workflow_id)]}
    report_for_workflow.assert_not_awaited()


def test_review_binds_entry_metadata_without_invalidating_on_routine_usage_timestamp():
    workflow = _workflow()
    inputs = {
        "source_hash": "a" * 64,
        "dependencies": {},
        "workflow": workflow,
        "grants": [],
        "request": None,
        "authority": {},
        "policies": {},
        "proposed_permissions": [],
        "observed_operations": [],
        "unknowns": [],
    }
    reviewed = conversion._fingerprint(**inputs)
    workflow.updated_at = datetime(2026, 10, 19, tzinfo=UTC)
    assert conversion._fingerprint(**inputs) == reviewed
    workflow.function_name = "different_entry"
    assert conversion._fingerprint(**inputs) != reviewed


@pytest.mark.asyncio
async def test_apply_requires_solution_review_acknowledgement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_id = uuid4()
    fingerprint = "b" * 64
    workflow = SimpleNamespace(id=workflow_id, solution_id=uuid4())
    report = SimpleNamespace(
        source_fingerprint=fingerprint, review=None, status="needs_review"
    )
    db = _Database(rows=[workflow, report, None])
    _patch_db_context(monkeypatch, db)
    monkeypatch.setattr(
        conversion, "load_human_caller", AsyncMock(return_value=_admin())
    )
    monkeypatch.setattr(
        conversion,
        "_report_for_workflow",
        AsyncMock(
            return_value={
                "source_fingerprint": fingerprint,
                "unknowns": [],
                "identity": None,
            }
        ),
    )
    payload = WorkflowConversionApplyPayload(
        analysis_job_id=uuid4(),
        selections=[
            WorkflowConversionSelection(
                workflow_id=workflow_id, source_fingerprint=fingerprint
            )
        ],
        acknowledged_solution_requests=False,
    )

    with pytest.raises(
        PlatformJobFailure, match="reviewed permission declaration"
    ) as failure:
        await conversion.run_apply(_context(), payload)

    assert failure.value.code == "solution_consent_required"


@pytest.mark.asyncio
async def test_changed_solution_declaration_refuses_the_previous_review(monkeypatch):
    workflow_id = uuid4()
    workflow = SimpleNamespace(id=workflow_id, solution_id=uuid4())
    report = SimpleNamespace(source_fingerprint="a" * 64, review=None, status="ready")
    db = _Database(rows=[workflow, report])
    _patch_db_context(monkeypatch, db)
    monkeypatch.setattr(conversion, "load_human_caller", AsyncMock(return_value=_admin()))

    monkeypatch.setattr(conversion, "_report_for_workflow", AsyncMock(return_value={
        "source_fingerprint": "b" * 64,
    }))
    mark_stale = AsyncMock()
    monkeypatch.setattr(conversion, "_mark_stale", mark_stale)
    payload = WorkflowConversionApplyPayload(
        analysis_job_id=uuid4(),
        selections=[WorkflowConversionSelection(workflow_id=workflow_id, source_fingerprint="a" * 64)],
        acknowledged_solution_requests=True,
    )
    with pytest.raises(PlatformJobFailure) as refusal:
        await conversion.run_apply(_context(), payload)
    assert refusal.value.code == "stale_report"
    mark_stale.assert_awaited_once()


def test_review_fingerprint_binds_the_exact_declared_permissions():
    request = SimpleNamespace(
        status="pending", requested_mode="restricted", request_digest="a" * 64,
        approved_digest=None, requested_grants=[{"permission": "roles.readwrite"}],
    )
    inputs = dict(
        source_hash="source", dependencies={}, workflow=_workflow(), grants=[],
        request=request, authority={}, policies={}, proposed_permissions=["roles.read"],
        observed_operations=[], unknowns=[],
    )
    before = conversion._fingerprint(**inputs)
    request.requested_grants = [{"permission": "secrets.read"}]
    assert conversion._fingerprint(**inputs) != before


@pytest.mark.asyncio
async def test_apply_refuses_after_requester_loses_platform_administration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_db_context(monkeypatch, _Database())
    monkeypatch.setattr(
        conversion,
        "load_human_caller",
        AsyncMock(return_value=_caller(is_platform_admin=False)),
    )
    payload = WorkflowConversionApplyPayload(
        analysis_job_id=uuid4(),
        selections=[
            WorkflowConversionSelection(
                workflow_id=uuid4(), source_fingerprint="c" * 64
            )
        ],
    )

    with pytest.raises(PlatformJobFailure, match="Platform administrator") as failure:
        await conversion.run_apply(_context(), payload)

    assert failure.value.code == "authorization_changed"


@pytest.mark.asyncio
async def test_cutover_rejects_a_report_that_became_stale_after_analysis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_id = uuid4()
    analysis_id = uuid4()
    analysis = SimpleNamespace(
        id=analysis_id,
        job_type=conversion.ANALYZE_JOB_TYPE,
        payload={"platform_cutover": True},
        status="succeeded",
    )
    workflow = _workflow()
    workflow.id = workflow_id
    report = SimpleNamespace(
        workflow_id=workflow_id, source_fingerprint="old" * 22, report={}
    )
    db = _Database(
        rows=[[workflow_id], [workflow_id], [workflow], [report]], job=analysis
    )
    _patch_db_context(monkeypatch, db)
    monkeypatch.setattr(conversion, "_fenced_job", AsyncMock())
    monkeypatch.setattr(
        conversion, "load_human_caller", AsyncMock(return_value=_admin())
    )
    monkeypatch.setattr(
        conversion,
        "_report_for_workflow",
        AsyncMock(return_value={"source_fingerprint": "new" * 22}),
    )
    payload = WorkflowConversionCutoverPayload(
        analysis_job_id=analysis_id,
        acknowledged_remaining_exceptions=True,
    )

    with pytest.raises(PlatformJobFailure, match="changed") as failure:
        await conversion.run_cutover(_context(), payload)

    assert failure.value.code == "stale_report"
    assert report.status == "stale"
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "acknowledged,inventory_changed,revoked,cancelled", [
        (False, False, False, False), (True, False, False, False),
        (True, True, False, False), (True, False, True, False), (True, False, False, True),
    ]
)
async def test_cutover_accepts_only_persisted_review_of_unchanged_unknowns(
    monkeypatch, acknowledged, inventory_changed, revoked, cancelled
):
    workflow_id = uuid4()
    analysis = SimpleNamespace(
        id=uuid4(),
        job_type=conversion.ANALYZE_JOB_TYPE,
        status="succeeded",
        payload={"platform_cutover": True},
    )
    workflow = _workflow()
    workflow.id = workflow_id
    report = SimpleNamespace(
        workflow_id=workflow_id,
        source_fingerprint="a" * 64,
        review={"acknowledged_unknowns": acknowledged},
    )
    db = _Database(
        rows=[
            [workflow_id],
            [workflow_id],
            [workflow],
            [report],
            None,
            [
                conversion._workflow_review_state(workflow),
                *([(uuid4(),)] if inventory_changed else []),
            ],
            None,
        ],
        job=analysis,
    )
    _patch_db_context(monkeypatch, db)
    monkeypatch.setattr(
        conversion, "load_human_caller", AsyncMock(side_effect=[_admin(), _caller(is_platform_admin=False) if revoked else _admin()])
    )
    monkeypatch.setattr(
        conversion,
        "_report_for_workflow",
        AsyncMock(
            return_value={
                "source_fingerprint": "a" * 64,
                "unknowns": ["Dynamic call needs review"],
            }
        ),
    )
    monkeypatch.setattr(
        conversion,
        "effective_workflow_permission_mode",
        AsyncMock(return_value=WorkflowPermissionMode.RESTRICTED),
    )
    from src.jobs.platform.base import PlatformJobCancelled
    fenced = AsyncMock(side_effect=PlatformJobCancelled if cancelled else None)
    audit = AsyncMock()
    monkeypatch.setattr(conversion, "_fenced_job", fenced)
    monkeypatch.setattr(conversion, "emit_audit", audit)
    context = _context()
    payload = WorkflowConversionCutoverPayload(
        analysis_job_id=analysis.id,
        acknowledged_remaining_exceptions=True,
    )

    if cancelled:
        with pytest.raises(PlatformJobCancelled):
            await conversion.run_cutover(context, payload)
        audit.assert_not_awaited()
        db.commit.assert_not_awaited()
    elif not acknowledged:
        with pytest.raises(PlatformJobFailure) as failure:
            await conversion.run_cutover(context, payload)
        assert failure.value.code == "cutover_unresolved"
        db.commit.assert_not_awaited()
    elif revoked:
        with pytest.raises(PlatformJobFailure) as failure:
            await conversion.run_cutover(context, payload)
        assert failure.value.code == "authorization_changed"
        audit.assert_not_awaited()
        db.commit.assert_not_awaited()
    elif inventory_changed:
        with pytest.raises(PlatformJobFailure) as failure:
            await conversion.run_cutover(context, payload)
        assert failure.value.code == "cutover_inventory_changed"
        db.commit.assert_not_awaited()
    else:
        assert await conversion.run_cutover(context, payload) == {
            "default_mode": "restricted"
        }
        assert db.added[0].value_json == {"mode": "restricted"}
        fenced.assert_awaited_once_with(db, context)
        audit.assert_awaited_once()
        db.commit.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("confirmed", [False, True])
async def test_report_distinguishes_attempted_route_candidates_from_confirmed_checks(
    db_session, monkeypatch, confirmed,
):
    from datetime import date
    from src.models.orm.audit import AuditLog
    from src.models.orm.workflow_operation_usage import WorkflowOperationUsage
    from src.models.orm.workflows import Workflow

    workflow = Workflow(
        id=uuid4(), name="conversion-evidence", path="workflows/evidence.py",
        function_name="run", permission_mode="full", is_active=True,
    )
    db_session.add(workflow)
    await db_session.flush()
    db_session.add(WorkflowOperationUsage(
        workflow_id=workflow.id, operation_key="POST /api/sdk/config/get",
        day=date.today(), count=1,
    ))
    if confirmed:
        db_session.add(AuditLog(
            action="access.check", outcome="success",
            details={
                "workflow_id": str(workflow.id), "enforced": True,
                "trace": {"steps": [{
                    "key": "permission", "status": "passed",
                    "facts": {"permission": "configs.read"},
                }]},
            },
        ))
    await db_session.flush()
    monkeypatch.setattr(conversion, "_authority_snapshot", AsyncMock(return_value=(
        {"identity_is_active": True}, {"name": "Limited identity", "shared": False},
    )))
    monkeypatch.setattr(conversion, "_policy_revision_snapshot", AsyncMock(return_value={}))
    source = "from bifrost import workflow\n@workflow()\nasync def run():\n    return None\n"
    report = await conversion._report_for_workflow(
        db_session, workflow,
        source=SourceFile(
            workflow.path, workflow.path, source,
            hashlib.sha256(source.encode()).hexdigest(),
        ),
        module_inventory=RuntimeModuleInventory(frozenset(), True),
    )
    assert report["source_permissions"] == []
    assert report["observed_operations"] == ["POST /api/sdk/config/get"]
    assert report["proposed_permissions"] == ["configs.read", "secrets.read"]
    assert report["observed_permissions"] == (["configs.read"] if confirmed else [])


@pytest.mark.parametrize("kind,missing", [
    ("not_found", True),
    ("namespace_not_found", False),
    ("permission_denied", False),
    ("unavailable", False),
    ("backend_error", False),
])
def test_storage_failure_classification_preserves_real_errors(kind, missing):
    assert conversion._is_missing_source_error(StorageError(kind, provider_code="fixture")) is missing


async def test_analysis_records_missing_source_and_continues_to_the_next_workflow(monkeypatch):
    missing, available = _workflow(), _workflow()
    missing.created_at = available.created_at = datetime(2026, 10, 18, tzinfo=UTC)
    batch = Mock()
    batch.scalars.return_value = [missing.id, available.id]
    empty = Mock()
    empty.scalars.return_value = []
    no_report = Mock()
    no_report.scalar_one_or_none.return_value = None
    db = SimpleNamespace(
        execute=AsyncMock(side_effect=[batch, no_report, no_report, empty]),
        get=AsyncMock(side_effect=[missing, missing, available, available]),
        add=Mock(), commit=AsyncMock(),
    )

    @asynccontextmanager
    async def database():
        yield db

    monkeypatch.setattr(conversion, "get_db_context", database)
    monkeypatch.setattr(conversion, "read_runtime_modules", AsyncMock())
    monkeypatch.setattr(conversion, "_require_current_conversion_admin", AsyncMock())
    monkeypatch.setattr(conversion, "_fenced_job", AsyncMock())
    monkeypatch.setattr(conversion, "_source_for_workflow", AsyncMock(side_effect=[
        StorageError("not_found", provider_code="NoSuchKey"), object(),
    ]))
    monkeypatch.setattr(conversion, "_prepare_source_graph", AsyncMock(return_value=SimpleNamespace(
        allow_outbound_access=True, summaries={}, sources={}, analysis={"dependencies": {}})))
    monkeypatch.setattr(conversion, "_blocked_report_for_source", AsyncMock(return_value={
        "source_fingerprint": "a" * 64, "status": "blocked",
    }))
    monkeypatch.setattr(conversion, "_report_for_workflow", AsyncMock(return_value={
        "source_fingerprint": "b" * 64, "status": "ready",
    }))
    context = SimpleNamespace(
        job_id=uuid4(), checkpoint={"total": 2, "completed": 0},
        save_checkpoint=AsyncMock(), report=AsyncMock(), file_compute=AsyncMock(), checkpoint_in_transaction=AsyncMock(),
    )
    payload = SimpleNamespace(
        workflow_ids=[missing.id, available.id], scope="all", platform_cutover=False,
    )

    result = await conversion.run_analysis(context, payload)

    assert result["completed"] == 2
    assert [(call.args[0].workflow_id, call.args[0].status) for call in db.add.call_args_list] == [
        (missing.id, "blocked"), (available.id, "ready"),
    ]


def test_unknown_exception_named_like_a_missing_key_is_not_storage_evidence():
    class NoSuchKey(Exception):
        pass

    assert not conversion._is_missing_source_error(NoSuchKey())


@pytest.mark.asyncio
async def test_conversion_owner_fence_precedes_job_lock(monkeypatch):
    from src.jobs.platform.base import PlatformJobCancelled
    db = SimpleNamespace(execute=AsyncMock())
    owner = AsyncMock(return_value=False)
    monkeypatch.setattr("src.worker.remote.fencing.fence_remote_owner", owner)
    with pytest.raises(PlatformJobCancelled):
        await conversion._fenced_job(db, _context())
    owner.assert_awaited_once_with(db)
    db.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_source_summary_parser_runs_off_the_api_event_loop(db_session, monkeypatch):
    import threading
    from shared import workflow_conversion_analysis as analysis
    event_loop_thread = threading.get_ident()
    observed_threads = []
    def parse(source):
        observed_threads.append(threading.get_ident())
        return summarize_source(source)
    monkeypatch.setattr(analysis, "summarize_source", parse)
    source = SourceFile(f"workflows/{uuid4()}.py", "run.py", "def run(): return 1", "f" * 64)
    await conversion._summary(db_session, source)
    assert observed_threads and observed_threads[0] != event_loop_thread
