"""
Module Loader
Loads workflow, tool, data provider, and service code for execution.

Note: Metadata discovery (for DB sync) is handled by FileStorageService at write time.
This module is only for runtime loading of Python code for execution.
"""

import logging
import sys

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Literal

from bifrost._context import collect_worker_secrets
from shared.module_code import compile_module
from src.core.secret_string import redact_stream_text

logger = logging.getLogger(__name__)


# ==================== VIRTUAL IMPORT NOTE ====================
# Workspace modules are loaded from Redis via virtual_import.py, not from filesystem.
# The virtual import hook must be installed before any workspace imports.
# See: src/services/execution/virtual_import.py
#
# Paths are stored as relative paths (e.g., "features/ticketing/workflow.py")
# and used directly in __file__ attributes for tracebacks.


# ==================== METADATA DATACLASSES ====================


# Type discriminator for all executable types
ExecutableType = Literal["workflow", "tool", "data_provider", "service"]


@dataclass
class WorkflowParameter:
    """Workflow parameter metadata - derived from function signature."""
    name: str
    type: str  # string, int, bool, float, json, list
    label: str | None = None
    required: bool = False
    default_value: Any | None = None
    options: list[dict[str, str]] | None = None  # For Literal types - [{label, value}, ...]
    python_type: str | None = None
    json_schema: dict[str, Any] | None = None


@dataclass
class ExecutableMetadata:
    """
    Base metadata for all executable user code (workflows, tools, data providers).

    This provides common fields that all executable types share.
    Specific types extend this with their own additional fields.
    """
    # Identity
    name: str = ""
    description: str = ""
    category: str = "General"
    tags: list[str] = field(default_factory=list)

    # Type discriminator - determines how this executable is treated
    type: ExecutableType = "workflow"

    # Execution
    timeout_seconds: int = 1800  # Default 30 minutes

    # Source tracking
    source_file_path: str | None = None

    # Parameters and function
    parameters: list[WorkflowParameter] = field(default_factory=list)
    function: Any = None


@dataclass
class WorkflowMetadata(ExecutableMetadata):
    """
    Workflow metadata from @workflow decorator.

    Extends ExecutableMetadata with workflow-specific execution and ROI fields.
    Schedules, HTTP endpoints, and tool settings live in the database.
    """
    # Execution mode
    execution_mode: Literal["sync", "async"] = "sync"

    # Economics - value metrics for reporting
    time_saved: int = 0  # Minutes saved per execution
    value: float = 0.0  # Flexible value unit (e.g., cost savings, revenue)


@dataclass
class DataProviderMetadata(ExecutableMetadata):
    """
    Data provider metadata from @data_provider decorator.

    Data providers return options for form fields and app builder components.
    """
    # Override defaults from base class
    type: ExecutableType = "data_provider"
    timeout_seconds: int = 300  # Data providers have shorter default timeout (5 min)


def exec_from_db(
    code: str,
    path: str,
    function_name: str,
) -> ModuleType:
    """
    Execute workflow code from database and return the module.

    This is the DB-first execution path that replaces file-based imports.
    The code is compiled and executed in a namespace with proper __file__
    and __package__ values for tracebacks and relative imports.

    Args:
        code: The Python source code to execute
        path: The workspace-relative path (e.g., "workflows/process_order.py")
              Used for __file__ injection and traceback filenames
        function_name: The function name to find (for validation)

    Returns:
        A ModuleType object with all defined functions and metadata

    Raises:
        ImportError: If code cannot be compiled or executed
        SyntaxError: If code has syntax errors
    """
    # Use the relative path directly for __file__
    # Tracebacks will show: "features/ticketing/workflow.py", line 42
    file_path_for_traceback = path

    # Calculate module name from path for proper __package__ and relative imports
    path_obj = Path(path)
    module_parts = list(path_obj.parts[:-1]) + [path_obj.stem]
    module_name = '.'.join(module_parts) if module_parts else path_obj.stem

    # Calculate __package__ for relative imports (parent package)
    package_name = '.'.join(path_obj.parts[:-1]) if path_obj.parts[:-1] else None

    # Note: We don't add anything to sys.path here.
    # Workspace modules are loaded via virtual_import.py from Redis,
    # not from the filesystem.

    # Create module object
    module = ModuleType(module_name)
    module.__file__ = file_path_for_traceback
    module.__loader__ = None  # type: ignore[assignment]
    module.__package__ = package_name
    module.__spec__ = None

    # Build execution namespace
    # The namespace includes __builtins__ and module-level attributes
    namespace: dict[str, Any] = {
        "__name__": module_name,
        "__file__": file_path_for_traceback,
        "__package__": package_name,
        "__builtins__": __builtins__,
        "__doc__": None,
        "__loader__": None,
        "__spec__": None,
    }

    # Compile with filename for meaningful stack traces
    try:
        code_obj = compile_module(code, file_path_for_traceback)
    except SyntaxError as e:
        logger.exception(f"Syntax error in workflow code at {path}: {e}")
        raise

    # Flush module startup output only after SDK calls have registered secrets.
    stdout, stderr = StringIO(), StringIO()
    original_stdout, original_stderr = sys.stdout, sys.stderr
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            exec(code_obj, namespace)
    except Exception as e:
        logger.exception(f"Error executing workflow code at {path}: {e}")
        raise ImportError(f"Failed to execute workflow from DB: {e}") from e
    finally:
        secret_values = collect_worker_secrets()
        original_stdout.write(redact_stream_text(stdout.getvalue(), secret_values))
        original_stderr.write(redact_stream_text(stderr.getvalue(), secret_values))

    # Copy namespace to module for attribute access
    for key, value in namespace.items():
        if not key.startswith('__'):
            setattr(module, key, value)

    # Also copy the dunder attributes
    module.__dict__.update(namespace)

    # Register in sys.modules for potential imports
    sys.modules[module_name] = module

    logger.debug(f"Executed workflow from DB: {path} (module: {module_name})")
    return module


