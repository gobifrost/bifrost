"""Parse Bifrost decorators from Python source without importing it."""

import ast
from typing import Any

_BIFROST_DECORATORS = ("workflow", "tool", "data_provider", "service")


def parse_decorator(decorator: ast.AST) -> tuple[str, dict[str, Any]] | None:
    """
    Return a Bifrost decorator's name and literal keyword arguments.

    Accepts ``@workflow``, ``@workflow(...)`` and ``@bifrost.workflow(...)``.
    Any other decorator returns None. Keywords whose value is None or not a
    literal are left out, so callers fall back to their own default.
    """
    if isinstance(decorator, ast.Name):
        if decorator.id in _BIFROST_DECORATORS:
            return decorator.id, {}
        return None

    if not isinstance(decorator, ast.Call):
        return None

    if isinstance(decorator.func, ast.Name):
        name = decorator.func.id
    elif isinstance(decorator.func, ast.Attribute):
        name = decorator.func.attr
    else:
        return None

    if name not in _BIFROST_DECORATORS:
        return None

    kwargs = {}
    for keyword in decorator.keywords:
        if keyword.arg:
            value = ast_value_to_python(keyword.value)
            if value is not None:
                kwargs[keyword.arg] = value
    return name, kwargs


def ast_value_to_python(node: ast.AST) -> Any:
    """Convert a literal AST node to its Python value, or None if it is not a literal."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.List):
        return [ast_value_to_python(elt) for elt in node.elts]
    if isinstance(node, ast.Dict):
        return {
            ast_value_to_python(k): ast_value_to_python(v)
            for k, v in zip(node.keys, node.values)
            if k is not None
        }
    return None
