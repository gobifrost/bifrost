"""Focused coverage for the shared table document write service.

Pins the extracted HTTP mutation orchestration: attribution privilege,
pre/post-image policy checks, replace-versus-merge semantics, transport-
neutral error mapping (422/403/409 details), commit-before-publish
ordering, atomic batch denial, duplicate IDs, and batch delete ordering.
Also covers thin HTTP adapter delegation + error mapping.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError

import shared.table_document_writes as writes
from shared import table_documents
from shared.table_batch_writes import (
    BatchWriteResult,
    BatchPolicyDenied,
    ConcurrentBatchWrite,
    DuplicateBatchIds,
)
from src.core.principal import UserPrincipal
from src.models.orm.tables import Document, Table
from src.models.contracts.policies import TablePolicies
from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID, USER_BASE_PERMISSIONS, USER_ROLE_ID
from src.models.contracts.workflow_permissions import WorkflowPermissionMode
from src.services.authorization.context import AuthorizationContext
from src.services.authorization.enforce import Caller
from src.services.authorization.explain import Powers, RunUser
from src.services.authorization.runtime import RuntimeAuthority
from tests.helpers.authorization import platform_admin_grant


def _user(**kwargs) -> UserPrincipal:
    base = {
        "user_id": uuid4(),
        "email": "writer@example.com",
        "organization_id": uuid4(),
    }
    base.update(kwargs)
    if base.get("is_superuser") and "role_ids" not in kwargs:
        base["role_ids"] = [PLATFORM_ADMIN_ROLE_ID]
    return UserPrincipal(**base)


def _role_context(user: UserPrincipal) -> AuthorizationContext:
    return AuthorizationContext(
        user_id=user.user_id, home_organization_id=user.organization_id,
        base_role_id=USER_ROLE_ID, base_permissions=USER_BASE_PERMISSIONS,
        is_external=False,
        role_grants=(platform_admin_grant(),) if PLATFORM_ADMIN_ROLE_ID in user.role_ids else (),
    )


@pytest.fixture(autouse=True)
def _current_role_context(monkeypatch):
    async def caller_for(_db, user):
        context = _role_context(user) if user.runtime_authority is None else user.runtime_authority.run_user.ctx
        return Caller(user, context)
    monkeypatch.setattr("src.services.authorization.enforce.load_caller", caller_for)
    async def project(_db, user, _organization_id):
        return user
    monkeypatch.setattr(writes, "policy_principal_at_target", project)


def _engine_user() -> UserPrincipal:
    user = _user(organization_id=None)
    context = _role_context(user)
    user.runtime_authority = RuntimeAuthority(
        kind="workflow_execution", credential_id=uuid4(),
        run_user=RunUser(user.user_id, context, None, True),
        powers=Powers(WorkflowPermissionMode.FULL, ()),
        acting_user_id=user.user_id, organization_id=None, workflow_id=uuid4(),
        started_by_user_id=user.user_id, root_execution_id=uuid4(),
    )
    return user


def _table() -> Table:
    return Table(
        id=uuid4(),
        name="svc_writes",
        organization_id=uuid4(),
        created_by="test@example.com",
    )


def _doc(table: Table, doc_id: str = "doc-1", data: dict | None = None) -> Document:
    now = datetime.now(timezone.utc)
    return Document(
        id=doc_id,
        table_id=table.id,
        data=data if data is not None else {"status": "active"},
        created_by="writer",
        updated_by="writer",
        created_at=now,
        updated_at=now,
    )


class _FakeDb:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def commit(self) -> None:
        self.calls.append("commit")

    async def rollback(self) -> None:
        self.calls.append("rollback")


# --- attribution ---


@pytest.mark.asyncio
async def test_resolve_attribution_defaults_to_caller():
    user = _user()
    assert await writes.resolve_attribution(user, None, None, db=_FakeDb(), organization_id=user.organization_id) == (
        str(user.user_id), str(user.user_id),
    )


@pytest.mark.asyncio
async def test_resolve_attribution_created_by_mirrors_updated_by():
    user = _user(is_superuser=True)
    assert await writes.resolve_attribution(user, "someone", None, db=_FakeDb(), organization_id=user.organization_id) == (
        "someone", "someone",
    )


@pytest.mark.asyncio
async def test_resolve_attribution_override_forbidden_for_unprivileged_role_even_with_admin_flag():
    user = _user(is_superuser=True, role_ids=[])
    with pytest.raises(writes.TableWriteForbidden) as exc_info:
        await writes.resolve_attribution(user, None, "forged", db=_FakeDb(), organization_id=user.organization_id)
    assert exc_info.value.status_code == 403


@pytest.mark.asyncio
async def test_full_workflow_attribution_power_does_not_widen_reach():
    user = _engine_user()
    assert await writes.resolve_attribution(user, "creator", "updater", db=_FakeDb(), organization_id=None) == (
        "creator", "updater",
    )
    with pytest.raises(writes.TableWriteForbidden):
        await writes.resolve_attribution(user, "creator", None, db=_FakeDb(), organization_id=uuid4())


# --- single insert ---


@pytest.mark.asyncio
async def test_insert_commits_before_single_publish(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    doc = _doc(table)
    events: list[tuple] = []

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get(self, doc_id):
            return None

        async def insert(self, *args, **kwargs):
            return doc

    async def fake_check(*args, **kwargs):
        return None

    async def fake_publish(*, table_id, action, old_row, new_row):
        events.append((db.calls[:], action, old_row, new_row))

    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)
    monkeypatch.setattr(writes, "_check_action", fake_check)
    monkeypatch.setattr(writes, "publish_document_change", fake_publish)

    result = await writes.insert_table_document(
        db, table, user, doc_id=None, data={"a": 1},
        created_by=None, updated_by=None,
    )

    assert result is doc
    assert db.calls == ["commit"]
    assert len(events) == 1
    calls_before_publish, action, old_row, new_row = events[0]
    assert calls_before_publish == ["commit"]
    assert action == "insert"
    assert old_row is None
    assert new_row["id"] == "doc-1"


@pytest.mark.asyncio
async def test_insert_legacy_upsert_merges_and_publishes_update(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    existing = _doc(table, data={"keep": 1, "over": "old"})
    updated = _doc(table, data={"keep": 1, "over": "new"})
    seen = {}

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get_for_update(self, doc_id):
            assert doc_id == "doc-1"
            return existing

        async def update(self, doc_id, data, *, updated_by=None, write_time):
            seen["data"] = data
            seen["updated_by"] = updated_by
            updated.updated_at = write_time
            return updated

        async def insert(self, *args, **kwargs):
            raise AssertionError("insert must not run on the upsert branch")

    async def fake_require(table_arg, old_row, new_row, user_arg, *, db):
        seen["old"] = old_row
        seen["new"] = new_row

    async def fake_check(*args, **kwargs):
        raise AssertionError("create check must not run on the upsert branch")

    published = {}
    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)
    monkeypatch.setattr(writes, "require_update_policy", fake_require)
    monkeypatch.setattr(writes, "_check_action", fake_check)
    monkeypatch.setattr(
        writes, "publish_document_change", AsyncMock(side_effect=_capture(published))
    )

    result = await writes.insert_table_document(
        db, table, user, doc_id="doc-1", data={"over": "new"},
        created_by=None, updated_by=None, upsert=True,
    )

    assert result is updated
    # Merge semantics: untouched keys survive in the post-image.
    assert seen["new"]["keep"] == 1
    assert seen["new"]["over"] == "new"
    assert seen["old"]["over"] == "old"
    assert published["action"] == "update"
    assert published["old_row"]["over"] == "old"
    assert published["new_row"]["updated_at"] == seen["new"]["updated_at"]


def _capture(store: dict):
    async def _inner(*, table_id, action, old_row, new_row):
        store.update(
            {"table_id": table_id, "action": action, "old_row": old_row, "new_row": new_row}
        )

    return _inner


@pytest.mark.asyncio
async def test_upsert_replaces_data_on_conflict(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    existing = _doc(table, data={"keep": 1, "over": "old"})
    replaced = _doc(table, data={"over": "new"})
    seen = {}

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get(self, doc_id):
            return existing

        async def upsert(self, doc_id, data, *, created_by, updated_by, write_time):
            seen["data"] = data
            replaced.updated_at = write_time
            return replaced, False

    async def fake_require(table_arg, old_row, new_row, user_arg, *, db):
        seen["new"] = new_row

    checks = []

    async def fake_check(action, *args, **kwargs):
        checks.append(action)

    published = {}
    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)
    monkeypatch.setattr(writes, "require_update_policy", fake_require)
    monkeypatch.setattr(writes, "_check_action", fake_check)
    monkeypatch.setattr(
        writes, "publish_document_change", AsyncMock(side_effect=_capture(published))
    )

    doc = await writes.upsert_table_document(
        db, table, user, doc_id="doc-1", data={"over": "new"},
        created_by=None, updated_by=None,
    )

    assert doc is replaced
    # Replace semantics: old keys are gone from the post-image.
    assert seen["new"] == {
        **{"over": "new"},
        "id": "doc-1",
        "table_id": seen["new"]["table_id"],
        "created_by": seen["new"]["created_by"],
        "created_at": seen["new"]["created_at"],
        "updated_by": seen["new"]["updated_by"],
        "updated_at": seen["new"]["updated_at"],
    }
    assert "keep" not in seen["new"]
    assert checks == ["create"]
    assert published["action"] == "update"
    assert published["old_row"]["over"] == "old"
    assert published["new_row"]["updated_at"] == seen["new"]["updated_at"]


@pytest.mark.asyncio
async def test_upsert_insert_path_publishes_insert_with_null_old(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    created = _doc(table)

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get(self, doc_id):
            return None

        async def upsert(self, doc_id, data, *, created_by, updated_by, write_time):
            created.created_at = write_time
            created.updated_at = write_time
            return created, True

    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)
    check_action = AsyncMock()
    monkeypatch.setattr(writes, "_check_action", check_action)
    published = {}
    monkeypatch.setattr(
        writes, "publish_document_change", AsyncMock(side_effect=_capture(published))
    )

    doc = await writes.upsert_table_document(
        db, table, user, doc_id="doc-1", data={"a": 1},
        created_by=None, updated_by=None,
    )

    assert doc is created
    assert published["action"] == "insert"
    assert published["old_row"] is None
    check_action.assert_awaited_once()
    candidate_row = check_action.await_args.args[2]
    assert published["new_row"]["created_at"] == candidate_row["created_at"]
    assert published["new_row"]["updated_at"] == candidate_row["updated_at"]


@pytest.mark.asyncio
async def test_update_missing_document_404s(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get_for_update(self, doc_id):
            return None

    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)

    with pytest.raises(writes.TableWriteNotFound) as exc_info:
        await writes.update_table_document(
            db, table, user, doc_id="missing", data={"a": 1}, updated_by=None
        )
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy_upsert", [False, True], ids=["partial", "legacy-upsert"])
@pytest.mark.parametrize("deny_post_image", [False, True], ids=["deny-pre", "deny-post"])
async def test_update_policy_deny_audits_commits_and_403s(monkeypatch, legacy_upsert, deny_post_image):
    table = _table()
    user = _user()
    db = _FakeDb()
    existing = _doc(table)

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get_for_update(self, doc_id):
            return existing

        async def update(self, *args, **kwargs):
            raise AssertionError("denied update must not write")

    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)
    monkeypatch.setattr(
        writes, "load_resolved_table_policies", AsyncMock(return_value=TablePolicies())
    )
    monkeypatch.setattr(writes, "preresolve_for_policies", AsyncMock())
    evaluated = []

    def evaluate(action, policies, row, user):
        evaluated.append(dict(row))
        return deny_post_image and "a" not in row

    monkeypatch.setattr(writes, "evaluate_action", evaluate)
    emit = AsyncMock()
    monkeypatch.setattr(writes, "emit_table_policy_deny", emit)
    publish = AsyncMock()
    monkeypatch.setattr(writes, "publish_document_change", publish)

    with pytest.raises(writes.TableWriteForbidden) as exc_info:
        if legacy_upsert:
            await writes.insert_table_document(
                db, table, user, doc_id="doc-1", data={"a": 1},
                created_by=None, updated_by=None, upsert=True,
            )
        else:
            await writes.update_table_document(
                db, table, user, doc_id="doc-1", data={"a": 1}, updated_by=None
            )

    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == "Access denied"
    emit.assert_awaited_once()
    assert db.calls == ["commit"]
    publish.assert_not_awaited()
    assert len(evaluated) == (2 if deny_post_image else 1)
    assert existing.data == {"status": "active"}


@pytest.mark.asyncio
async def test_delete_missing_document_404s(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get(self, doc_id):
            return None

    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)

    with pytest.raises(writes.TableWriteNotFound) as exc_info:
        await writes.delete_table_document(db, table, user, doc_id="missing")
    assert exc_info.value.status_code == 404


@pytest.mark.asyncio
async def test_delete_publishes_delete_after_commit(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    existing = _doc(table)
    events: list[tuple] = []

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get(self, doc_id):
            return existing

        async def delete(self, doc_id):
            return True

    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)
    monkeypatch.setattr(writes, "_check_action", AsyncMock())

    async def fake_publish(*, table_id, action, old_row, new_row):
        events.append((db.calls[:], action, old_row, new_row))

    monkeypatch.setattr(writes, "publish_document_change", fake_publish)

    assert await writes.delete_table_document(db, table, user, doc_id="doc-1") is True
    assert db.calls == ["commit"]
    calls_before_publish, action, old_row, new_row = events[0]
    assert calls_before_publish == ["commit"]
    assert action == "delete"
    assert old_row["id"] == "doc-1"
    assert new_row is None


# --- batch writes ---


@pytest.mark.asyncio
async def test_batch_duplicate_ids_422_without_commit(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    monkeypatch.setattr(
        writes, "load_resolved_table_policies", AsyncMock(return_value=TablePolicies())
    )
    monkeypatch.setattr(writes, "preresolve_for_policies", AsyncMock())

    async def fake_write(*args, **kwargs):
        raise DuplicateBatchIds(["dup"])

    monkeypatch.setattr(writes, "write_table_batch", fake_write)

    with pytest.raises(writes.TableWriteUnprocessable) as exc_info:
        await writes.batch_write_table_documents(
            db, table, user,
            items=[writes.BatchDocumentInput(id="dup", data={}),
                   writes.BatchDocumentInput(id="dup", data={})],
            mode="insert",
        )
    assert exc_info.value.status_code == 422
    assert exc_info.value.detail == {"duplicate_ids": ["dup"]}
    assert db.calls == []


@pytest.mark.asyncio
async def test_batch_policy_denial_atomic_403_without_commit_or_publish(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    monkeypatch.setattr(
        writes, "load_resolved_table_policies", AsyncMock(return_value=TablePolicies())
    )
    monkeypatch.setattr(writes, "preresolve_for_policies", AsyncMock())

    async def fake_write(*args, **kwargs):
        raise BatchPolicyDenied([1])

    monkeypatch.setattr(writes, "write_table_batch", fake_write)
    publish = AsyncMock()
    monkeypatch.setattr(writes, "publish_table_invalidated", publish)

    with pytest.raises(writes.TableWriteForbidden) as exc_info:
        await writes.batch_write_table_documents(
            db, table, user,
            items=[writes.BatchDocumentInput(id="a", data={}),
                   writes.BatchDocumentInput(id="b", data={})],
            mode="insert",
        )
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == {"denied_row_indices": [1]}
    assert db.calls == []
    publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_batch_concurrent_conflict_rolls_back_and_409s(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    monkeypatch.setattr(
        writes, "load_resolved_table_policies", AsyncMock(return_value=TablePolicies())
    )
    monkeypatch.setattr(writes, "preresolve_for_policies", AsyncMock())

    async def fake_write(*args, **kwargs):
        raise ConcurrentBatchWrite("lost race")

    monkeypatch.setattr(writes, "write_table_batch", fake_write)

    with pytest.raises(writes.TableWriteConflict) as exc_info:
        await writes.batch_write_table_documents(
            db, table, user,
            items=[writes.BatchDocumentInput(id="a", data={})],
            mode="replace_upsert",
        )
    assert exc_info.value.status_code == 409
    assert "retry" in str(exc_info.value.detail)
    assert db.calls == ["rollback"]


@pytest.mark.asyncio
async def test_batch_commits_before_invalidate_and_preserves_order(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    alpha = _doc(table, "alpha")
    beta = _doc(table, "beta")
    events: list[list[str]] = []
    seen = {}

    monkeypatch.setattr(
        writes, "load_resolved_table_policies", AsyncMock(return_value=TablePolicies())
    )
    monkeypatch.setattr(writes, "preresolve_for_policies", AsyncMock())

    async def fake_write(session, tbl, rows, *, mode, policies, user):
        seen["mode"] = mode
        seen["ids"] = [row.id for row in rows]
        return BatchWriteResult(
            documents_by_index={0: alpha, 1: beta},
            previous_rows_by_index={},
            insert_conflicts=[],
        )

    async def fake_publish(table_id):
        events.append(db.calls[:])
        assert table_id == str(table.id)

    monkeypatch.setattr(writes, "write_table_batch", fake_write)
    monkeypatch.setattr(writes, "publish_table_invalidated", fake_publish)

    outcome = await writes.batch_write_table_documents(
        db, table, user,
        items=[writes.BatchDocumentInput(id="alpha", data={"v": 1}),
               writes.BatchDocumentInput(id="beta", data={"v": 2})],
        mode="insert",
    )

    assert [d.id for d in outcome.ordered_documents] == ["alpha", "beta"]
    assert outcome.inserted == 2
    assert seen["mode"] == "insert"
    assert seen["ids"] == ["alpha", "beta"]
    assert db.calls == ["commit"]
    assert events == [["commit"]]


@pytest.mark.asyncio
async def test_batch_privilege_override_denies_whole_batch(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    monkeypatch.setattr(
        writes, "load_resolved_table_policies", AsyncMock(return_value=TablePolicies())
    )
    monkeypatch.setattr(writes, "preresolve_for_policies", AsyncMock())
    called = False

    async def fake_write(*args, **kwargs):
        nonlocal called
        called = True

    monkeypatch.setattr(writes, "write_table_batch", fake_write)

    with pytest.raises(writes.TableWriteForbidden) as exc_info:
        await writes.batch_write_table_documents(
            db, table, user,
            items=[writes.BatchDocumentInput(id="a", data={}, created_by="forged")],
            mode="insert",
        )
    assert exc_info.value.status_code == 403
    assert called is False
    assert db.calls == []


# --- batch delete ---


@pytest.mark.asyncio
async def test_batch_delete_skips_missing_and_returns_input_order(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    now = datetime.now(timezone.utc)
    docs = {
        "alpha": _doc(table, "alpha"),
        "beta": _doc(table, "beta"),
    }
    docs["alpha"].created_at = now
    events: list[list[str]] = []

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get(self, doc_id):
            return docs.get(doc_id)

        async def delete(self, doc_id):
            return doc_id in docs

    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)
    monkeypatch.setattr(
        writes, "load_resolved_table_policies", AsyncMock(return_value=TablePolicies())
    )
    monkeypatch.setattr(writes, "preresolve_for_policies", AsyncMock())
    monkeypatch.setattr(writes, "evaluate_action", lambda *args: True)

    async def fake_publish(table_id):
        events.append(db.calls[:])

    monkeypatch.setattr(writes, "publish_table_invalidated", fake_publish)

    outcome = await writes.batch_delete_table_documents(
        db, table, user, ids=["beta", "missing", "alpha"]
    )

    assert outcome.deleted == 2
    assert outcome.deleted_ids == ["beta", "alpha"]
    assert db.calls == ["commit"]
    assert events == [["commit"]]


@pytest.mark.asyncio
async def test_batch_delete_denied_aborts_without_writes(monkeypatch):
    table = _table()
    user = _user()
    db = _FakeDb()
    docs = {"alpha": _doc(table, "alpha"), "beta": _doc(table, "beta")}

    class FakeRepo:
        def __init__(self, *args, **kwargs):
            pass

        async def get(self, doc_id):
            return docs.get(doc_id)

        async def delete(self, doc_id):
            raise AssertionError("denied batch must not delete")

    monkeypatch.setattr(writes, "DocumentRepository", FakeRepo)
    monkeypatch.setattr(
        writes, "load_resolved_table_policies", AsyncMock(return_value=TablePolicies())
    )
    monkeypatch.setattr(writes, "preresolve_for_policies", AsyncMock())
    monkeypatch.setattr(
        writes, "evaluate_action", lambda action, policies, row, u: row["id"] != "beta"
    )
    publish = AsyncMock()
    monkeypatch.setattr(writes, "publish_table_invalidated", publish)

    with pytest.raises(writes.TableWriteForbidden) as exc_info:
        await writes.batch_delete_table_documents(
            db, table, user, ids=["alpha", "beta"]
        )
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == {"denied_row_indices": [1]}
    assert db.calls == []
    publish.assert_not_awaited()


# --- thin HTTP adapter parity ---


@pytest.mark.asyncio
async def test_router_insert_delegates_and_maps_document(monkeypatch):
    import src.routers.tables as router
    from src.models.contracts.tables import DocumentCreate

    table = SimpleNamespace(id=uuid4(), name="t")
    db = _FakeDb()
    user = _user()
    ctx = SimpleNamespace(db=db, user=user)
    doc = _doc(Table(id=table.id, name="t", organization_id=None), "doc-1")
    seen = {}

    async def fake_get_table_or_404(*args, **kwargs):
        return table

    async def fake_gate(*args, **kwargs):
        return None

    async def fake_insert(db_arg, table_arg, user_arg, **kwargs):
        seen.update(kwargs)
        assert db_arg is db
        assert table_arg is table
        assert user_arg is user
        return doc

    monkeypatch.setattr(router, "get_table_or_404", fake_get_table_or_404)
    monkeypatch.setattr(
        router, "_assert_solution_write_targets_owned_table", fake_gate
    )
    monkeypatch.setattr(router, "insert_table_document", fake_insert)

    response = await router.insert_document(
        "t", DocumentCreate(id="doc-1", data={"a": 1}, upsert=True), ctx=ctx, scope=None
    )

    assert response.id == "doc-1"
    assert seen["doc_id"] == "doc-1"
    assert seen["data"] == {"a": 1}
    assert seen["upsert"] is True


@pytest.mark.asyncio
async def test_router_batch_maps_neutral_forbidden_to_http_403(monkeypatch):
    from fastapi import HTTPException

    import src.routers.tables as router
    from src.models.contracts.tables import DocumentBatchCreate

    table = SimpleNamespace(id=uuid4(), name="t")
    ctx = SimpleNamespace(db=_FakeDb(), user=_user())

    async def fake_get_table_or_404(*args, **kwargs):
        return table

    async def fake_gate(*args, **kwargs):
        return None

    async def fake_batch(*args, **kwargs):
        raise writes.TableWriteForbidden({"denied_row_indices": [0]})

    monkeypatch.setattr(router, "get_table_or_404", fake_get_table_or_404)
    monkeypatch.setattr(
        router, "_assert_solution_write_targets_owned_table", fake_gate
    )
    monkeypatch.setattr(
        router, "_assert_explicit_scope_targets_table", AsyncMock()
    )
    monkeypatch.setattr(router, "batch_write_table_documents", fake_batch)

    with pytest.raises(HTTPException) as exc_info:
        await router.batch_documents(
            "t",
            DocumentBatchCreate(documents=[{"id": "a", "data": {}}]),
            ctx=ctx,
            scope=None,
        )
    assert exc_info.value.status_code == 403
    assert exc_info.value.detail == {"denied_row_indices": [0]}


async def test_repository_insert_returns_the_stored_row(db_session):
    """One INSERT answers with what PostgreSQL kept: JSONB's own key order
    and the generated columns, on an object the session tracks."""
    table = Table(name=f"insert_{uuid4().hex[:8]}", created_by="insert-test")
    db_session.add(table)
    repo = table_documents.DocumentRepository(db_session, table)
    await db_session.flush()

    generated = await repo.insert({"bb": 1, "a": {"n": None}}, created_by="author")

    assert list(generated.data) == ["a", "bb"]
    assert UUID(generated.id)
    assert (generated.table_id, generated.created_by, generated.updated_by) == (table.id, "author", "author")
    assert generated.created_at.tzinfo is not None and generated.updated_at.tzinfo is not None
    assert generated in db_session

    written = datetime(2026, 1, 2, tzinfo=timezone.utc)
    given = await repo.insert({}, created_by="author", doc_id="key", updated_by="editor", write_time=written)
    assert (given.id, given.updated_by, given.created_at, given.updated_at) == ("key", "editor", written, written)

    with pytest.raises(IntegrityError):
        await repo.insert({}, created_by="author", doc_id="key")
