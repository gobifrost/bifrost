"""
Unit tests for WorkflowRepository.

Tests the database operations for workflow registry.
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from src.core.org_filter import OrgFilterType
from src.repositories.workflows import WorkflowRepository
from tests.helpers.authorization import admin_caller


class TestWorkflowRepository:
    """Tests for WorkflowRepository methods."""

    @pytest.fixture
    def mock_session(self):
        """Create a mock database session."""
        session = AsyncMock()
        session.execute = AsyncMock()
        session.flush = AsyncMock()
        return session

    @pytest.fixture
    def repository(self, mock_session):
        """Create repository with mock session.

        Uses org_id=None and is_superuser=True for system-level access
        (like old BaseRepository behavior).
        """
        return WorkflowRepository(mock_session, org_id=None, is_superuser=True)

    @pytest.fixture
    def mock_workflow(self):
        """Create a mock workflow object."""
        workflow = MagicMock()
        workflow.id = uuid4()
        workflow.name = "test-workflow"
        workflow.description = "Test workflow"
        workflow.category = "Testing"
        workflow.path = "/workspace/test.py"
        workflow.is_active = True
        workflow.endpoint_enabled = True
        workflow.api_key_hash = "abc123"
        workflow.api_key_enabled = True
        workflow.api_key_expires_at = None
        return workflow

    async def test_caller_tool_list_uses_canonical_access_check(self, mock_session, mock_workflow):
        """Caller-mode listing keeps a manageable role-based tool and masks a foreign one."""
        selected_org = uuid4()
        manageable = mock_workflow
        foreign = MagicMock()
        foreign.id = uuid4()
        result = MagicMock()
        result.scalars.return_value.all.return_value = [manageable, foreign]
        mock_session.execute.return_value = result
        repository = WorkflowRepository(
            mock_session,
            org_id=selected_org,
            caller=admin_caller(),
        )

        with (
            patch.object(
                repository,
                "_can_access_entity",
                new=AsyncMock(side_effect=[True, False]),
            ) as can_access,
            patch.object(repository, "_filter_tools_by_access", new=AsyncMock()) as legacy_filter,
        ):
            tools = await repository.list_tools_for_filter(
                OrgFilterType.ORG_ONLY,
                selected_org,
            )

        assert tools == [manageable]
        assert can_access.await_args_list[0].args == (manageable,)
        assert can_access.await_args_list[1].args == (foreign,)
        legacy_filter.assert_not_awaited()

    # ==========================================================================
    # resolve() tests
    # ==========================================================================

    async def test_resolve_by_uuid(self, repository, mock_workflow):
        """Test resolve() with a valid UUID string."""
        with patch.object(repository, 'get', return_value=mock_workflow) as mock_get:
            result = await repository.resolve(str(mock_workflow.id))

        assert result == mock_workflow
        mock_get.assert_called_once_with(id=mock_workflow.id)

    async def test_resolve_bare_name_uses_active_repo_cascade(self, repository, mock_workflow):
        """Bare names resolve through the active non-solution org/global cascade."""
        with patch.object(repository, 'get', return_value=mock_workflow) as mock_get:
            result = await repository.resolve("my_workflow")

        assert result == mock_workflow
        mock_get.assert_called_once_with(name="my_workflow", is_active=True)

    async def test_resolve_uuid_not_found(self, repository):
        """Test resolve() returns None when UUID not found."""
        fake_uuid = str(uuid4())
        with patch.object(repository, 'get', return_value=None):
            result = await repository.resolve(fake_uuid)

        assert result is None

    async def test_resolve_by_path_ref(self, repository, mock_workflow):
        """Test resolve() with path::function_name format."""
        with patch.object(repository, '_resolve_by_path_ref', return_value=mock_workflow) as mock_resolve:
            result = await repository.resolve("workflows/customers.py::list_customers")

        assert result == mock_workflow
        mock_resolve.assert_called_once_with(
            "workflows/customers.py::list_customers",
            solution_scope=None,
            allow_shared_fallback=False,
        )

    async def test_resolve_by_path_ref_with_feature_prefix(self, repository, mock_workflow):
        """Test resolve() with feature-prefixed path::function_name format."""
        ref = "features/project-management-demo/workflows/customers.py::list_customers_demo"
        with patch.object(repository, '_resolve_by_path_ref', return_value=mock_workflow) as mock_resolve:
            result = await repository.resolve(ref)

        assert result == mock_workflow
        mock_resolve.assert_called_once_with(
            ref,
            solution_scope=None,
            allow_shared_fallback=False,
        )

    async def test_resolve_by_path_ref_not_found(self, repository, mock_session):
        """Test resolve() returns None when path::function_name not found."""
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = None
        mock_session.execute.return_value = mock_result

        result = await repository.resolve("workflows/missing.py::nonexistent")

        assert result is None

    async def test_resolve_path_ref_unscoped_ambiguous_solution_rows_refused(
        self, repository, mock_session
    ):
        """An UNSCOPED caller resolving a path that matches 2+ solution rows and
        NO _repo/ row must get None — never an arbitrary install's workflow."""
        row_a = MagicMock()
        row_a.solution_id = uuid4()
        row_b = MagicMock()
        row_b.solution_id = uuid4()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [row_a, row_b]
        mock_session.execute.return_value = mock_result

        result = await repository.resolve("workflows/main.py::main")

        assert result is None

    async def test_resolve_path_ref_unscoped_single_solution_row_resolves(
        self, repository, mock_session
    ):
        """Regression guard: exactly ONE visible solution row (no _repo/ row)
        still resolves for an unscoped caller — nothing ambiguous about it."""
        row = MagicMock()
        row.solution_id = uuid4()
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = [row]
        mock_session.execute.return_value = mock_result

        result = await repository.resolve("workflows/main.py::main")

        assert result == row

    async def test_resolve_path_ref_prefers_over_name_lookup(self, repository, mock_workflow):
        """Test that :: in identifier triggers path ref lookup, not name lookup."""
        with patch.object(repository, '_resolve_by_path_ref', return_value=mock_workflow) as mock_path_ref:
            with patch.object(repository, 'get') as mock_get:
                result = await repository.resolve("some/path.py::func")

        # Should use path ref, not name lookup
        mock_path_ref.assert_called_once()
        mock_get.assert_not_called()
        assert result == mock_workflow
