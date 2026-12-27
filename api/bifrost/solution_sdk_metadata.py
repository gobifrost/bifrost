"""Discovery and validation for portable Solution Python SDK exports.

The descriptor declares a small, explicit public surface.  This module turns
that declaration and the deployed Python source into metadata without importing
untrusted Solution code.
"""

from __future__ import annotations

import ast
import hashlib
import keyword
import re
from pathlib import PurePosixPath
from typing import Mapping


_NON_IDENTIFIER = re.compile(r"[^A-Za-z0-9_]+")
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def normalize_module_name(value: str) -> str:
    """Return the canonical Python snake-case module name for a Solution slug."""
    normalized = _CAMEL_BOUNDARY.sub("_", value.strip())
    normalized = _NON_IDENTIFIER.sub("_", normalized).strip("_").lower()
    if normalized and (normalized[0].isdigit() or keyword.iskeyword(normalized)):
        normalized = f"solution_{normalized}"
    if not normalized or not normalized.isidentifier() or keyword.iskeyword(normalized):
        raise ValueError("module_name must normalize to a valid Python identifier")
    return normalized


def validate_module_name(value: str) -> str:
    """Validate an explicit SDK module or export namespace name."""
    if not value or not value.isidentifier() or keyword.iskeyword(value):
        raise ValueError("module_name must be a valid Python identifier")
    return value


def validate_sdk_exports(exports: Mapping[str, str]) -> dict[str, str]:
    """Validate descriptor SDK exports and return a detached normalized mapping."""
    validated: dict[str, str] = {}
    paths: set[str] = set()
    for module, path in exports.items():
        validate_module_name(module)
        if not isinstance(path, str):
            raise ValueError(f"exports.{module} must be a Python source path")
        candidate = PurePosixPath(path)
        if (
            not path
            or candidate.is_absolute()
            or candidate.suffix != ".py"
            or any(part in ("", ".", "..") for part in candidate.parts)
            or any(
                not part.isidentifier() or keyword.iskeyword(part)
                for part in (*candidate.parts[:-1], candidate.stem)
            )
        ):
            raise ValueError(
                f"exports.{module} must be a relative, importable Python source path"
            )
        canonical_path = candidate.as_posix()
        if canonical_path in paths:
            raise ValueError(f"exports maps multiple modules to {canonical_path!r}")
        paths.add(canonical_path)
        validated[module] = canonical_path
    return validated


def _export_sensitive_fields(decorator: ast.expr) -> tuple[str, ...] | None:
    """Return explicitly declared sensitive argument names for ``@export``."""
    if isinstance(decorator, ast.Name) and decorator.id == "export":
        return ()
    if not (
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Name)
        and decorator.func.id == "export"
    ):
        return None
    if decorator.args or any(keyword.arg != "sensitive" for keyword in decorator.keywords):
        raise ValueError("@export only accepts the sensitive keyword argument")
    if len(decorator.keywords) > 1:
        raise ValueError("@export may specify sensitive only once")
    if not decorator.keywords:
        return ()
    value = decorator.keywords[0].value
    if not isinstance(value, (ast.List, ast.Tuple)):
        raise ValueError("@export sensitive must be a tuple or list of argument names")
    fields: list[str] = []
    for item in value.elts:
        if not isinstance(item, ast.Constant) or not isinstance(item.value, str):
            raise ValueError("@export sensitive must contain argument names")
        fields.append(item.value)
    if len(fields) != len(set(fields)):
        raise ValueError("@export sensitive contains duplicate argument names")
    return tuple(fields)


def _signature(function: ast.AsyncFunctionDef) -> str:
    # Never publish default values through the catalog or generated stubs.
    function.args.defaults = [ast.Constant(value=Ellipsis) for _ in function.args.defaults]
    function.args.kw_defaults = [
        ast.Constant(value=Ellipsis) if default is not None else None
        for default in function.args.kw_defaults
    ]
    signature = f"({ast.unparse(function.args)})"
    if function.returns is not None:
        signature += f" -> {ast.unparse(function.returns)}"
    return signature


def build_sdk_metadata(
    *,
    module_name: str,
    exports: Mapping[str, str],
    python_files: Mapping[str, str],
) -> tuple[dict[str, dict[str, dict[str, object]]], dict[str, str]]:
    """Discover declared ``@export async`` functions and source pins.

    Metadata is derived solely from ASTs, never imported Python.  Every deployed
    Python file is hashed so generated SDK bindings can pin the exact complete
    source set that produced their advertised exports.
    """
    validate_module_name(module_name)
    declared_exports = validate_sdk_exports(exports)
    hashes = {
        path: hashlib.sha256(source.encode("utf-8")).hexdigest()
        for path, source in sorted(python_files.items())
    }
    metadata: dict[str, dict[str, dict[str, object]]] = {}
    for module, path in sorted(declared_exports.items()):
        source = python_files.get(path)
        if source is None:
            raise ValueError(f"exports.{module} points to missing Python source {path!r}")
        try:
            tree = ast.parse(source, filename=path)
        except SyntaxError as exc:
            raise ValueError(f"exports.{module} has invalid Python source {path!r}") from exc
        functions: dict[str, dict[str, object]] = {}
        for statement in tree.body:
            if not isinstance(statement, ast.AsyncFunctionDef):
                continue
            sensitive: tuple[str, ...] | None = None
            for decorator in statement.decorator_list:
                declared = _export_sensitive_fields(decorator)
                if declared is not None:
                    sensitive = declared
                    break
            if sensitive is None:
                continue
            params = statement.args
            names = {arg.arg for arg in (*params.posonlyargs, *params.args, *params.kwonlyargs)}
            if set(sensitive) - names:
                raise ValueError(f"exports.{module} declares an unknown sensitive argument")
            if statement.name.startswith("_"):
                raise ValueError("Exported function names cannot start with an underscore")
            if statement.name in functions:
                raise ValueError(
                    f"exports.{module} has duplicate exported function {statement.name!r}"
                )
            entry: dict[str, object] = {
                "path": path,
                "signature": _signature(statement),
                "description": ast.get_docstring(statement) or "",
            }
            if sensitive:
                entry["sensitive"] = list(sensitive)
            functions[statement.name] = entry
        metadata[module] = functions
    return metadata, hashes
