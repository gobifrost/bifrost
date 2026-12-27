"""
Pytest fixtures for service unit tests.

Provides mocks for:
- Workspace operations
- Common test data
"""

import pytest
from unittest.mock import AsyncMock, patch


@pytest.fixture
def sample_logs():
    """Sample execution logs"""
    return [
        {
            "timestamp": "2024-01-01T10:00:00Z",
            "level": "INFO",
            "message": "Execution started",
            "data": {}
        },
        {
            "timestamp": "2024-01-01T10:00:01Z",
            "level": "INFO",
            "message": "Processing item 1",
            "data": {"item": 1}
        },
        {
            "timestamp": "2024-01-01T10:00:02Z",
            "level": "INFO",
            "message": "Execution completed",
            "data": {"result": "success"}
        }
    ]


@pytest.fixture
def sample_execution_result():
    """Sample execution result data"""
    return {
        "status": "completed",
        "duration_seconds": 15.5,
        "items_processed": 100,
        "errors": 0,
        "warnings": 2
    }


@pytest.fixture
def temp_test_dir(tmp_path):
    """Provides a temporary directory for file operations tests"""
    return tmp_path


# ====================  Workspace Service Fixtures ====================


@pytest.fixture
def workspace_test_data():
    """Sample workspace test data"""
    return {
        "workspace_path": "/workspace",
        "test_files": [
            "workflow1.py",
            "workflow2.py",
            "subdir/workflow3.py",
            "config.yaml"
        ],
        "file_contents": {
            "workflow1.py": b"def workflow_1():\n    print('Workflow 1')",
            "workflow2.py": b"def workflow_2():\n    print('Workflow 2')",
            "subdir/workflow3.py": b"def workflow_3():\n    print('Workflow 3')"
        }
    }


@pytest.fixture
def mock_shutil():
    """Mock shutil for directory operations"""
    with patch("shutil.rmtree") as mock_rmtree:
        yield {"rmtree": mock_rmtree}


# ====================  Agent Executor Fixtures ====================


@pytest.fixture(autouse=True)
def unknown_catalog_context_window():
    """Executor unit tests run on mock sessions that cannot serve the model
    catalog; treat every chain's window as unknown to the catalog."""
    from src.services.model_catalog import parse_catalog

    with (
        patch(
            "src.services.agent_executor.chain_context_window",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "src.services.execution.autonomous_agent_executor.chain_context_window",
            new=AsyncMock(return_value=None),
        ),
        patch(
            "src.services.agent_executor.get_model_catalog",
            new=AsyncMock(return_value=parse_catalog({}, fetched_at=None, source="bundled")),
        ),
    ):
        yield
