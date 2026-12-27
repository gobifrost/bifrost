"""Unit tests for DeactivationProtectionService.

These cover the decisions the service makes; the queries behind them run
against Postgres in tests/e2e/platform/test_deactivation_protection.py.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.services.file_storage.deactivation import DeactivationProtectionService


@pytest.fixture
def db():
    return AsyncMock()


@pytest.fixture
def service(db):
    return DeactivationProtectionService(db)


class TestComputeSimilarity:
    def test_identical_names_returns_high_score(self, service):
        assert service.compute_similarity("process_data", "process_data") == 1.0

    def test_similar_names_returns_high_score(self, service):
        # Both sequence matching and word overlap should contribute
        assert service.compute_similarity("process_data", "process_data_v2") >= 0.7

    def test_different_names_returns_low_score(self, service):
        assert service.compute_similarity("process_data", "fetch_users") < 0.4

    def test_shared_word_parts_bonus(self, service):
        # Shares "sync" and "data", against only "data"
        more_shared = service.compute_similarity("sync_data_to_server", "sync_data_from_cloud")
        less_shared = service.compute_similarity("process_data", "upload_data")
        assert more_shared > less_shared

    def test_case_insensitive_matching(self, service):
        assert service.compute_similarity("ProcessData", "process_data") >= 0.5

    def test_empty_names_returns_zero(self, service):
        assert service.compute_similarity("", "process_data") == 0.0

    def test_prefix_rename_similarity(self, service):
        assert service.compute_similarity("get_customers", "fetch_customers") >= 0.3


class TestDetectPendingDeactivations:
    @staticmethod
    def _workflow(function_name: str) -> SimpleNamespace:
        return SimpleNamespace(
            id=uuid4(),
            name=function_name,
            function_name=function_name,
            path="workflows/data.py",
            description=None,
            type="workflow",
            endpoint_enabled=False,
        )

    @staticmethod
    def _stub_queries(service, db, workflows) -> None:
        """Return ``workflows`` for the path query and no execution history."""
        registered = MagicMock()
        registered.scalars.return_value.all.return_value = workflows
        no_execution = MagicMock()
        no_execution.scalar_one_or_none.return_value = None
        db.execute.side_effect = [registered, *[no_execution] * len(workflows)]
        service.find_affected_entities = AsyncMock(return_value=[])

    async def test_rename_reports_old_function_and_ranks_replacements(self, service, db):
        renamed = self._workflow("process_data")
        kept = self._workflow("validate_input")
        self._stub_queries(service, db, [renamed, kept])

        pending, available = await service.detect_pending_deactivations(
            path="workflows/data.py",
            new_function_names={"validate_input", "handle_data", "process_data_v2", "zzz"},
            new_decorator_info={
                "process_data_v2": ("tool", "Process Data V2"),
                "handle_data": ("workflow", "handle_data"),
                "zzz": ("workflow", "zzz"),
            },
        )

        assert [p.id for p in pending] == [str(renamed.id)]
        assert pending[0].has_executions is False
        # Best match first; names below the similarity threshold are left out.
        assert [a.function_name for a in available] == ["process_data_v2", "handle_data"]
        assert (available[0].name, available[0].decorator_type) == ("Process Data V2", "tool")

    async def test_new_functions_alone_need_no_confirmation(self, service, db):
        self._stub_queries(service, db, [self._workflow("process_data")])

        pending, available = await service.detect_pending_deactivations(
            path="workflows/data.py",
            new_function_names={"process_data", "process_data_v2"},
            new_decorator_info={"process_data_v2": ("workflow", "process_data_v2")},
        )

        assert pending == []
        assert available == []


class TestApplyWorkflowReplacements:
    async def test_each_replacement_updates_one_workflow(self, service, db):
        await service.apply_workflow_replacements(
            {str(uuid4()): "new_function_1", str(uuid4()): "new_function_2"}
        )

        assert db.execute.call_count == 2

    async def test_invalid_workflow_id_skipped(self, service, db):
        await service.apply_workflow_replacements({"not-a-valid-uuid": "new_function"})

        db.execute.assert_not_called()
