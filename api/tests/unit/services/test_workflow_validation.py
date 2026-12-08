"""Tests for pure helper functions in workflow_validation service."""

from dataclasses import dataclass
from datetime import datetime

import pytest

from src.services.workflow_validation import (
    _convert_workflow_metadata_to_model,
    _extract_relative_path,
    validate_workflow_file,
)


@dataclass
class MockParam:
    name: str
    type: str
    required: bool
    label: str | None = None
    default_value: str | None = None


@dataclass
class MockWorkflowMetadata:
    name: str
    description: str
    category: str
    tags: list[str] | None
    parameters: list[MockParam] | None
    execution_mode: str
    timeout_seconds: int | None
    time_saved: int | None
    value: float | None
    source_file_path: str | None


class TestExtractRelativePath:

    def test_returns_path_as_is(self):
        result = _extract_relative_path("features/ticketing/workflows/create_ticket.py")
        assert result == "features/ticketing/workflows/create_ticket.py"

    def test_returns_none_for_none_input(self):
        result = _extract_relative_path(None)
        assert result is None

    def test_returns_none_for_empty_string(self):
        result = _extract_relative_path("")
        assert result is None


class TestDecoratorAcceptanceBeforeImport:
    @pytest.mark.asyncio
    async def test_rejects_decorator_setting_before_creating_temp_module(self, monkeypatch):
        import tempfile

        def unexpected_tempfile(*args, **kwargs):
            raise AssertionError("decorator validation must run before tempfile creation")

        monkeypatch.setattr(tempfile, "NamedTemporaryFile", unexpected_tempfile)
        result = await validate_workflow_file(
            "workflows/example.py",
            "from bifrost import workflow\n@workflow(timeout_seconds=1)\ndef run(): pass\n",
        )

        assert result.valid is False
        assert result.issues[0].line == 2
        assert "does not support 'timeout_seconds'" in result.issues[0].message


