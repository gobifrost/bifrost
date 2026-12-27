"""Loading a decorated function from workflow source."""

import sys
from uuid import uuid4

import pytest

from src.services.execution.module_loader import WorkflowMetadata, load_workflow_from_db


@pytest.fixture
def source_path():
    module = f"loader_{uuid4().hex}"
    yield f"workflows/{module}.py"
    sys.modules.pop(f"workflows.{module}", None)


@pytest.mark.parametrize("decorators", ["bifrost", "bifrost.decorators"])
@pytest.mark.parametrize("decorator", ["workflow", "tool", "data_provider", "service"])
def test_loads_function_by_python_name(source_path, decorators, decorator):
    code = (
        f"from {decorators} import {decorator}\n"
        f"@{decorator}(name='Display Name', description='Does it', category='Ops')\n"
        "def run(): return 'ran'\n"
    )

    func, metadata, error = load_workflow_from_db(code, source_path, "run")

    assert error is None
    assert func is not None and func() == "ran"
    assert isinstance(metadata, WorkflowMetadata)
    assert metadata.type == decorator
    assert (metadata.name, metadata.description, metadata.category) == (
        "Display Name", "Does it", "Ops",
    )


def test_reports_missing_function(source_path):
    func, metadata, error = load_workflow_from_db("def helper(): pass\n", source_path, "run")

    assert (func, metadata) == (None, None)
    assert error == f"Workflow function 'run' not found in code from {source_path}"
