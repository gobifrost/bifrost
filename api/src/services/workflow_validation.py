"""
Workflow Validation Service

Validates workflow files for syntax errors, decorator issues, and Pydantic validation.
"""

import ast
from datetime import datetime, timezone
from typing import Any

from src.models import WorkflowMetadata as WorkflowMetadataModel
from src.services.workflow_permissions import DEFAULT_WORKFLOW_PERMISSION_MODE


def _extract_relative_path(source_file_path: str | None) -> str | None:
    """
    Return the relative file path for display.

    Args:
        source_file_path: File path (should be relative from database)

    Returns:
        The relative path as-is, or None if not provided
    """
    if not source_file_path:
        return None

    # Paths are now stored as relative paths in the database
    # e.g., "features/ticketing/workflows/create_ticket.py"
    # Just return as-is - no prefixes needed
    return source_file_path


def _convert_workflow_metadata_to_model(
    workflow_metadata: Any,
) -> WorkflowMetadataModel:
    """
    Convert a discovery WorkflowMetadata dataclass to a Pydantic model.

    Args:
        workflow_metadata: Workflow metadata from discovery (dataclass)

    Returns:
        WorkflowMetadata Pydantic model for API response
    """
    # Convert parameters from dataclass to dict with proper field mapping
    parameters = []
    if workflow_metadata.parameters:
        for p in workflow_metadata.parameters:
            param_dict = {
                "name": p.name,
                "type": p.type,
                "required": p.required,
            }
            # Add optional fields only if they're not None
            # Note: data_provider, help_text, validation, options are form concerns,
            # not workflow concerns. Workflow parameters come from function signatures.
            if p.label is not None:
                param_dict["label"] = p.label
            if p.default_value is not None:
                param_dict["default_value"] = p.default_value
            parameters.append(param_dict)

    # Extract the relative path for display
    relative_path = _extract_relative_path(workflow_metadata.source_file_path)

    # Generate a placeholder ID for validation
    # (workflows get real IDs when saved to the database)
    workflow_id = f"pending-{workflow_metadata.name}"

    return WorkflowMetadataModel(
        id=workflow_id,
        name=workflow_metadata.name,
        description=workflow_metadata.description,
        category=workflow_metadata.category,
        tags=workflow_metadata.tags if workflow_metadata.tags is not None else [],
        parameters=parameters,
        execution_mode=workflow_metadata.execution_mode,
        # NOT `or 1800` — 0 means "no timeout" and `or` would clobber it.
        timeout_seconds=(
            workflow_metadata.timeout_seconds
            if workflow_metadata.timeout_seconds is not None
            else 1800
        ),
        retry_policy=None,
        schedule=None,
        # A pending workflow has no mode of its own yet; the platform default
        # is stored data this conversion doesn't read.
        permission_mode=DEFAULT_WORKFLOW_PERMISSION_MODE,
        endpoint_enabled=False,
        disable_global_key=False,
        public_endpoint=False,
        time_saved=workflow_metadata.time_saved or 0,
        value=workflow_metadata.value or 0.0,
        source_file_path=workflow_metadata.source_file_path,
        relative_file_path=relative_path,
        created_at=datetime.now(timezone.utc),
    )