class TestConvertWorkflowMetadataToModel:

    def test_basic_conversion_with_all_fields(self):
        metadata = MockWorkflowMetadata(
            name="my_workflow",
            description="A test workflow",
            category="Testing",
            tags=["test", "unit"],
            parameters=[
                MockParam(name="input", type="string", required=True),
            ],
            execution_mode="sync",
            timeout_seconds=600,
            time_saved=10,
            value=5.5,
            source_file_path="workflows/my_workflow.py",
        )

        result = _convert_workflow_metadata_to_model(metadata)

        assert result.id == "pending-my_workflow"
        assert result.name == "my_workflow"
        assert result.description == "A test workflow"
        assert result.category == "Testing"
        assert result.tags == ["test", "unit"]
        assert len(result.parameters) == 1
        assert result.parameters[0].name == "input"
        assert result.parameters[0].type == "string"
        assert result.parameters[0].required is True
        assert result.execution_mode == "sync"
        assert result.timeout_seconds == 600
        assert result.time_saved == 10
        assert result.value == 5.5
        assert result.source_file_path == "workflows/my_workflow.py"
        assert result.relative_file_path == "workflows/my_workflow.py"
        assert result.retry_policy is None
        assert result.endpoint_enabled is False
        assert result.disable_global_key is False
        assert result.public_endpoint is False
        assert isinstance(result.created_at, datetime)

    def test_empty_parameters_list(self):
        metadata = MockWorkflowMetadata(
            name="empty_params",
            description="No params",
            category="General",
            tags=["demo"],
            parameters=[],
            execution_mode="async",
            timeout_seconds=300,
            time_saved=5,
            value=1.0,
            source_file_path="workflows/empty.py",
        )

        result = _convert_workflow_metadata_to_model(metadata)
        assert result.parameters == []

    def test_none_parameters(self):
        metadata = MockWorkflowMetadata(
            name="none_params",
            description="Null params",
            category="General",
            tags=None,
            parameters=None,
            execution_mode="sync",
            timeout_seconds=1800,
            time_saved=0,
            value=0.0,
            source_file_path=None,
        )

        result = _convert_workflow_metadata_to_model(metadata)
        assert result.parameters == []

    def test_parameters_with_optional_label_and_default_value(self):
        metadata = MockWorkflowMetadata(
            name="labeled_params",
            description="Has labels",
            category="General",
            tags=[],
            parameters=[
                MockParam(
                    name="email",
                    type="string",
                    required=False,
                    label="User Email",
                    default_value="user@example.com",
                ),
                MockParam(
                    name="count",
                    type="int",
                    required=True,
                    label=None,
                    default_value=None,
                ),
            ],
            execution_mode="sync",
            timeout_seconds=1800,
            time_saved=0,
            value=0.0,
            source_file_path=None,
        )

        result = _convert_workflow_metadata_to_model(metadata)
        assert len(result.parameters) == 2

        # First param has label and default_value
        assert result.parameters[0].label == "User Email"
        assert result.parameters[0].default_value == "user@example.com"

        # Second param has None for label and default_value (they were not set)
        assert result.parameters[1].label is None
        assert result.parameters[1].default_value is None

    def test_tags_default_to_empty_list_when_none(self):
        metadata = MockWorkflowMetadata(
            name="no_tags",
            description="Tags are None",
            category="General",
            tags=None,
            parameters=None,
            execution_mode="sync",
            timeout_seconds=1800,
            time_saved=0,
            value=0.0,
            source_file_path=None,
        )

        result = _convert_workflow_metadata_to_model(metadata)
        assert result.tags == []

    def test_timeout_defaults_to_1800_when_none(self):
        metadata = MockWorkflowMetadata(
            name="default_timeout",
            description="No timeout set",
            category="General",
            tags=[],
            parameters=None,
            execution_mode="sync",
            timeout_seconds=None,
            time_saved=0,
            value=0.0,
            source_file_path=None,
        )

        result = _convert_workflow_metadata_to_model(metadata)
        assert result.timeout_seconds == 1800

    def test_time_saved_defaults_to_zero_when_none(self):
        metadata = MockWorkflowMetadata(
            name="no_time_saved",
            description="No time saved",
            category="General",
            tags=[],
            parameters=None,
            execution_mode="sync",
            timeout_seconds=1800,
            time_saved=None,
            value=0.0,
            source_file_path=None,
        )

        result = _convert_workflow_metadata_to_model(metadata)
        assert result.time_saved == 0

    def test_value_defaults_to_zero_when_none(self):
        metadata = MockWorkflowMetadata(
            name="no_value",
            description="No value",
            category="General",
            tags=[],
            parameters=None,
            execution_mode="sync",
            timeout_seconds=1800,
            time_saved=0,
            value=None,
            source_file_path=None,
        )

        result = _convert_workflow_metadata_to_model(metadata)
        assert result.value == 0.0

    def test_id_format_is_pending_name(self):
        metadata = MockWorkflowMetadata(
            name="create_ticket",
            description="Creates a ticket",
            category="Ticketing",
            tags=["ticket"],
            parameters=None,
            execution_mode="async",
            timeout_seconds=300,
            time_saved=15,
            value=10.0,
            source_file_path="workflows/create_ticket.py",
        )

        result = _convert_workflow_metadata_to_model(metadata)
        assert result.id == "pending-create_ticket"

    def test_relative_file_path_matches_source_file_path(self):
        path = "features/ticketing/workflows/create_ticket.py"
        metadata = MockWorkflowMetadata(
            name="ticket_workflow",
            description="Ticket",
            category="General",
            tags=[],
            parameters=None,
            execution_mode="sync",
            timeout_seconds=1800,
            time_saved=0,
            value=0.0,
            source_file_path=path,
        )

        result = _convert_workflow_metadata_to_model(metadata)
        assert result.relative_file_path == path
        assert result.source_file_path == path


@pytest.mark.asyncio
async def test_validation_extracts_metadata_without_executing_module(tmp_path):
    marker = tmp_path / "marker"
    source = f'''\nfrom pathlib import Path\nfrom bifrost import workflow\nPath({str(marker)!r}).write_text("executed")\n\n@workflow(name="example", category="Testing", tags=["safe"])\ndef run(count: int, message: str = "hello"):\n    """Run a workflow.\n\n    More details.\n    """\n    pass\n'''
    result = await validate_workflow_file("workflows/example.py", source)

    assert not marker.exists()
    assert result.valid is True
    assert result.metadata is not None
    assert result.metadata.name == "example"
    assert result.metadata.description == "Run a workflow."
    assert result.metadata.category == "Testing"
    assert result.metadata.tags == ["safe"]
    assert result.metadata.source_file_path == "workflows/example.py"
    assert [(p.name, p.type, p.required, p.default_value) for p in result.metadata.parameters] == [
        ("count", "int", True, None),
        ("message", "string", False, "hello"),
    ]