def load_workflow_from_db(
    code: str,
    path: str,
    function_name: str,
) -> tuple[Callable[..., Any] | None, WorkflowMetadata | None, str | None]:
    """
    Load a workflow by executing code from the database.

    This is the DB-first loading path. It executes code loaded from file_index/S3
    and extracts the decorated function.

    Args:
        code: Python source code from file_index or S3
        path: Workspace-relative path for __file__ injection
        function_name: Python function name to find (e.g., "get_client_detail")

    Returns:
        Tuple of (callable, metadata, error_message):
        - On success: (callable, metadata, None)
        - On failure: (None, None, error_message)
    """
    try:
        module = exec_from_db(code=code, path=path, function_name=function_name)
    except (SyntaxError, ImportError) as e:
        logger.exception(f"Failed to execute workflow from DB: {e}")
        user_friendly_error = (
            "An unexpected error happened outside of your workflow's function. "
            "This could be because you used an invalid property on a decorator, "
            f"import or something else.\n\n{e}"
        )
        return None, None, user_friendly_error

    # Find the decorated function by name
    for attr_name in dir(module):
        attr = getattr(module, attr_name)
        if not callable(attr):
            continue

        # All decorators use _executable_metadata
        # Match by Python function name (attr_name), not display name (metadata.name)
        if hasattr(attr, '_executable_metadata') and attr_name == function_name:
            metadata = getattr(attr, '_executable_metadata', None)
            if metadata:
                # For data providers, convert to WorkflowMetadata for consistent execution
                if hasattr(metadata, 'type') and metadata.type == 'data_provider':
                    workflow_meta = WorkflowMetadata(
                        name=metadata.name,
                        description=metadata.description,
                        category=getattr(metadata, 'category', 'General'),
                        parameters=getattr(metadata, 'parameters', []),
                        timeout_seconds=getattr(metadata, 'timeout_seconds', 300),
                        type='data_provider',
                    )
                    return (attr, workflow_meta, None)
                elif isinstance(metadata, WorkflowMetadata):
                    return (attr, metadata, None)
                else:
                    return (attr, _convert_workflow_metadata(metadata), None)

    logger.warning(f"Workflow function '{function_name}' not found in code from {path}")
    return (None, None, f"Workflow function '{function_name}' not found in code from {path}")


# ==================== METADATA CONVERSION HELPERS ====================
# These handle compatibility with existing decorator output format


def _convert_workflow_metadata(old_metadata: Any) -> WorkflowMetadata:
    """Convert metadata attached by the standalone SDK's bifrost.decorators."""
    # Determine type from legacy 'tool' field or new 'type' field
    is_tool = getattr(old_metadata, 'tool', False) or getattr(old_metadata, 'is_tool', False)
    executable_type = getattr(old_metadata, 'type', 'tool' if is_tool else 'workflow')

    return WorkflowMetadata(
        name=old_metadata.name,
        description=old_metadata.description,
        category=getattr(old_metadata, 'category', 'General'),
        tags=getattr(old_metadata, 'tags', []),
        type=executable_type,
        timeout_seconds=getattr(old_metadata, 'timeout_seconds', 1800),
        source_file_path=getattr(old_metadata, 'source_file_path', None),
        parameters=_convert_parameters(getattr(old_metadata, 'parameters', [])),
        function=getattr(old_metadata, 'function', None),
        execution_mode=getattr(old_metadata, 'execution_mode', 'sync'),
        time_saved=getattr(old_metadata, 'time_saved', 0),
        value=getattr(old_metadata, 'value', 0.0),
    )


def _get_parameter_value(parameter: Any, key: str, default: Any = None) -> Any:
    """Read a parameter field from either registry metadata or a plain mapping."""
    if isinstance(parameter, dict):
        return parameter.get(key, default)
    return getattr(parameter, key, default)


def _convert_parameters(params: list) -> list[WorkflowParameter]:
    """Convert parameter list to WorkflowParameter list."""
    result = []
    for p in params:
        if isinstance(p, WorkflowParameter):
            result.append(p)
        else:
            result.append(WorkflowParameter(
                name=_get_parameter_value(p, "name"),
                type=_get_parameter_value(p, "type"),
                label=_get_parameter_value(p, "label"),
                required=_get_parameter_value(p, "required", False),
                default_value=_get_parameter_value(p, "default_value"),
                options=_get_parameter_value(p, "options"),
                python_type=_get_parameter_value(p, "python_type"),
                json_schema=_get_parameter_value(p, "json_schema"),
            ))
    return result