async def validate_workflow_file(path: str, content: str | None = None):
    """
    Validate a workflow file for syntax errors, decorator issues, and Pydantic validation.

    Args:
        path: Relative workspace path to the workflow file
        content: File content (required - we no longer read from filesystem)

    Returns:
        WorkflowValidationResponse with validation results

    Note:
        Content is now required. The filesystem is no longer used for workflow
        validation - all code is stored in the database. If content is not provided,
        the function will attempt to load it from the database.
    """
    import re
    from pydantic import ValidationError
    from src.models import WorkflowValidationResponse, ValidationIssue
    from src.services.execution.module_loader import WorkflowMetadata, WorkflowParameter
    from src.services.file_storage.indexers.workflow import WorkflowIndexer
    from typing import cast
    from sqlalchemy.ext.asyncio import AsyncSession
    from src.services.execution.type_inference import VALID_PARAM_TYPES

    issues = []
    valid = True
    metadata = None

    # If content not provided, try to load from database
    if content is None:
        from src.core.database import get_db_context
        from src.services.file_storage import FileStorageService

        try:
            async with get_db_context() as db:
                service = FileStorageService(db)
                content_bytes, _ = await service.read_file(path)
                content = content_bytes.decode("utf-8")
        except FileNotFoundError:
            issues.append(ValidationIssue(
                line=None,
                message=f"File not found in database: {path}",
                severity="error"
            ))
            return WorkflowValidationResponse(valid=False, issues=issues, metadata=None)
        except Exception as e:
            issues.append(ValidationIssue(
                line=None,
                message=f"Failed to read file from database: {str(e)}",
                severity="error"
            ))
            return WorkflowValidationResponse(valid=False, issues=issues, metadata=None)

    # Validate and inspect the syntax tree without importing submitted code.
    from bifrost.decorator_validation import find_workflow_declarations, validate_python_decorators
    from bifrost.definition_validation import DefinitionValidationError
    try:
        validate_python_decorators(content, path=path)
    except DefinitionValidationError as error:
        issues.extend(
            ValidationIssue(line=issue.line, message=issue.message, severity="error")
            for issue in error.issues
        )
        return WorkflowValidationResponse(valid=False, issues=issues, metadata=None)

    tree = ast.parse(content, filename=path)
    indexer = WorkflowIndexer(cast(AsyncSession, None))
    discovered = find_workflow_declarations(tree, path=path)

    if not discovered:
        issues.append(ValidationIssue(
            line=None,
            message="No @workflow decorator found. Functions must use @workflow(...) to be discoverable.",
            severity="error",
        ))
        return WorkflowValidationResponse(valid=False, issues=issues, metadata=None)

    # Module discovery previously selected the first function by attribute name.
    node, decorator = min(discovered, key=lambda item: item[0].name)
    kwargs: dict[str, Any] = {}

    def static_value(value: ast.expr) -> Any:
        try:
            return ast.literal_eval(value)
        except (ValueError, TypeError, SyntaxError):
            return None

    def collect_keywords(mapping: ast.Dict) -> None:
        for key, value in zip(mapping.keys, mapping.values, strict=True):
            if key is None and isinstance(value, ast.Dict):
                collect_keywords(value)
            elif isinstance(key, ast.Constant) and isinstance(key.value, str):
                kwargs[key.value] = static_value(value)

    if isinstance(decorator, ast.Call):
        for keyword in decorator.keywords:
            if keyword.arg is None and isinstance(keyword.value, ast.Dict):
                collect_keywords(keyword.value)
            elif keyword.arg is not None:
                kwargs[keyword.arg] = static_value(keyword.value)
    description = kwargs.get("description")
    if description is None:
        docstring = ast.get_docstring(node)
        description = docstring.strip().split("\n")[0].strip() if docstring else ""
    positional_only = node.args.posonlyargs
    if positional_only:
        first = positional_only[0]
        annotation = first.annotation
        annotation_name = (
            annotation.value if isinstance(annotation, ast.Constant)
            else ast.unparse(annotation) if isinstance(annotation, (ast.Name, ast.Attribute))
            else None
        )
        has_context = first.arg == "context" or (
            isinstance(annotation_name, str)
            and annotation_name.rsplit(".", 1)[-1] == "ExecutionContext"
        )
        if len(positional_only) > 1 or not has_context:
            issues.append(ValidationIssue(
                line=node.lineno,
                message="Workflow inputs must support passing values by keyword.",
                severity="error",
            ))
            return WorkflowValidationResponse(valid=False, issues=issues, metadata=None)
    try:
        parameters = indexer._extract_parameters_from_ast(
            node, enum_definitions=indexer._collect_enum_definitions(tree)
        )
    except (TypeError, ValueError) as error:
        issues.append(ValidationIssue(
            line=node.lineno, message=f"Invalid parameter metadata: {error}", severity="error",
        ))
        return WorkflowValidationResponse(valid=False, issues=issues, metadata=None)
    workflow_metadata = WorkflowMetadata(
        name=kwargs.get("name") if kwargs.get("name") is not None else node.name,
        description=description if description is not None else "",
        category=kwargs.get("category", "General"),
        tags=kwargs.get("tags") if kwargs.get("tags") is not None else [],
        source_file_path=path,
        parameters=[WorkflowParameter(**param) for param in parameters],
    )

    try:
        metadata = _convert_workflow_metadata_to_model(workflow_metadata)
    except ValidationError as error:
        for detail in error.errors():
            field = ".".join(str(loc) for loc in detail["loc"])
            issues.append(ValidationIssue(
                line=node.lineno, message=f"Validation error in field '{field}': {detail['msg']}",
                severity="error",
            ))
        return WorkflowValidationResponse(valid=False, issues=issues, metadata=None)

    # Step 4: Validate workflow name pattern
    name_pattern = r"^[a-z0-9_]+$"
    if not re.match(name_pattern, workflow_metadata.name):
        issues.append(ValidationIssue(
            line=None,
            message=f"Invalid workflow name '{workflow_metadata.name}'. Name must be lowercase snake_case (only letters, numbers, underscores).",
            severity="error"
        ))
        valid = False

    # Step 5: Validate required fields
    if not workflow_metadata.description or len(workflow_metadata.description.strip()) == 0:
        issues.append(ValidationIssue(
            line=None,
            message="Workflow description is required and cannot be empty.",
            severity="error"
        ))
        valid = False

    # Step 6: Validate execution mode
    if workflow_metadata.execution_mode not in ["sync", "async"]:
        issues.append(ValidationIssue(
            line=None,
            message=f"Invalid execution mode '{workflow_metadata.execution_mode}'. Must be 'sync' or 'async'.",
            severity="error"
        ))
        valid = False

    # Step 7: Validate timeout
    if workflow_metadata.timeout_seconds is not None:
        if workflow_metadata.timeout_seconds < 0 or workflow_metadata.timeout_seconds > 86400:
            issues.append(ValidationIssue(
                line=None,
                message=f"Invalid timeout {workflow_metadata.timeout_seconds}s. Must be between 0 and 86400 seconds.",
                severity="error"
            ))
            valid = False

    # Step 8: Validate parameter types
    if workflow_metadata.parameters:
        for param in workflow_metadata.parameters:
            if param.type not in VALID_PARAM_TYPES:
                issues.append(ValidationIssue(
                    line=None,
                    message=f"Invalid parameter type '{param.type}' for parameter '{param.name}'. Must be one of: {', '.join(VALID_PARAM_TYPES)}",
                    severity="error"
                ))
                valid = False

    # Step 9: Validate Pydantic model conversion (this is what discovery endpoint does)
    try:
        metadata = _convert_workflow_metadata_to_model(workflow_metadata)
    except ValidationError as e:
        for error in e.errors():
            field = ".".join(str(loc) for loc in error["loc"])
            issues.append(ValidationIssue(
                line=None,
                message=f"Validation error in field '{field}': {error['msg']}",
                severity="error"
            ))
        valid = False

    # Step 10: Warnings for best practices
    if workflow_metadata.category == "General":
        issues.append(ValidationIssue(
            line=None,
            message="Consider specifying a category other than 'General' for better organization.",
            severity="warning"
        ))

    if not workflow_metadata.tags or len(workflow_metadata.tags) == 0:
        issues.append(ValidationIssue(
            line=None,
            message="Consider adding tags to make your workflow more discoverable.",
            severity="warning"
        ))


    return WorkflowValidationResponse(valid=valid, issues=issues, metadata=metadata)