@pytest.mark.asyncio
async def test_bindings_control_flow_and_parameter_kinds():
    source = '''
import bifrost as bf
from bifrost import workflow as wf
alias = wf
if flag:
    @alias(**{"name": "chosen", **{"description": "Example"}})
    def run(a: int, b: str = "b", c: int = 3, *, d: str, e: int = 5):
        pass
'''
    result = await validate_workflow_file("example.py", source)
    assert result.valid
    assert result.metadata is not None
    assert result.metadata.name == "chosen"
    assert [(p.name, p.required, p.default_value) for p in result.metadata.parameters] == [
        ("a", True, None), ("b", False, "b"), ("c", False, 3),
        ("d", True, None), ("e", False, 5),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("decorator", ["bf.workflow", "wf"])
async def test_bare_bound_decorators(decorator):
    source = f'''import bifrost as bf
from bifrost import workflow as wf
@{decorator}
def run():
    """Description."""
'''
    result = await validate_workflow_file("example.py", source)
    assert result.valid
    assert result.metadata is not None and result.metadata.name == "run"


@pytest.mark.asyncio
async def test_shadowed_decorator_is_not_discovered():
    source = '''from bifrost import workflow
workflow = other
@workflow(name="fake", description="Fake")
def run(): pass
'''
    result = await validate_workflow_file("example.py", source)
    assert not result.valid
    assert result.metadata is None


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["return 1", "break", "await example()"])
async def test_contextual_syntax_errors(source):
    result = await validate_workflow_file("example.py", source)
    assert not result.valid
    assert any("Syntax error" in issue.message for issue in result.issues)


@pytest.mark.asyncio
@pytest.mark.parametrize("setting", ['name=42', 'description=42', 'tags=42', 'category=42'])
async def test_malformed_metadata_returns_validation_issue(setting):
    result = await validate_workflow_file("example.py", f'''from bifrost import workflow
@workflow({setting})
def run():
    """Description."""
''')
    assert not result.valid
    assert any("Validation error" in issue.message for issue in result.issues)


@pytest.mark.asyncio
async def test_malformed_parameter_default_returns_validation_issue():
    source = '''from bifrost import workflow
@workflow(description="Example")
def run(value={[]: 1}): pass
'''
    result = await validate_workflow_file("example.py", source)
    assert not result.valid
    assert any("Invalid parameter metadata" in issue.message for issue in result.issues)


@pytest.mark.asyncio
@pytest.mark.parametrize("parameter_type", ["int", "list[ExecutionContext]"])
async def test_validation_rejects_positional_only_inputs(parameter_type):
    result = await validate_workflow_file(
        "example.py",
        "from bifrost import workflow\n"
        "@workflow(description='Example')\n"
        f"def run(value: {parameter_type}, /): pass\n",
    )

    assert not result.valid
    assert any("by keyword" in issue.message for issue in result.issues)


@pytest.mark.asyncio
async def test_validation_preserves_literal_defaults_without_inventing_dynamic_values():
    result = await validate_workflow_file(
        "example.py",
        "from bifrost import workflow\n"
        "@workflow(description='Example')\n"
        "def run(limits: list = [-1, None], computed: list = [dynamic, 2], opaque={1, 2}): pass\n",
    )

    assert result.valid
    assert result.metadata is not None
    limits, computed, opaque = result.metadata.parameters
    assert limits.default_value == [-1, None]
    assert computed.required is False
    assert computed.default_value is None
    assert opaque.required is False
    assert opaque.default_value is None


@pytest.mark.asyncio
@pytest.mark.parametrize("context_parameter", ["context", "runtime: ExecutionContext"])
async def test_validation_accepts_injected_positional_context(context_parameter):
    result = await validate_workflow_file(
        "example.py",
        "from bifrost import workflow\n"
        "@workflow(description='Example')\n"
        f"def run({context_parameter}, /, value: int): pass\n",
    )

    assert result.valid
    assert result.metadata is not None
    assert [parameter.name for parameter in result.metadata.parameters] == ["value"]
