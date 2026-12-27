"""
Unit tests for src.services.sync_ops

Tests against a mocked session run without a database connection.

The remaining execute() tests require a real AsyncSession backed by PostgreSQL;
they are marked with ``@pytest.mark.e2e`` and will be skipped when run without
the full Docker stack (``./test.sh e2e``).

Run the mocked tests only::

    ./test.sh tests/unit/test_sync_ops.py

Run all tests (requires Docker)::

    ./test.sh tests/unit/test_sync_ops.py -m e2e
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest


# ---------------------------------------------------------------------------
# Minimal stub ORM models (no DB connection needed)
# ---------------------------------------------------------------------------


class _StubTable:
    """Minimal stand-in for a SQLAlchemy Table object."""

    def __init__(self, column_names: list[str]) -> None:
        self.columns = {c: MagicMock() for c in column_names}


def _make_stub_model(tablename: str, columns: list[str]) -> type:
    """Return a minimal class that looks like an ORM model to sync_ops."""
    stub_table = _StubTable(columns)

    class StubModel:
        __tablename__ = tablename
        __table__ = stub_table

    return StubModel


WorkflowStub = _make_stub_model(
    "workflows", ["id", "name", "description", "is_active", "updated_at"]
)


# =============================================================================
# _has_column() helper tests
# =============================================================================


class TestHasColumn:
    """_has_column() correctly inspects stub and real-ish tables."""

    def test_column_present(self) -> None:
        from src.services.sync_ops import _has_column

        assert _has_column(WorkflowStub, "updated_at") is True

    def test_column_absent(self) -> None:
        from src.services.sync_ops import _has_column

        NoUpdatedAt = _make_stub_model("no_ts", ["id", "name"])
        assert _has_column(NoUpdatedAt, "updated_at") is False

    def test_id_column_present(self) -> None:
        from src.services.sync_ops import _has_column

        assert _has_column(WorkflowStub, "id") is True


# =============================================================================
# execute() tests — require DB (documented, not run without Docker)
# =============================================================================


@pytest.mark.e2e
class TestUpsertExecute:
    """
    Integration tests for Upsert.execute().

    These tests require a live PostgreSQL database and must be run via::

        ./test.sh tests/unit/test_sync_ops.py::TestUpsertExecute -m e2e

    They are skipped automatically in unit-only runs.
    """

    async def test_upsert_inserts_when_no_existing_row(self, db_session) -> None:
        """execute() should INSERT when no matching row exists."""
        from src.services.sync_ops import Upsert
        from src.models.orm.organizations import Organization

        org_id = uuid4()
        op = Upsert(
            model=Organization,
            id=org_id,
            values={"name": "Test Org", "created_by": "test@example.com"},
        )
        await op.execute(db_session)
        await db_session.flush()

        result = await db_session.get(Organization, org_id)
        assert result is not None
        assert result.name == "Test Org"

    async def test_upsert_updates_when_row_exists(self, db_session) -> None:
        """execute() should UPDATE an existing row on second call."""
        from src.services.sync_ops import Upsert
        from src.models.orm.organizations import Organization

        org_id = uuid4()
        op1 = Upsert(
            model=Organization,
            id=org_id,
            values={"name": "Original Name", "created_by": "test@example.com"},
        )
        await op1.execute(db_session)
        await db_session.flush()

        op2 = Upsert(
            model=Organization,
            id=org_id,
            values={"name": "Updated Name"},
        )
        await op2.execute(db_session)
        await db_session.flush()

        await db_session.refresh(await db_session.get(Organization, org_id))
        result = await db_session.get(Organization, org_id)
        assert result is not None
        assert result.name == "Updated Name"

    async def test_upsert_sets_updated_at_on_update(self, db_session) -> None:
        """execute() should bump updated_at when updating a row."""
        from src.services.sync_ops import Upsert
        from src.models.orm.organizations import Organization

        org_id = uuid4()
        op1 = Upsert(
            model=Organization,
            id=org_id,
            values={"name": "Org", "created_by": "test@example.com"},
        )
        await op1.execute(db_session)
        await db_session.flush()

        first_result = await db_session.get(Organization, org_id)
        first_updated = first_result.updated_at if first_result else None

        op2 = Upsert(
            model=Organization,
            id=org_id,
            values={"name": "Org v2"},
        )
        await op2.execute(db_session)
        await db_session.flush()

        result = await db_session.get(Organization, org_id)
        assert result is not None
        assert result.updated_at is not None
        # updated_at should be >= the first write
        if first_updated:
            assert result.updated_at >= first_updated


@pytest.mark.e2e
class TestSyncRolesExecute:
    """
    Integration tests for SyncRoles.execute().

    Requires a live PostgreSQL database::

        ./test.sh tests/unit/test_sync_ops.py::TestSyncRolesExecute -m e2e
    """

    async def test_sync_roles_replaces_existing_assignments(
        self, db_session
    ) -> None:
        """execute() removes old role rows and writes the new set."""
        from sqlalchemy import select as sa_select

        from src.models.orm.users import Role
        from src.models.orm.workflow_roles import WorkflowRole
        from src.models.orm.workflows import Workflow
        from src.services.sync_ops import SyncRoles

        # Create parent rows to satisfy FK constraints
        wf_id = uuid4()
        role_a_id = uuid4()
        role_b_id = uuid4()
        role_c_id = uuid4()
        db_session.add(Workflow(id=wf_id, name="test_wf", path="test.py", function_name="wf"))
        db_session.add(Role(id=role_a_id, name="role_a", created_by="test"))
        db_session.add(Role(id=role_b_id, name="role_b", created_by="test"))
        db_session.add(Role(id=role_c_id, name="role_c", created_by="test"))
        await db_session.flush()

        # Insert initial roles A + B
        op1 = SyncRoles(
            junction_model=WorkflowRole,
            entity_fk="workflow_id",
            entity_id=wf_id,
            role_ids={role_a_id, role_b_id},
        )
        await op1.execute(db_session)
        await db_session.flush()

        # Sync to roles B + C (should remove A, keep B, add C)
        op2 = SyncRoles(
            junction_model=WorkflowRole,
            entity_fk="workflow_id",
            entity_id=wf_id,
            role_ids={role_b_id, role_c_id},
        )
        await op2.execute(db_session)
        await db_session.flush()

        rows = (
            await db_session.execute(
                sa_select(WorkflowRole).where(
                    WorkflowRole.workflow_id == wf_id
                )
            )
        ).scalars().all()

        assigned_role_ids = {row.role_id for row in rows}
        assert role_a_id not in assigned_role_ids
        assert role_b_id in assigned_role_ids
        assert role_c_id in assigned_role_ids

    async def test_sync_roles_empty_clears_all(self, db_session) -> None:
        """execute() with an empty role_ids set removes all role rows."""
        from sqlalchemy import select as sa_select

        from src.models.orm.users import Role
        from src.models.orm.workflow_roles import WorkflowRole
        from src.models.orm.workflows import Workflow
        from src.services.sync_ops import SyncRoles

        wf_id = uuid4()
        role_a_id = uuid4()
        db_session.add(Workflow(id=wf_id, name="test_wf2", path="test2.py", function_name="wf2"))
        db_session.add(Role(id=role_a_id, name="role_x", created_by="test"))
        await db_session.flush()

        op1 = SyncRoles(
            junction_model=WorkflowRole,
            entity_fk="workflow_id",
            entity_id=wf_id,
            role_ids={role_a_id},
        )
        await op1.execute(db_session)
        await db_session.flush()

        op2 = SyncRoles(
            junction_model=WorkflowRole,
            entity_fk="workflow_id",
            entity_id=wf_id,
            role_ids=set(),
        )
        await op2.execute(db_session)
        await db_session.flush()

        rows = (
            await db_session.execute(
                sa_select(WorkflowRole).where(
                    WorkflowRole.workflow_id == wf_id
                )
            )
        ).scalars().all()

        assert rows == []


# =============================================================================
# Upsert.execute() tests using mocked AsyncSession
# =============================================================================


class TestUpsertExecuteMocked:
    """
    Behavioural tests for Upsert.execute() using a mocked AsyncSession.

    These tests verify branching logic (INSERT vs UPDATE) without requiring
    a live database. They use real ORM models so SQLAlchemy can build valid
    DML statements; the DB session itself is mocked.
    """

    @pytest.mark.asyncio
    async def test_execute_calls_update_first(self) -> None:
        """execute() should always try UPDATE before INSERT."""
        from src.services.sync_ops import Upsert
        from src.models.orm.organizations import Organization

        mock_result = MagicMock()
        mock_result.rowcount = 1  # UPDATE hit a row

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)

        op = Upsert(model=Organization, id=uuid4(), values={"name": "wf"})
        await op.execute(mock_db)

        # execute() should have been called exactly once (the UPDATE)
        assert mock_db.execute.call_count == 1

    @pytest.mark.asyncio
    async def test_execute_falls_back_to_insert_when_rowcount_zero(self) -> None:
        """execute() should INSERT when UPDATE touches 0 rows."""
        from src.services.sync_ops import Upsert
        from src.models.orm.organizations import Organization

        mock_result = MagicMock()
        mock_result.rowcount = 0  # UPDATE found nothing

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)

        op = Upsert(model=Organization, id=uuid4(), values={"name": "wf"})
        await op.execute(mock_db)

        # execute() called twice: once for UPDATE, once for INSERT
        assert mock_db.execute.call_count == 2

    @pytest.mark.asyncio
    async def test_execute_raises_for_name_match_without_name_value(self) -> None:
        """execute() raises ValueError when match_on='name' but 'name' is absent."""
        from src.services.sync_ops import Upsert
        from src.models.orm.organizations import Organization

        mock_result = MagicMock()
        mock_result.rowcount = 0

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)

        op = Upsert(
            model=Organization,
            id=uuid4(),
            values={"domain": "no name here"},
            match_on="name",
        )
        with pytest.raises(ValueError, match="requires 'name' in values"):
            await op.execute(mock_db)

    @pytest.mark.asyncio
    async def test_execute_raises_for_unknown_match_on(self) -> None:
        """execute() raises ValueError for an unknown match_on strategy."""
        from src.services.sync_ops import Upsert
        from src.models.orm.organizations import Organization

        mock_result = MagicMock()
        mock_result.rowcount = 0

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock(return_value=mock_result)

        op = Upsert(
            model=Organization,
            id=uuid4(),
            values={"name": "wf"},
            match_on="email",  # unknown
        )
        with pytest.raises(ValueError, match="Unknown match_on strategy"):
            await op.execute(mock_db)


# =============================================================================
# SyncRoles.execute() tests using mocked AsyncSession
# =============================================================================


class TestSyncRolesExecuteMocked:
    """Behavioural tests for SyncRoles.execute() using a mocked AsyncSession.

    Uses real ORM junction model so SQLAlchemy can build valid DML statements.
    """

    @pytest.mark.asyncio
    async def test_execute_issues_delete_then_insert(self) -> None:
        """execute() should DELETE first, then INSERT for non-empty role sets."""
        from src.services.sync_ops import SyncRoles
        from src.models.orm.workflow_roles import WorkflowRole

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock()

        entity_id = uuid4()
        role_a = uuid4()
        op = SyncRoles(
            junction_model=WorkflowRole,
            entity_fk="workflow_id",
            entity_id=entity_id,
            role_ids={role_a},
        )
        await op.execute(mock_db)

        # DELETE + INSERT = 2 execute() calls
        assert mock_db.execute.call_count == 2

    @pytest.mark.asyncio
    async def test_execute_issues_only_delete_for_empty_roles(self) -> None:
        """execute() with empty role_ids should only DELETE (no INSERT)."""
        from src.services.sync_ops import SyncRoles
        from src.models.orm.workflow_roles import WorkflowRole

        mock_db = AsyncMock()
        mock_db.execute = AsyncMock()

        op = SyncRoles(
            junction_model=WorkflowRole,
            entity_fk="workflow_id",
            entity_id=uuid4(),
            role_ids=set(),
        )
        await op.execute(mock_db)

        # Only DELETE, no INSERT
        assert mock_db.execute.call_count == 1


# =============================================================================
# Drift-detection: verify all required _resolve_* methods exist
# =============================================================================


class TestManifestFieldCoverage:
    """Verify every entity type in the Manifest model has a _resolve_* method
    in ManifestResolver. This test catches new entity types added to the
    manifest that haven't been wired up to the import pipeline.
    """

    def test_all_manifest_entity_types_have_resolve_method(self) -> None:
        """Every major entity type in Manifest must be covered by a _resolve_*
        method in ManifestResolver.
        """
        from src.services.manifest_import import ManifestResolver

        resolve_methods = {
            name for name in dir(ManifestResolver)
            if name.startswith("_resolve_")
        }

        # At minimum these resolve methods must exist — one per entity type
        required = {
            "_resolve_organization",
            "_resolve_role",
            "_resolve_workflow",
            "_resolve_integration",
            "_resolve_config",
            "_resolve_app",
            "_resolve_table",
            "_resolve_event_source",
            "_resolve_form",
            "_resolve_agent",
            "_resolve_deletions",
        }

        missing = required - resolve_methods
        assert not missing, (
            f"Missing _resolve_* methods in ManifestResolver: {sorted(missing)}\n"
            f"Add a _resolve_<entity_type> method that returns list[SyncOp]."
        )

    def test_plan_import_method_exists(self) -> None:
        """plan_import must exist and be callable."""
        from src.services.manifest_import import ManifestResolver
        import inspect

        assert hasattr(ManifestResolver, "plan_import"), (
            "plan_import method is missing from ManifestResolver"
        )
        assert inspect.iscoroutinefunction(ManifestResolver.plan_import), (
            "plan_import must be an async method"
        )

class TestManifestWorkflowImport:
    """Workflow manifest import preserves the editable tool-name field."""

    def test_resolve_workflow_uses_manifest_name_not_manifest_key(self) -> None:
        from uuid import UUID

        from bifrost.manifest import ManifestWorkflow
        from src.models.orm.workflows import Workflow
        from src.services.manifest_import import ManifestResolver
        from src.services.sync_ops import Upsert

        wf_id = UUID("11111111-1111-1111-1111-111111111111")
        mwf = ManifestWorkflow(
            id=str(wf_id),
            name="custom_tool_name",
            path="workflows/custom.py",
            function_name="python_function_name",
        )
        resolver = ManifestResolver(AsyncMock())

        ops = resolver._resolve_workflow(
            "custom_tool_name",
            mwf,
            {"wf_by_natural": {}, "wf_run_identity": {}},
        )

        # The resolver emits the workflow Upsert plus a SyncRoles op — the latter
        # always present now (B3): roles defaults to [] and an empty list clears
        # bindings, matching install deploy. This test is about the Upsert's name,
        # so assert on the Upsert op specifically rather than the op count.
        upserts = [op for op in ops if isinstance(op, Upsert)]
        assert len(upserts) == 1
        assert upserts[0].model is Workflow
        assert upserts[0].values["name"] == "custom_tool_name"
        assert upserts[0].values["function_name"] == "python_function_name"
