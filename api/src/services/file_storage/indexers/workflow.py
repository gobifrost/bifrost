"""
Workflow indexer for extracting and indexing workflows and data providers from Python files.

Handles AST-based parsing to extract metadata from @workflow, @tool, and @data_provider
decorators without importing the module.
"""

import ast
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.log_safety import log_safe
from src.models import Workflow

logger = logging.getLogger(__name__)


class WorkflowIndexer:
    """
    Indexes Python files containing workflows and data providers.

    Uses AST-based parsing to extract metadata from @workflow, @tool, and @data_provider
    decorators. Also manages deactivation protection and workflow endpoint registration.
    """

    def __init__(self, db: AsyncSession):
        """
        Initialize the workflow indexer.

        Args:
            db: Database session for querying and updating workflow records
        """
        self.db = db
        self._prefetch_cache: dict[tuple[str, str], Workflow] | None = None

    def set_prefetch_cache(self, cache: dict[tuple[str, str], Workflow]) -> None:
        """Set a prefetch cache of {(path, function_name): Workflow} to avoid per-function DB lookups."""
        self._prefetch_cache = cache

    async def extract_metadata(
        self,
        path: str,
        content: bytes,
    ) -> dict[str, Any] | None:
        """
        Extract workflow metadata from Python file content.

        This is a quick scan to detect if the file contains SDK decorators,
        used for entity type detection.

        Args:
            path: File path
            content: File content bytes

        Returns:
            Metadata dict if workflows/providers found, None otherwise
        """
        try:
            content_str = content.decode("utf-8", errors="replace")
        except Exception:
            return None

        # Fast regex check - if no decorator-like patterns, skip AST parsing
        if (
            "@workflow" not in content_str
            and "@data_provider" not in content_str
            and "@tool" not in content_str
            and "@service" not in content_str
        ):
            return None

        # AST verification - confirm decorators are actually used
        try:
            tree = ast.parse(content_str)
        except SyntaxError:
            return None

        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue

            for decorator in node.decorator_list:
                decorator_info = self._parse_decorator(decorator)
                if decorator_info:
                    decorator_name, _ = decorator_info
                    if decorator_name in ("workflow", "data_provider", "tool", "service"):
                        return {"has_decorators": True}

        return None

    async def index_python_file(
        self,
        path: str,
        content: bytes,
        cached_ast: ast.Module | None = None,
        cached_content_str: str | None = None,
    ) -> None:
        """
        Enrich existing workflow/provider records from Python file content.

        Uses AST-based parsing to extract metadata from @workflow, @tool, and
        @data_provider decorators without importing the module.

        Enrich-only: only updates existing DB records. Unregistered functions
        (no matching DB record) are skipped. Use register_workflow() to create
        new records.

        Args:
            path: File path
            content: File content bytes
            cached_ast: Pre-parsed AST tree (avoids re-parsing large files)
            cached_content_str: Pre-decoded content string (avoids re-decoding)
        """
        # Use cached values if available (avoids re-decoding/re-parsing 4MB files)
        content_str = cached_content_str or content.decode("utf-8", errors="replace")

        tree = cached_ast
        if tree is None:
            try:
                tree = ast.parse(content_str, filename=path)
            except SyntaxError as e:
                logger.warning(f"Syntax error parsing {log_safe(path)}: {log_safe(e)}")
                return

        now = datetime.now(timezone.utc)

        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue

            for decorator in node.decorator_list:
                decorator_info = self._parse_decorator(decorator)
                if not decorator_info:
                    continue

                decorator_name, kwargs = decorator_info

                if decorator_name in ("workflow", "tool", "service"):
                    if decorator_name == "tool":
                        kwargs["is_tool"] = True

                    function_name = node.name

                    # Look up existing workflow by path + function_name
                    # Use prefetch cache if available, otherwise query DB
                    if self._prefetch_cache is not None:
                        existing_workflow = self._prefetch_cache.get((path, function_name))
                    else:
                        # Include inactive rows so we can reactivate them. Scope to
                        # _repo/ rows (solution_id IS NULL): this indexer manages
                        # WORKSPACE files only — a solution-managed workflow at the
                        # same (path, function) is written solely by deploy, and
                        # without this filter scalar_one_or_none() would raise
                        # MultipleResultsFound on a _repo/+solution path collision,
                        # or touch the solution row (Codex #14).
                        stmt = select(Workflow).where(
                            Workflow.path == path,
                            Workflow.function_name == function_name,
                            Workflow.solution_id.is_(None),
                        )
                        result = await self.db.execute(stmt)
                        existing_workflow = result.scalar_one_or_none()

                    if not existing_workflow:
                        # Not registered — skip. Use register_workflow() to register.
                        logger.debug(
                            f"Skipping unregistered function {log_safe(function_name)} in {log_safe(path)}"
                        )
                        continue

                    workflow_uuid = existing_workflow.id

                    # Get workflow name from decorator or function name
                    workflow_name = kwargs.get("name") or node.name

                    # Track description source: decorator kwarg vs docstring
                    decorator_description = kwargs.get("description")
                    docstring_description = None
                    if decorator_description is None:
                        docstring = ast.get_docstring(node)
                        if docstring:
                            docstring_description = docstring.strip().split("\n")[0].strip()

                    is_tool = kwargs.get("is_tool", False)
                    if decorator_name == "service":
                        workflow_type = "service"
                    else:
                        workflow_type = "tool" if is_tool else "workflow"
                    parameters_schema = self._extract_parameters_from_ast(node)

                    # Service lifecycle sync: service rows ensure a definition
                    # (covering every write path — API, git sync, deploy — not
                    # just explicit registration) and pin the source revision
                    # that Slice 3 compares at launch. Rows converting away
                    # from service keep history but are parked.
                    if workflow_type == "service" or existing_workflow.type == "service":
                        from src.services.service_lifecycle import (
                            note_source_revision,
                            sync_definition_for_registration,
                        )

                        synced_row = existing_workflow
                        synced_row.type = workflow_type
                        definition = await sync_definition_for_registration(
                            self.db, synced_row, created_by="system:indexer"
                        )
                        if workflow_type == "service" and definition is not None:
                            import hashlib

                            await note_source_revision(
                                self.db,
                                definition,
                                hashlib.sha256(content_str.encode()).hexdigest(),
                            )

                    # Only update code-derived fields and valid decorator params.
                    # Operational settings (execution_mode, timeout_seconds,
                    # endpoint_enabled, allowed_methods, time_saved, value,
                    # tool_description) are API/UI-only — never set from code.
                    was_inactive = not existing_workflow.is_active

                    update_values: dict[str, Any] = {
                        "function_name": function_name,
                        "path": path,
                        "parameters_schema": parameters_schema,
                        "type": workflow_type,
                        "is_active": True,
                        "is_orphaned": False,
                        "last_seen_at": now,
                        "updated_at": now,
                    }

                    # name/description/category/tags: only set initial values
                    # (when DB field is NULL). YAML manifest and UI edits are
                    # the source of truth — the indexer never overwrites them.
                    if existing_workflow.name is None:
                        update_values["name"] = workflow_name
                    if existing_workflow.description is None:
                        initial_desc = decorator_description or docstring_description
                        if initial_desc:
                            update_values["description"] = initial_desc

                    if existing_workflow.category is None or existing_workflow.category == "General":
                        code_category = kwargs.get("category", "General")
                        if code_category != "General":
                            update_values["category"] = code_category

                    if not existing_workflow.tags:
                        tags_from_decorator = kwargs.get("tags")
                        if tags_from_decorator:
                            update_values["tags"] = tags_from_decorator

                    if was_inactive:
                        logger.info(f"Reactivating workflow: {log_safe(workflow_name)} ({log_safe(function_name)}) from {log_safe(path)}")

                    # Enrich existing record with content-derived fields
                    stmt = (
                        update(Workflow)
                        .where(Workflow.id == workflow_uuid)
                        .values(**update_values)
                    )
                    await self.db.execute(stmt)
                    logger.debug(f"Enriched workflow: {log_safe(workflow_name)} ({log_safe(function_name)}) from {log_safe(path)}")

                    # Re-fetch to get merged DB values (decorator + API settings)
                    result = await self.db.execute(
                        select(Workflow).where(Workflow.id == workflow_uuid)
                    )
                    workflow = result.scalar_one()

                    # Refresh endpoint registration if endpoint_enabled.
                    # Services are never endpoint-executable (repository guards
                    # reject them), so they never refresh dynamic routes.
                    if workflow.endpoint_enabled and workflow.type != "service":
                        await self.refresh_workflow_endpoint(workflow)

                    # Update Redis caches with merged values from DB
                    try:
                        from src.core.redis_client import get_redis_client
                        redis_client = get_redis_client()
                        await redis_client.invalidate_endpoint_workflow_cache(str(workflow_uuid))
                        await redis_client.set_workflow_metadata_cache(
                            workflow_id=str(workflow_uuid),
                            name=workflow.name,
                            file_path=workflow.path,
                            timeout_seconds=workflow.timeout_seconds,
                            time_saved=workflow.time_saved,
                            value=workflow.value,
                            execution_mode=workflow.execution_mode,
                            type=workflow.type or "workflow",
                        )
                    except Exception as e:
                        logger.warning(f"Failed to update caches for workflow {log_safe(workflow_name)}: {log_safe(e)}")

                elif decorator_name == "data_provider":
                    provider_name = kwargs.get("name") or node.name
                    function_name = node.name

                    # Look up existing data_provider — use prefetch cache if available
                    if self._prefetch_cache is not None:
                        existing_dp = self._prefetch_cache.get((path, function_name))
                    else:
                        # Include inactive for reactivation; _repo/-scoped — a
                        # solution data_provider at the same path is deploy-owned
                        # (Codex #14), and the bare query would otherwise raise
                        # MultipleResultsFound on a collision.
                        stmt = select(Workflow).where(
                            Workflow.path == path,
                            Workflow.function_name == function_name,
                            Workflow.solution_id.is_(None),
                        )
                        result = await self.db.execute(stmt)
                        existing_dp = result.scalar_one_or_none()

                    if not existing_dp:
                        logger.debug(
                            f"Skipping unregistered data_provider {log_safe(function_name)} in {log_safe(path)}"
                        )
                        continue

                    parameters_schema = self._extract_parameters_from_ast(node)

                    if not existing_dp.is_active:
                        logger.info(f"Reactivating data provider: {log_safe(provider_name)} ({log_safe(function_name)}) from {log_safe(path)}")

                    # Only update code-derived fields and valid decorator params.
                    # Operational settings (timeout_seconds, cache_ttl_seconds)
                    # are API/UI-only — never set from code.
                    dp_update_values: dict[str, Any] = {
                        "parameters_schema": parameters_schema,
                        "type": "data_provider",
                        "is_active": True,
                        "is_orphaned": False,
                        "last_seen_at": now,
                        "updated_at": now,
                    }

                    # name/description/category/tags: only set initial values
                    # (when DB field is NULL). YAML manifest and UI edits are
                    # the source of truth — the indexer never overwrites them.
                    if existing_dp.name is None:
                        dp_update_values["name"] = provider_name
                    if existing_dp.description is None:
                        desc = kwargs.get("description")
                        if desc:
                            dp_update_values["description"] = desc

                    if existing_dp.category is None or existing_dp.category == "General":
                        code_category = kwargs.get("category", "General")
                        if code_category != "General":
                            dp_update_values["category"] = code_category

                    if not existing_dp.tags:
                        tags_from_decorator = kwargs.get("tags")
                        if tags_from_decorator:
                            dp_update_values["tags"] = tags_from_decorator

                    stmt = (
                        update(Workflow)
                        .where(Workflow.id == existing_dp.id)
                        .values(**dp_update_values)
                    )
                    await self.db.execute(stmt)
                    logger.debug(f"Enriched data provider: {log_safe(provider_name)} ({log_safe(function_name)}) from {log_safe(path)}")

        # Note: workspace_files update removed — file_index is the sole search index.
        # Entity type/ID routing is handled by path conventions, not DB columns.

    async def refresh_workflow_endpoint(self, workflow: Workflow) -> None:
        """
        Refresh the dynamic endpoint registration for an endpoint-enabled workflow.

        This is called when a workflow with endpoint_enabled=True is indexed,
        allowing live updates to the OpenAPI spec without restarting the API.

        Args:
            workflow: The Workflow ORM model that was just indexed
        """
        try:
            from src.services.openapi_endpoints import refresh_workflow_endpoint
            from src.main import app

            refresh_workflow_endpoint(app, workflow)
            logger.info(f"Refreshed endpoint for workflow: {log_safe(workflow.name)}")
        except ImportError:
            # App not fully initialized yet (during startup)
            pass
        except Exception as e:
            # Log but don't fail the file write
            logger.warning(f"Failed to refresh endpoint for {log_safe(workflow.name)}: {log_safe(e)}")

    # ==================== AST PARSING HELPERS ====================

    def _parse_decorator(self, decorator: ast.AST) -> tuple[str, dict[str, Any]] | None:
        """
        Parse a decorator AST node to extract name and keyword arguments.

        Returns:
            Tuple of (decorator_name, kwargs_dict) or None if not a workflow/provider decorator
        """
        # Handle @workflow (no parentheses)
        if isinstance(decorator, ast.Name):
            if decorator.id in ("workflow", "tool", "data_provider", "service"):
                return decorator.id, {}
            return None

        # Handle @workflow(...) (with parentheses)
        if isinstance(decorator, ast.Call):
            if isinstance(decorator.func, ast.Name):
                decorator_name = decorator.func.id
            elif isinstance(decorator.func, ast.Attribute):
                # Handle module.workflow (e.g., bifrost.workflow)
                decorator_name = decorator.func.attr
            else:
                return None

            if decorator_name not in ("workflow", "tool", "data_provider", "service"):
                return None

            # Extract keyword arguments
            kwargs = {}
            for keyword in decorator.keywords:
                if keyword.arg:
                    value = self._ast_value_to_python(keyword.value)
                    if value is not None:
                        kwargs[keyword.arg] = value

            return decorator_name, kwargs

        return None

    def extract_parameters_from_source(
        self,
        source: str | bytes,
        function_name: str,
        *,
        path: str = "<workflow>",
    ) -> list[dict[str, Any]] | None:
        """Extract one function's parameter contract without writing to the DB.

        ``None`` means the source could not be parsed or did not define the
        requested function. An empty list is a complete zero-argument contract.
        Solution deploy uses this same AST path as workspace indexing so both
        ownership tiers advertise identical tools.
        """
        content_str = (
            source.decode("utf-8", errors="replace")
            if isinstance(source, bytes)
            else source
        )
        try:
            tree = ast.parse(content_str, filename=path)
        except SyntaxError as exc:
            logger.warning(
                "Syntax error extracting workflow parameters from %s: %s",
                log_safe(path),
                log_safe(exc),
            )
            return None

        enum_definitions = self._collect_enum_definitions(tree)

        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == function_name
            ):
                return self._extract_parameters_from_ast(
                    node,
                    enum_definitions=enum_definitions,
                )
        return None

    def _ast_value_to_python(self, node: ast.AST) -> Any:
        """Convert an AST node to a Python value."""
        if isinstance(node, ast.Constant):
            return node.value
        elif isinstance(node, ast.List):
            return [self._ast_value_to_python(elt) for elt in node.elts]
        elif isinstance(node, ast.Dict):
            return {
                self._ast_value_to_python(k): self._ast_value_to_python(v)
                for k, v in zip(node.keys, node.values)
                if k is not None
            }
        elif isinstance(node, ast.Name):
            # Handle True, False, None
            if node.id == "True":
                return True
            elif node.id == "False":
                return False
            elif node.id == "None":
                return None
        return None

    @staticmethod
    def _static_parameter_default(node: ast.expr | None) -> Any:
        """Return a literal default only when it can be stored in the parameter schema."""
        if node is None:
            return None
        try:
            value = ast.literal_eval(node)
        except ValueError:
            # Dynamic defaults are evaluated only by the workflow runtime.
            return None
        try:
            json.dumps(value, allow_nan=False)
        except (TypeError, ValueError):
            # The runtime can still use defaults the JSON schema cannot store.
            return None
        return value

    def _extract_parameters_from_ast(
        self,
        func_node: ast.FunctionDef | ast.AsyncFunctionDef,
        *,
        enum_definitions: dict[str, list[Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """
        Extract parameter metadata from function definition AST.

        Returns list of parameter dicts with: name, type, required, label, default_value
        """
        parameters: list[dict[str, Any]] = []
        args = func_node.args

        positional = [*args.posonlyargs, *args.args]
        defaults: list[ast.expr | None] = [None] * (len(positional) - len(args.defaults))
        defaults.extend(args.defaults)
        # Match defaults across the full signature before omitting inputs that
        # the execution engine cannot supply by keyword.
        arguments = list(zip(positional, defaults, strict=True))[len(args.posonlyargs):]
        arguments.extend(zip(args.kwonlyargs, args.kw_defaults, strict=True))

        for arg, default_node in arguments:
            param_name = arg.arg

            # Skip 'self', 'cls', and context parameters
            if param_name in ("self", "cls", "context"):
                continue

            # Skip ExecutionContext parameter (by annotation)
            if arg.annotation:
                annotation_str = self._annotation_to_string(arg.annotation)
                if "ExecutionContext" in annotation_str:
                    continue

            # Determine if parameter has a default
            has_default = default_node is not None

            # Get default value
            default_value = self._static_parameter_default(default_node)

            # Determine type from annotation
            ui_type = "string"
            is_optional = has_default
            options = None
            python_type = "Any"
            json_schema: dict[str, Any] | None = None
            if arg.annotation:
                ui_type = self._annotation_to_ui_type(
                    arg.annotation,
                    enum_definitions=enum_definitions,
                )
                is_optional = is_optional or self._is_optional_annotation(arg.annotation)
                options = self._extract_literal_options(
                    arg.annotation,
                    enum_definitions=enum_definitions,
                )
                python_type = self._annotation_to_string(arg.annotation)
                json_schema = self._annotation_to_json_schema(
                    arg.annotation,
                    enum_definitions=enum_definitions,
                )

            # Generate label from parameter name
            label = re.sub(r"([a-z])([A-Z])", r"\1 \2", param_name.replace("_", " ")).title()

            param_meta = {
                "name": param_name,
                "type": ui_type,
                "required": not is_optional,
                "label": label,
                "python_type": python_type,
                "json_schema": json_schema or {"type": "string"},
            }

            if default_value is not None:
                param_meta["default_value"] = default_value

            if options:
                param_meta["options"] = options

            parameters.append(param_meta)

        return parameters

    def _annotation_to_string(self, annotation: ast.AST) -> str:
        """Convert annotation AST to string representation."""
        if isinstance(annotation, ast.Name):
            return annotation.id
        if isinstance(annotation, ast.Constant):
            return repr(annotation.value) if annotation.value is not None else "None"
        if isinstance(annotation, ast.Attribute):
            return f"{self._annotation_to_string(annotation.value)}.{annotation.attr}"
        if isinstance(annotation, ast.Subscript):
            base = self._annotation_to_string(annotation.value)
            parts = self._annotation_slice_to_strings(annotation.slice)
            return f"{base}[{', '.join(parts)}]" if parts else f"{base}[]"
        if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
            # Python 3.10+ union syntax: str | None
            left = self._annotation_to_string(annotation.left)
            right = self._annotation_to_string(annotation.right)
            return f"{left} | {right}"
        return ""

    def _annotation_slice_to_strings(self, slice_node: ast.AST) -> list[str]:
        if isinstance(slice_node, ast.Tuple):
            return [self._annotation_to_string(elt) for elt in slice_node.elts]
        return [self._annotation_to_string(slice_node)]

    def _collect_enum_definitions(self, tree: ast.Module) -> dict[str, list[Any]]:
        """Collect local Enum/StrEnum/IntEnum classes and their member values."""
        enum_definitions: dict[str, list[Any]] = {}

        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            if not self._class_inherits_enum(node):
                continue

            values = self._extract_enum_values(node)
            if values:
                enum_definitions[node.name] = values

        return enum_definitions

    def _class_inherits_enum(self, class_node: ast.ClassDef) -> bool:
        enum_base_names = {"Enum", "StrEnum", "IntEnum"}
        for base in class_node.bases:
            base_name = self._annotation_to_string(base)
            if base_name.rsplit(".", 1)[-1] in enum_base_names:
                return True
        return False

    def _extract_enum_values(self, class_node: ast.ClassDef) -> list[Any]:
        values: list[Any] = []

        for stmt in class_node.body:
            value_node: ast.AST | None = None
            member_name: str | None = None

            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target = stmt.targets[0]
                if isinstance(target, ast.Name):
                    member_name = target.id
                    value_node = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                member_name = stmt.target.id
                value_node = stmt.value

            if not member_name or member_name.startswith("_") or value_node is None:
                continue

            value = self._ast_value_to_python(value_node)
            if value is not None:
                values.append(value)

        return values

    def _enum_values_for_annotation(
        self,
        annotation: ast.AST,
        enum_definitions: dict[str, list[Any]] | None,
    ) -> list[Any] | None:
        if not enum_definitions:
            return None

        annotation_name = self._annotation_to_string(annotation)
        if annotation_name in enum_definitions:
            return enum_definitions[annotation_name]

        short_name = annotation_name.rsplit(".", 1)[-1]
        return enum_definitions.get(short_name)

    def _enum_json_type(self, values: list[Any]) -> str | None:
        """Return a JSON Schema primitive type when all enum values agree."""

        value_types: set[str] = set()
        for value in values:
            if isinstance(value, str):
                value_types.add("string")
            elif isinstance(value, bool):
                value_types.add("boolean")
            elif isinstance(value, int):
                value_types.add("integer")
            elif isinstance(value, float):
                value_types.add("number")
            else:
                return None
        return next(iter(value_types)) if len(value_types) == 1 else None

    def _annotation_to_ui_type(
        self,
        annotation: ast.AST,
        *,
        enum_definitions: dict[str, list[Any]] | None = None,
    ) -> str:
        """Convert annotation AST to UI type string."""
        type_mapping = {
            "str": "string",
            "int": "int",
            "float": "float",
            "bool": "bool",
            "list": "list",
            "dict": "json",
        }

        if isinstance(annotation, ast.Name):
            enum_values = self._enum_values_for_annotation(annotation, enum_definitions)
            if enum_values is not None:
                return {
                    "boolean": "bool",
                    "integer": "int",
                    "number": "float",
                    "string": "string",
                }.get(self._enum_json_type(enum_values), "json")
            return type_mapping.get(annotation.id, "json")

        elif isinstance(annotation, ast.Subscript):
            # Handle list[str], dict[str, Any], Literal[...], etc.
            if isinstance(annotation.value, ast.Name):
                base_type = annotation.value.id
                if base_type == "list":
                    return "list"
                elif base_type == "dict":
                    return "json"
                elif base_type == "Optional":
                    # Optional[str] -> string
                    inner = self._annotation_to_ui_type(
                        annotation.slice,
                        enum_definitions=enum_definitions,
                    )
                    return inner
                elif base_type == "Union":
                    return self._annotation_to_ui_type(
                        annotation.slice.elts[0] if isinstance(annotation.slice, ast.Tuple) and annotation.slice.elts else annotation.slice,
                        enum_definitions=enum_definitions,
                    )
                elif base_type == "Literal":
                    # Literal["a", "b"] -> infer type from values
                    return self._infer_literal_type(annotation.slice)
            if isinstance(annotation.value, ast.Attribute) and annotation.value.attr == "Literal":
                return self._infer_literal_type(annotation.slice)

        elif isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
            # str | None -> string
            left_type = self._annotation_to_ui_type(
                annotation.left,
                enum_definitions=enum_definitions,
            )
            return left_type

        return "json"

    def _annotation_to_json_schema(
        self,
        annotation: ast.AST,
        *,
        enum_definitions: dict[str, list[Any]] | None = None,
    ) -> dict[str, Any]:
        """Convert annotation AST to a JSON Schema fragment."""
        if isinstance(annotation, ast.Name):
            enum_values = self._enum_values_for_annotation(annotation, enum_definitions)
            if enum_values is not None:
                schema: dict[str, Any] = {"enum": enum_values}
                json_type = self._enum_json_type(enum_values)
                if json_type is not None:
                    schema["type"] = json_type
                return schema
            if annotation.id == "Any":
                return {}
            if annotation.id == "str":
                return {"type": "string"}
            if annotation.id == "int":
                return {"type": "integer"}
            if annotation.id == "float":
                return {"type": "number"}
            if annotation.id == "bool":
                return {"type": "boolean"}
            if annotation.id == "list":
                return {"type": "array", "items": {}}
            if annotation.id == "dict":
                return {"type": "object", "additionalProperties": True}
            if annotation.id == "None":
                return {"type": "null"}
            return {"type": "object"}

        if isinstance(annotation, ast.Constant):
            if annotation.value is None:
                return {"type": "null"}
            if isinstance(annotation.value, str):
                return {"type": "string"}
            if isinstance(annotation.value, bool):
                return {"type": "boolean"}
            if isinstance(annotation.value, int):
                return {"type": "integer"}
            if isinstance(annotation.value, float):
                return {"type": "number"}
            return {}

        if isinstance(annotation, ast.Attribute):
            if self._annotation_to_string(annotation).endswith(".Any"):
                return {}
            return {"type": "object"}

        if isinstance(annotation, ast.Subscript):
            base_name = self._annotation_to_string(annotation.value)
            if base_name.endswith(".Literal") or base_name == "Literal":
                values = self._literal_values(annotation.slice)
                schema = {"enum": values}
                if values:
                    first_val = values[0]
                    if isinstance(first_val, str):
                        schema["type"] = "string"
                    elif isinstance(first_val, bool):
                        schema["type"] = "boolean"
                    elif isinstance(first_val, int):
                        schema["type"] = "integer"
                    elif isinstance(first_val, float):
                        schema["type"] = "number"
                return schema
            if base_name.endswith("Optional") or base_name == "Optional":
                return self._annotation_to_json_schema(
                    annotation.slice,
                    enum_definitions=enum_definitions,
                )
            if base_name.endswith("Union") or base_name == "Union":
                if isinstance(annotation.slice, ast.Tuple):
                    non_none = [
                        elt for elt in annotation.slice.elts
                        if self._annotation_to_string(elt) != "None"
                    ]
                    if len(non_none) == 1:
                        return self._annotation_to_json_schema(
                            non_none[0],
                            enum_definitions=enum_definitions,
                        )
                    if non_none:
                        return {
                            "anyOf": [
                                self._annotation_to_json_schema(
                                    elt,
                                    enum_definitions=enum_definitions,
                                )
                                for elt in non_none
                            ]
                        }
                return self._annotation_to_json_schema(
                    annotation.slice,
                    enum_definitions=enum_definitions,
                )
            if base_name.endswith("list") or base_name == "list":
                item_node = annotation.slice
                if isinstance(item_node, ast.Tuple):
                    item_node = item_node.elts[0] if item_node.elts else item_node
                return {
                    "type": "array",
                    "items": self._annotation_to_json_schema(
                        item_node,
                        enum_definitions=enum_definitions,
                    ),
                }
            if base_name.endswith("dict") or base_name == "dict":
                value_node = None
                if isinstance(annotation.slice, ast.Tuple):
                    if len(annotation.slice.elts) >= 2:
                        value_node = annotation.slice.elts[1]
                elif not isinstance(annotation.slice, ast.Name):
                    value_node = annotation.slice
                schema: dict[str, Any] = {"type": "object", "additionalProperties": True}
                if value_node is not None:
                    value_schema = self._annotation_to_json_schema(
                        value_node,
                        enum_definitions=enum_definitions,
                    )
                    if value_schema:
                        schema["additionalProperties"] = value_schema
                return schema

        if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
            left = self._annotation_to_json_schema(
                annotation.left,
                enum_definitions=enum_definitions,
            )
            right = self._annotation_to_json_schema(
                annotation.right,
                enum_definitions=enum_definitions,
            )
            if self._annotation_to_string(annotation.left) == "None":
                return right
            if self._annotation_to_string(annotation.right) == "None":
                return left
            return {"anyOf": [left, right]}

        return {"type": "object"}

    def _literal_values(self, slice_node: ast.AST) -> list[Any]:
        if isinstance(slice_node, ast.Tuple):
            return [
                value
                for value in (self._ast_value_to_python(elt) for elt in slice_node.elts)
                if value is not None
            ]
        value = self._ast_value_to_python(slice_node)
        return [value] if value is not None else []

    def _infer_literal_type(self, slice_node: ast.AST) -> str:
        """Infer UI type from Literal values."""
        # Get the first value from the Literal
        values = self._literal_values(slice_node)
        if not values:
            return "string"
        first_val = values[0]

        if isinstance(first_val, str):
            return "string"
        if isinstance(first_val, bool):
            return "bool"
        if isinstance(first_val, int):
            return "int"
        if isinstance(first_val, float):
            return "float"
        return "string"

    def _extract_literal_options(
        self,
        annotation: ast.AST,
        *,
        enum_definitions: dict[str, list[Any]] | None = None,
    ) -> list[dict[str, str]] | None:
        """Extract options from Literal type annotation."""
        enum_values = self._enum_values_for_annotation(annotation, enum_definitions)
        if enum_values is not None:
            return [{"label": str(value), "value": str(value)} for value in enum_values]

        if not isinstance(annotation, ast.Subscript):
            return None
        base_name = self._annotation_to_string(annotation.value)
        if base_name != "Literal" and not base_name.endswith(".Literal"):
            return None

        # Get values from the Literal
        values = [
            {"label": str(value), "value": str(value)}
            for value in self._literal_values(annotation.slice)
        ]

        return values if values else None

    def _is_optional_annotation(self, annotation: ast.AST) -> bool:
        """Check if annotation represents an optional type."""
        if isinstance(annotation, ast.Subscript):
            if isinstance(annotation.value, ast.Name):
                if annotation.value.id == "Optional":
                    return True

        elif isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
            # Check for str | None pattern
            right_str = self._annotation_to_string(annotation.right)
            left_str = self._annotation_to_string(annotation.left)
            if right_str == "None" or left_str == "None":
                return True

        return False

    async def delete_workflows_for_file(self, path: str) -> int:
        """
        Soft-delete all workflows associated with a file.

        Uses UPDATE (is_active=False, is_orphaned=True) instead of DELETE to avoid
        deadlocks with concurrent INSERT...ON CONFLICT indexing operations.

        Called when a file is deleted to clean up workflow records from the database.

        Args:
            path: File path that was deleted

        Returns:
            Number of workflows soft-deleted
        """
        # Scope to _repo/ rows (solution_id IS NULL): deleting a WORKSPACE file
        # must never deactivate a solution-managed workflow that happens to share
        # the path — solution rows are written only by deploy (Codex #14).
        #
        # Park service definitions first so a live attempt is asked to stop
        # promptly (the claim join on type/is_active is the ultimate guard).
        affected = await self.db.execute(
            select(Workflow.id).where(
                Workflow.path == path,
                Workflow.is_active == True,  # noqa: E712
                Workflow.solution_id.is_(None),
                Workflow.type == "service",
            )
        )
        affected_ids = list(affected.scalars().all())
        if affected_ids:
            from src.services.service_lifecycle import park_definitions_for_workflows

            await park_definitions_for_workflows(
                self.db, affected_ids, reason="source file deleted"
            )
        stmt = (
            update(Workflow)
            .where(
                Workflow.path == path,
                Workflow.is_active == True,  # noqa: E712
                Workflow.solution_id.is_(None),
            )
            .values(
                is_active=False,
                is_orphaned=True,
                updated_at=datetime.now(timezone.utc),
            )
        )
        result = await self.db.execute(stmt)
        count = result.rowcount if result.rowcount else 0

        if count > 0:
            logger.info(f"Soft-deleted {count} workflow(s) for deleted file: {log_safe(path)}")

        return count
