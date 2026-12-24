"""Tests for the R2a-1 access list.

Proves the access list is complete (every REST route, WebSocket route, and
MCP tool has exactly one entry, and no entry points at a route/tool that no
longer exists), that each entry's ``current_gate`` matches ONLY what the
route's dependency tree mechanically enforces today (never narrowed by an
inline check — that's ``inline_checks``' job), that every ``inline_checks``
token is actually reachable from the handler's source, that entries naming
a permission are internally consistent and agree with the operation
catalog, that MCP tools inherit their bound REST route's entry,
that every route/tool admitting provider-org non-admins beyond a customer
member (``engine_or_bypass`` gate, or a ``has_scope_bypass``/
``mcp_write_scope_bypass`` inline check) records an ``intended_change``,
that the generated JSON projection is fresh, and that no write route in the
personal/own_private_agent classes has snuck onto a platform-managed
entity outside the reviewed allow-list.
"""

from __future__ import annotations

import ast
import functools
import importlib
import importlib.util
import inspect
import pkgutil
import re
import subprocess
import sys
import textwrap
import types
import typing
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from starlette.routing import WebSocketRoute

from shared.builtin_roles import PLATFORM_OPERATOR_PERMISSIONS, USER_BASE_PERMISSIONS
from src.core import auth as auth_mod
from src.main import app
from src.models.contracts.access_list import (
    INLINE_CHECK_TOKENS,
    AccessClass,
    AccessEntry,
    CurrentGate,
    InlineEffect,
)
from src.models.contracts.permissions import parse_permission
from src.services.access_list import ACCESS_LIST
from src.services.authorization import enforce
from src.services.authorization import tokens as tokens_mod
from src.services.mcp_server.server import get_system_tools
from src.services.operation_catalog import OPERATION_CATALOG

_API_ROOT = Path(__file__).resolve().parents[2]

# The dependency-tree functions that fully define `current_gate`. Matched by
# identity, never by name-in-string.
_GATE_FUNCS = {
    auth_mod.get_current_user: CurrentGate.AUTHENTICATED,
    auth_mod.get_current_active_user: CurrentGate.AUTHENTICATED,
    auth_mod.get_original_human_user: CurrentGate.AUTHENTICATED,
    auth_mod.get_execution_context: CurrentGate.AUTHENTICATED,
}

# JWT/token-minting helpers embed principal fields (is_superuser, ...) as
# claims, not as authorization checks — excluded from the inline-check scan
# so claim construction isn't mistaken for a check.
_NOISE_FUNC_NAMES = {
    "create_access_token",
    "create_embed_access_token",
    "decode_token",
}

# The two tokens that specifically indicate a provider-org bypass (as
# opposed to a platform-admin-only check): calling has_scope_bypass or
# mcp_write_scope_bypass admits a provider-org non-admin, not just a true
# platform admin.
_PROVIDER_BYPASS_TOKENS = {"has_scope_bypass", "mcp_write_scope_bypass"}
_PROVIDER_BYPASS_EFFECTS = {InlineEffect.WIDENS_FOR_BYPASS, InlineEffect.DENY_UNLESS_BYPASS}


def _admits_provider_bypass(entry) -> bool:
    return (
        entry.current_gate == CurrentGate.ENGINE_OR_BYPASS
        or bool(set(entry.inline_checks) & _PROVIDER_BYPASS_TOKENS)
        or entry.inline_effect in _PROVIDER_BYPASS_EFFECTS
    )


def _openapi_path(path: str) -> str:
    """Normalize a Starlette route path to the form OpenAPI publishes."""
    return re.sub(r"\{([^}:]+):[^}]+\}", r"{\1}", path)


def _rest_routes() -> list[tuple[str, str, APIRoute]]:
    rows = []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(route.methods or ()):
            if method in ("HEAD", "OPTIONS"):
                continue
            rows.append((method, _openapi_path(route.path), route))
    return rows


def _dependency_gate(route: APIRoute) -> CurrentGate:
    """The gate the route's dependency tree enforces — and ONLY that.

    Matches dependency callables by identity (not by name-in-string), and
    recurses the whole tree so a gate nested behind another dependency is
    still found. This is never narrowed by an inline check in the handler
    body; that's a separate, additive fact (see ``_inline_checks``).
    """
    found: set[CurrentGate] = set()

    def walk(dependant: object) -> None:
        call = getattr(dependant, "call", None)
        if call in _GATE_FUNCS:
            found.add(_GATE_FUNCS[call])
        for sub in getattr(dependant, "dependencies", ()):
            walk(sub)

    walk(route.dependant)
    if CurrentGate.AUTHENTICATED in found:
        return CurrentGate.AUTHENTICATED
    return CurrentGate.NONE


def _custom_dependency_callables(route: APIRoute) -> list[object]:
    """Non-canonical dependency callables in the tree (e.g. a custom auth
    dependency that does more than the four canonical resolvers, such as
    sdk_modules.py's ``_module_source_caller``)."""
    found: list[object] = []
    seen: set[int] = set()

    def walk(dependant: object) -> None:
        call = getattr(dependant, "call", None)
        if (
            call not in _GATE_FUNCS
            and callable(call)
            and inspect.isfunction(call)
        ):
            mod = getattr(call, "__module__", "") or ""
            if (mod.startswith("src.") or mod.startswith("shared.")) and id(call) not in seen:
                seen.add(id(call))
                found.append(call)
        for sub in getattr(dependant, "dependencies", ()):
            walk(sub)

    walk(route.dependant)
    return found


def _local_imports(tree: ast.AST) -> dict[str, tuple[str, str]]:
    imports: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                local = alias.asname or alias.name
                imports[local] = (node.module, alias.name)
    return imports


def _in_scanned_package(module_name: str) -> bool:
    """``shared.``, ``src.`` and the ``bifrost`` SDK package (the workflow
    runtime calls into ``src.``, and routes and consumers call into it)."""
    return module_name.startswith(("shared", "src.", "bifrost.")) or module_name == "bifrost"


def _in_scope(obj: object) -> bool:
    """A module, class or function that lives in a scanned package."""
    name = obj.__name__ if inspect.ismodule(obj) else getattr(obj, "__module__", "") or ""
    return _in_scanned_package(name)


def _resolve_name(name: str, local_imports: dict[str, tuple[str, str]], func_globals: dict) -> object | None:
    """The in-scope object a name in a function's source refers to: a
    function-local ``from x import y`` first, then the module globals."""
    if name in local_imports:
        module_name, orig_name = local_imports[name]
        if not _in_scanned_package(module_name):
            return None
        try:
            mod = importlib.import_module(module_name)
            target = getattr(mod, orig_name, None)
            return target if target is not None else importlib.import_module(f"{module_name}.{orig_name}")
        except Exception:
            return None
    candidate = func_globals.get(name)
    return candidate if candidate is not None and _in_scope(candidate) else None


def _lookup(name: str, local_imports: dict[str, tuple[str, str]], func_globals: dict) -> object | None:
    """The object a name refers to, in or out of scope (an annotation alias
    such as ``CurrentUser`` is a ``typing`` object wrapping an in-scope class)."""
    if name in local_imports:
        module_name, orig_name = local_imports[name]
        try:
            return getattr(importlib.import_module(module_name), orig_name, None)
        except Exception:
            return None
    return func_globals.get(name)


def _class_in_annotation_object(obj: object) -> type | None:
    """The in-scope class an annotation object names: the class itself, or
    the class inside ``Annotated[...]``, ``Optional[...]`` or ``X | None``."""
    if inspect.isclass(obj) and _in_scope(obj):
        return obj
    if typing.get_origin(obj) in (typing.Annotated, typing.Union, types.UnionType):
        for arg in typing.get_args(obj):
            cls = _class_in_annotation_object(arg)
            if cls is not None:
                return cls
    return None


def _annotated_class(annotation: ast.expr | None, lookup) -> type | None:
    """The in-scope class an annotation in source names, string
    annotations included (``from __future__ import annotations``)."""
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            annotation = ast.parse(annotation.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(annotation, ast.BinOp):
        return _annotated_class(annotation.left, lookup) or _annotated_class(annotation.right, lookup)
    if isinstance(annotation, ast.Subscript):
        inner = annotation.slice.elts[0] if isinstance(annotation.slice, ast.Tuple) else annotation.slice
        return _annotated_class(inner, lookup)
    if isinstance(annotation, ast.Attribute) and isinstance(annotation.value, ast.Name):
        return _class_in_annotation_object(getattr(lookup(annotation.value.id), annotation.attr, None))
    if isinstance(annotation, ast.Name):
        return _class_in_annotation_object(lookup(annotation.id))
    return None


def _function_node(tree: ast.AST) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The outermost function definition in a parsed function source."""
    return next((n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))), None)


def _parameter_classes(tree: ast.AST, local_imports: dict, func_globals: dict) -> dict[str, object]:
    """Blind spot B5: parameters whose annotation names an in-scope class
    (``user: CurrentUser`` → ``UserPrincipal``), so ``user.m()`` is followed."""
    node = _function_node(tree)
    if node is None:
        return {}
    args = [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
    classes = {a.arg: _annotated_class(a.annotation, lambda n: _lookup(n, local_imports, func_globals)) for a in args}
    return {name: cls for name, cls in classes.items() if cls is not None}


@functools.cache
def _returned_class(func: object) -> type | None:
    """Blind spot B5: the in-scope class a function returns: its return
    annotation or, unannotated, the class of a ``return Cls(...)``."""
    try:
        tree = _parse_source(_function_source(func))
    except (OSError, TypeError):
        return None
    local_imports = _local_imports(tree)
    func_globals = getattr(func, "__globals__", {})
    node = _function_node(tree)
    cls = _annotated_class(node.returns if node else None, lambda n: _lookup(n, local_imports, func_globals))
    if cls is not None:
        return cls
    for ret in ast.walk(tree):
        if isinstance(ret, ast.Return) and isinstance(ret.value, ast.Call) and isinstance(ret.value.func, ast.Name):
            candidate = _resolve_name(ret.value.func.id, local_imports, func_globals)
            if inspect.isclass(candidate):
                return candidate
    return None


def _called_class(call: ast.expr, resolve) -> type | None:
    """The class of the object a call expression produces: ``Cls(...)`` or
    ``mod.Cls(...)``, or ``f(...)``/``mod.f(...)`` for a function ``f`` that
    returns an in-scope class (B5)."""
    if not isinstance(call, ast.Call):
        return None
    if isinstance(call.func, ast.Name):
        target = resolve(call.func.id)
    elif isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name):
        module = resolve(call.func.value.id)
        target = getattr(module, call.func.attr, None) if inspect.ismodule(module) else None
    else:
        return None
    if inspect.isclass(target):
        return target
    return _returned_class(target) if inspect.isfunction(target) else None


@functools.cache
def _call_targets(func: object, tree: ast.AST) -> list[object]:
    """The in-scope functions a function calls, by these call shapes:
    ``f()``; ``module.f()``; ``Cls()`` (its ``__init__``); ``Cls.m()``,
    ``Cls(...).m()``, ``var.m()`` where ``var = Cls(...)`` in the same
    function, and ``self.m()``/``cls.m()`` inside a method of ``Cls``.
    ``f(...).m()``, ``var.m()`` where ``var = [await] f(...)``, and
    ``param.m()`` for an annotated parameter follow the class ``f`` returns
    or the annotation names (B5); reading a property on any of these runs
    its getter (B8). Only the named member is followed, never the rest of
    a class."""
    local_imports = _local_imports(tree)
    func_globals = getattr(func, "__globals__", {})

    def resolve(name: str) -> object | None:
        return _resolve_name(name, local_imports, func_globals)

    qual_parts = getattr(func, "__qualname__", "").split(".")
    owner = func_globals.get(qual_parts[0]) if len(qual_parts) == 2 else None
    instances: dict[str, object] = _parameter_classes(tree, local_imports, func_globals)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            value = node.value.value if isinstance(node.value, ast.Await) else node.value
            cls = _called_class(value, resolve)
            if cls is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                instances |= {t.id: cls for t in targets if isinstance(t, ast.Name)}
    def holder_of(base: ast.expr) -> object | None:
        if isinstance(base, ast.Name) and base.id in ("self", "cls"):
            holder = owner
        elif isinstance(base, ast.Name):
            holder = instances.get(base.id) or resolve(base.id)
        elif isinstance(base, ast.Call):
            holder = _called_class(base, resolve)
        else:
            return None
        return holder if (inspect.ismodule(holder) or inspect.isclass(holder)) and _in_scope(holder) else None

    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    found: dict[str, object] = {}
    for node in ast.walk(tree):
        target: object | None = None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            target = resolve(node.func.id)
            if inspect.isclass(target):
                target = target.__init__
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            holder = holder_of(node.func.value)
            if holder is not None:
                target = getattr(holder, node.func.attr, None)
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load) and id(node) not in called:
            # Blind spot B8: reading a property runs its getter.
            holder = holder_of(node.value)
            static = inspect.getattr_static(holder, node.attr, None) if inspect.isclass(holder) else None
            if isinstance(static, property):
                target = static.fget
            elif isinstance(static, functools.cached_property):
                target = static.func
        target = getattr(target, "__func__", target)
        if inspect.isfunction(target) and _in_scope(target):
            found[f"{target.__module__}.{target.__qualname__}"] = target
    return [found[key] for key in sorted(found)]


@functools.cache
def _function_source(func: object) -> str:
    # A candidate's loaded function source is immutable during a test run. Cache
    # only source text, not call targets: each traversal still resolves current
    # globals/imports. Repeated inspect.getsource otherwise re-stats bind-mounted
    # Windows files for every route that reaches the same authorization helper.
    return inspect.getsource(func)


@functools.cache
def _parse_source(source: str) -> ast.Module:
    """Parse a function's source. ``dedent`` cannot strip a method whose
    multi-line string runs left of its body, so that one is parsed inside a
    block instead."""
    try:
        return ast.parse(textwrap.dedent(source))
    except SyntaxError:
        return ast.parse("if True:\n" + source)


def _reachable_sources(func: object, depth: int = 1) -> list[str]:
    """The function's own source, plus up to ``depth`` hops of calls it
    makes to a function that lives in ``shared.``/``src.`` (the call shapes
    in ``_call_targets``) — the "service it calls one level down" the R2a-1
    spec asks the inline-check scan to cover. Token-minting helpers are
    excluded (see ``_NOISE_FUNC_NAMES``); a class is never descended into
    wholesale (too coarse — an unrelated method would pollute the scan),
    only the method a call names.
    """
    return [source for _func, source in _reachable_functions(func, depth)]


def _reachable_functions(
    func: object, depth: int | None, _visited: set[int] | None = None
) -> list[tuple[object, str]]:
    """``(function, source)`` for the function and every function it reaches
    by the rules in ``_reachable_sources``, up to ``depth`` hops
    (``None``: unbounded, each function visited once)."""
    if _visited is None:
        _visited = set()
    key = id(func)
    if key in _visited:
        return []
    _visited.add(key)
    if getattr(func, "__name__", "") in _NOISE_FUNC_NAMES:
        return []
    try:
        source = _function_source(func)
    except (OSError, TypeError):
        return []
    found: list[tuple[object, str]] = [(func, source)]
    if depth is not None and depth <= 0:
        return found
    for target in _call_targets(func, _parse_source(source)):
        found.extend(_reachable_functions(target, None if depth is None else depth - 1, _visited))
    return found


def _inline_checks(route: APIRoute) -> tuple[str, ...]:
    blob_parts = _reachable_sources(route.endpoint, depth=1)
    for dep_func in _custom_dependency_callables(route):
        blob_parts.extend(_reachable_sources(dep_func, depth=1))
    blob = "\n".join(blob_parts)
    return tuple(sorted({t for t in INLINE_CHECK_TOKENS if re.search(rf"\b{re.escape(t)}\b", blob)}))


# ---------------------------------------------------------------------------
# Elevated checks: every superuser / platform-admin / provider-org / scope-
# bypass decision anywhere in a route's call chain needs a named permission.
# ---------------------------------------------------------------------------

# Attribute reads on a principal/user that decide something about the caller.
_ELEVATED_ATTRS = {
    "is_superuser",  # principal.is_superuser / user.is_superuser: the platform-admin bit
    "is_platform_admin",  # the same bit under its principal/context name
    "is_provider_org",  # provider-org membership (one half of scope bypass)
}
# Names whose use is itself an elevated decision.
_ELEVATED_NAMES = {
    "has_scope_bypass",  # platform admin OR provider-org member
    "mcp_write_scope_bypass",  # the MCP-tool analog of has_scope_bypass
}
# Keywords that elevate a repository, principal or service unless passed a
# literal False (blind spot B4: a computed value elevates as surely as True).
_ELEVATING_KEYWORDS = {"is_superuser", "is_platform_admin", "bypass"}
# Parameters that carry a flag the caller decided (blind spot B3).
_FLAG_PARAMETER = re.compile(
    r"is_superuser|is_platform_admin|is_provider_org|bypass|scope_bypass|caller_is_superuser|\w+_is_platform_admin"
)
# The shared subject of engine, service and embed tokens, and the
# predicates that test for it (blind spot B7).
_SENTINEL_IDENTITIES = {"SYSTEM_USER_UUID", "SYSTEM_USER_ID", "ENGINE_USER_ID"}
_SENTINEL_PREDICATES = {"is_engine_user", "is_service_principal"}
# Principal classes whose flag-reading methods and properties are elevated
# tokens wherever they are used (blind spot B8).
_PRINCIPAL_CLASSES = (
    "src.core.principal.UserPrincipal",
    "src.services.authorization.enforce.Caller",
    "src.services.authorization.context.AuthorizationContext",
    "src.services.mcp_server.server.MCPContext",
    "src.services.authorization.explain.RunUser",
)
# Legacy elevated dependencies no longer exist: elevated route decisions are
# evaluator calls in the handler/service, so there is no resolver body to
# suppress from the scanner.
_ELEVATED_DEPENDENCY_NAMES: set[str] = set()


def _qualname(func: object) -> str:
    return f"{getattr(func, '__module__', '?')}.{getattr(func, '__qualname__', '?')}"


def _terminal_name(expr: ast.AST) -> str | None:
    """``x`` for ``x``, ``a.b.x`` and ``str(x)``/``UUID(x)``."""
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id in ("str", "UUID"):
        return _terminal_name(expr.args[0]) if len(expr.args) == 1 else None
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


def _string_keyed_flag_read(node: ast.AST) -> str | None:
    """Blind spot B1: a flag read by string key, ``getattr(x, '<flag>')``,
    ``x.get('<flag>')`` or ``x['<flag>']`` (an attribute scan misses all three)."""
    key: ast.AST | None = None
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id == "getattr" and len(node.args) >= 2:
            key = node.args[1]
        elif isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
            key = node.args[0]
    elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
        key = node.slice
    if isinstance(key, ast.Constant) and key.value in _ELEVATED_ATTRS:
        return f"'{key.value}'"
    return None


def _elevating_keyword(node: ast.AST) -> str | None:
    """Blind spot B4: an ``is_superuser=``/``is_platform_admin=``/``bypass=``
    keyword whose value is anything but literal False (``not external``,
    ``is_admin``, ``self._has_scope_bypass`` elevate as surely as True)."""
    if not (isinstance(node, ast.keyword) and node.arg in _ELEVATING_KEYWORDS):
        return None
    value = node.value
    if isinstance(value, ast.Constant) and value.value is False:
        return None
    return f"{node.arg}=True" if isinstance(value, ast.Constant) and value.value is True else f"{node.arg}=<computed>"


def _sentinel_identity_check(node: ast.AST) -> str | None:
    """Blind spot B7: a comparison with the engine/system subject, or a call
    to a predicate that tests for it. Engine, service and embed tokens all
    carry that subject, so the comparison decides as much as a flag."""
    if isinstance(node, ast.Compare):
        for operand in (node.left, *node.comparators):
            name = _terminal_name(operand)
            if name in _SENTINEL_IDENTITIES:
                return f"== {name}"
    if isinstance(node, ast.Call):
        name = _terminal_name(node.func)
        if name in _SENTINEL_PREDICATES:
            return f"{name}()"
    return None


def _condition_tests(tree: ast.AST) -> list[ast.AST]:
    """The expressions a branch is decided on: if/while/ternary/assert
    tests, the operands of a boolean expression, comprehension filters."""
    tests: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.While, ast.IfExp, ast.Assert)):
            tests.append(node.test)
        elif isinstance(node, ast.BoolOp):
            tests.extend(node.values)
        elif isinstance(node, ast.comprehension):
            tests.extend(node.ifs)
    return tests


def _flag_parameter_branches(tree: ast.AST) -> list[tuple[ast.AST, str]]:
    """Blind spot B3: a branch on a parameter whose name carries a flag
    (``is_superuser``, ``bypass``, ``actor_is_platform_admin``, ...), so a
    helper deciding on a flag its caller passed is a site of its own."""
    params = {
        arg.arg
        for func in ast.walk(tree)
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        for arg in (*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs)
        if _FLAG_PARAMETER.fullmatch(arg.arg)
    }
    return [
        (node, f"param {node.id}")
        for test in _condition_tests(tree)
        for node in ast.walk(test)
        if isinstance(node, ast.Name) and node.id in params
    ]


def _has_source(func: object) -> bool:
    try:
        _function_source(func)
    except (OSError, TypeError):
        return False
    return True


def _member_functions(cls: type) -> dict[str, object]:
    """The functions a class defines itself in source: methods, and the
    getters of properties and cached properties (not generated dataclass
    methods)."""
    members: dict[str, object] = {}
    for name, value in list(vars(cls).items()):
        if name.startswith("__annotate"):
            continue
        func = getattr(value, "fget", None) or getattr(value, "func", None) or getattr(value, "__func__", value)
        if inspect.isfunction(func) and _has_source(func):
            members[name] = func
    return members


def _reads_a_flag(tree: ast.AST, names: set[str]) -> bool:
    """Whether a source reads a flag, own copies included (``self.<flag>``)."""
    return any(
        (isinstance(node, ast.Attribute) and node.attr in names and isinstance(node.ctx, ast.Load))
        or (isinstance(node, ast.Name) and node.id in _ELEVATED_NAMES)
        or _string_keyed_flag_read(node)
        for node in ast.walk(tree)
    )


_SOURCE_ROOTS = ("src", "shared", "bifrost")


@functools.cache
def _source_modules() -> tuple[tuple[str, ast.Module], ...]:
    """``(module name, parsed source)`` for every file in the scanned packages."""
    found: list[tuple[str, ast.Module]] = []
    for root in _SOURCE_ROOTS:
        for path in sorted((_API_ROOT / root).rglob("*.py")):
            rel = path.relative_to(_API_ROOT).with_suffix("")
            parts = rel.parts[:-1] if rel.name == "__init__" else rel.parts
            found.append((".".join(parts), ast.parse(path.read_text())))
    return tuple(found)


def _class_defs(prefix: str, body: list[ast.stmt]) -> list[tuple[str, ast.ClassDef]]:
    """``(qualified name, node)`` for every class defined outside a
    function, nested classes and classes under a module-level ``if`` included."""
    found: list[tuple[str, ast.ClassDef]] = []
    for node in body:
        if isinstance(node, ast.ClassDef):
            found.append((f"{prefix}.{node.name}", node))
            found.extend(_class_defs(f"{prefix}.{node.name}", node.body))
        elif isinstance(node, (ast.If, ast.Try)):
            found.extend(_class_defs(prefix, [*node.body, *node.orelse, *getattr(node, "finalbody", [])]))
    return found


def _owned_nodes(module: str, tree: ast.Module) -> dict[str, list[ast.AST]]:
    """Every node of a module grouped by its owner: the outermost function
    (``module.Cls.method``), else the module-level name it is assigned to
    (``module.NAME``), else ``module.<module>``."""
    owned: dict[str, list[ast.AST]] = {}

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                owned.setdefault(f"{prefix}.{node.name}", []).extend(ast.walk(node))
            elif isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}.{node.name}")
            elif isinstance(node, (ast.If, ast.Try)):
                visit([*node.body, *node.orelse, *getattr(node, "finalbody", [])], prefix)
                for handler in getattr(node, "handlers", []):
                    visit(handler.body, prefix)
            else:
                target = node.targets[0] if isinstance(node, ast.Assign) and len(node.targets) == 1 else None
                target = node.target if isinstance(node, ast.AnnAssign) else target
                name = target.id if isinstance(target, ast.Name) and prefix == module else "<module>"
                owner = prefix if prefix != module else f"{module}.{name}"
                owned.setdefault(owner, []).extend(ast.walk(node))

    visit(tree.body, module)
    return owned


@functools.cache
def _nodes_by_owner() -> dict[str, list[ast.AST]]:
    """``_owned_nodes`` for every scanned module."""
    owned: dict[str, list[ast.AST]] = {}
    for module, tree in _source_modules():
        owned |= _owned_nodes(module, tree)
    return owned


def _is_property(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return any(_terminal_name(d) in ("property", "cached_property") for d in func.decorator_list)


@functools.cache
def _principal_token_members() -> frozenset[str]:
    """Blind spot B8: members that decide on a flag out of sight. Each
    method and property of a principal class, and each property of any
    class, that reads a flag (directly or through another such member) is
    an elevated token itself: ``user.has_platform_admin_grant()`` and
    ``self._has_scope_bypass`` decide as much as ``user.is_superuser``."""
    candidates: list[tuple[str, ast.AST]] = [
        (member.name, member)
        for module, tree in _source_modules()
        for qualname, cls in _class_defs(module, tree.body)
        for member in cls.body
        if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not member.name.startswith("__")
        and (qualname in _PRINCIPAL_CLASSES or _is_property(member))
    ]
    tokens: set[str] = set()
    while True:
        names = _ELEVATED_ATTRS | _ELEVATED_NAMES | tokens
        grown = {name for name, node in candidates if _reads_a_flag(node, names)} - _ELEVATED_ATTRS - _ELEVATED_NAMES
        if grown <= tokens:
            return frozenset(tokens)
        tokens |= grown


def _elevated_token_nodes(tree: ast.AST) -> list[tuple[ast.AST, str]]:
    """``(node, token)`` for every elevated token in a parsed source."""
    found: list[tuple[ast.AST, str]] = []
    attrs = _ELEVATED_ATTRS | _ELEVATED_NAMES | _principal_token_members()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in attrs:
            # Writing the flag applies a decision made where the value came
            # from; self.is_superuser is the object's copy of a flag its
            # constructor was given. Both call sites are scanned instead
            # (and every constructor call site must be: see B11).
            is_own_copy = (
                isinstance(node.value, ast.Name) and node.value.id in ("self", "cls") and node.attr in _ELEVATED_ATTRS
            )
            if not (isinstance(node.ctx, ast.Store) or is_own_copy):
                found.append((node, node.attr))
        elif isinstance(node, ast.Name) and node.id in _ELEVATED_NAMES:
            found.append((node, node.id))
        else:
            token = _elevating_keyword(node) or _string_keyed_flag_read(node) or _sentinel_identity_check(node)
            if token:
                found.append((node, token))
    found.extend(_flag_parameter_branches(tree))
    return found


def _elevated_tokens_in(source: str) -> set[str]:
    return {token for _node, token in _elevated_token_nodes(_parse_source(source))}


# ---------------------------------------------------------------------------
# Whole-source inventories: shapes that matter wherever they are, reached
# from a scanned entry or not. Each rule maps a node to a short token; the
# inventory is every owner (function or module-level name) with a token.
# ---------------------------------------------------------------------------


def _token_minting(node: ast.AST) -> str | None:
    """Blind spot B2: a dict literal with a flag key whose value is not
    literal False (token claims and hand-off dicts a principal is rebuilt
    from), and every ``create_access_token(`` call."""
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            is_false = isinstance(value, ast.Constant) and value.value is False
            if isinstance(key, ast.Constant) and key.value in _ELEVATED_ATTRS and not is_false:
                return f"{{'{key.value}': ...}}"
    if isinstance(node, ast.Call) and _terminal_name(node.func) == "create_access_token":
        return "create_access_token()"
    return None


# Explicit cutover exception: this policy user field is a role-ID fact,
# retained as part of the policy language rather than a legacy admin flag.
_RETAINED_ROLE_POLICY_FIELDS = frozenset({"is_platform_admin"})


def _flag_policy_seed(node: ast.AST) -> str | None:
    """Blind spot B9: a policy body condition on a flag, ``{"user": "<flag>"}``
    (the shape of ``when: {user: is_platform_admin}``)."""
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            if (
                isinstance(key, ast.Constant)
                and key.value == "user"
                and isinstance(value, ast.Constant)
                and value.value in _ELEVATED_ATTRS
                and value.value not in _RETAINED_ROLE_POLICY_FIELDS
            ):
                return f"user: {value.value}"
    return None


# Redis commands that read a value back (blind spot B10). The ones only a
# Redis client has count on any receiver; the generic ones (get, exists, ...)
# count on a receiver that is visibly a Redis client.
_REDIS_ONLY_READS = {"hget", "hgetall", "hmget", "xrange", "xrevrange", "xread", "smembers", "sismember", "blpop"}
# Lua can read values even when it also writes; classify each script call.
# ``GETDEL`` is also a read: it returns the atomically consumed authority
# record, even though it deletes that record as part of the same command.
_REDIS_GENERIC_READS = {"get", "getdel", "mget", "exists", "lrange", "eval", "evalsha"}


def _is_redis_type(annotation: ast.AST | None) -> bool:
    """An annotation naming a Redis client: ``Redis``, ``redis.Redis``,
    ``"Redis"``, ``Redis | None``, ``Optional[Redis]``, ``Annotated[Redis, ...]``,
    ``Final[Redis]``, ``ClassVar[Redis]`` (``typing.``-qualified too). A
    container of clients (``dict[str, Redis]``, ``list[Redis]``) is not one."""
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            annotation = ast.parse(annotation.value, mode="eval").body
        except SyntaxError:
            return False
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        return _is_redis_type(annotation.left) or _is_redis_type(annotation.right)
    if isinstance(annotation, ast.Subscript):
        if _terminal_name(annotation.value) not in ("Optional", "Union", "Annotated", "Final", "ClassVar"):
            return False
        inner = annotation.slice
        members = inner.elts if isinstance(inner, ast.Tuple) else [inner]
        if _terminal_name(annotation.value) == "Annotated":
            members = members[:1]
        return any(_is_redis_type(member) for member in members)
    return isinstance(annotation, (ast.Name, ast.Attribute)) and _terminal_name(annotation) in ("Redis", "StrictRedis")


@functools.cache
def _redis_factories() -> frozenset[str]:
    """Names of the functions whose return annotation is a Redis client."""
    return frozenset(
        node.name
        for _module, tree in _source_modules()
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_redis_type(node.returns)
    )


def _redis_reads(nodes: list[ast.AST], factories: frozenset[str] | None = None) -> list[str]:
    """Blind spot B10: Redis reads in one owner's nodes. A receiver is a
    Redis client when its expression names redis (``self._redis``,
    ``redis_client``), or it is a local or parameter annotated as one
    (``client: Redis``), or a local bound from a function named for redis,
    the redis module or a function returning one (``r = await
    get_shared_redis()``, ``async with get_redis() as r``, ``client =
    redis.from_url(...)``, ``c = make_cache_client()`` when that returns
    ``Redis``)."""
    factories = _redis_factories() if factories is None else factories

    def opens_redis(expr: ast.AST | None) -> bool:
        expr = expr.value if isinstance(expr, ast.Await) else expr
        if not isinstance(expr, ast.Call):
            return False
        name = _terminal_name(expr.func) or ""
        module = expr.func.value if isinstance(expr.func, ast.Attribute) else None
        return (
            "redis" in name.lower()
            or name in factories
            or (isinstance(module, ast.Name) and module.id in ("redis", "aioredis"))
        )

    bound: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Assign) and opens_redis(node.value):
            bound |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if _is_redis_type(node.annotation) or opens_redis(node.value):
                bound.add(node.target.id)
        elif isinstance(node, ast.arg) and _is_redis_type(node.annotation):
            bound.add(node.arg)
        elif isinstance(node, ast.withitem) and isinstance(node.optional_vars, ast.Name):
            if opens_redis(node.context_expr):
                bound.add(node.optional_vars.id)
    reads: list[str] = []
    for node in nodes:
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        method, receiver = node.func.attr, node.func.value
        visibly_redis = "redis" in ast.unparse(receiver).lower() or (
            isinstance(receiver, ast.Name) and receiver.id in bound
        )
        if method in _REDIS_ONLY_READS or (method in _REDIS_GENERIC_READS and visibly_redis):
            reads.append(f"{ast.unparse(receiver)}.{method}")
    return reads


_SUBPROCESS_MODULES = {"subprocess", "asyncio"}
_SUBPROCESS_CALLS = {"run", "Popen", "check_call", "check_output", "call", "create_subprocess_exec"}
# Package tools run code the package author wrote (setup.py, npm scripts).
_PACKAGE_TOOL = re.compile(r"pip|pip3|npm|npx|yarn|pnpm|uv")


def _subprocess_names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """How a module refers to subprocess spawning: the names it binds to
    ``subprocess``/``asyncio`` (``import subprocess as sp``), and the names
    it binds to their spawning functions (``from subprocess import run as go``)."""
    modules: set[str] = set()
    functions: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname or a.name for a in node.names if a.name in _SUBPROCESS_MODULES}
        elif isinstance(node, ast.ImportFrom) and node.module in _SUBPROCESS_MODULES:
            functions |= {a.asname or a.name for a in node.names if a.name in _SUBPROCESS_CALLS}
    return modules, functions


def _unscrubbed_package_subprocesses(
    nodes: list[ast.AST], modules: set[str], functions: set[str],
) -> list[str]:
    """Blind spot B12: subprocesses in one owner that run a package tool
    (its argv names ``pip``, ``npm``, ``npx``, ``yarn``, ``pnpm`` or ``uv``)
    and pass no ``env=``, so the tool's install and build scripts inherit
    every credential in the platform's environment. The argv is read
    through local variables, names resolved to the strings they are bound
    to (``tool = "npm"; cmd = [tool]``, ``cmd.append(tool)``, ``cmd +=
    [...]``), and the spawning function through the module's import aliases."""
    bindings: list[tuple[str, ast.AST]] = []
    for node in nodes:
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and node.value is not None:
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, ast.Name):
                    bindings.append((target.id, node.value))
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("append", "extend", "insert")
            and isinstance(node.func.value, ast.Name)
        ):
            bindings.extend((node.func.value.id, arg) for arg in node.args)
    strings: dict[str, set[str]] = {}

    def literals(value: ast.AST) -> set[str]:
        """String constants in an expression, names resolved to theirs."""
        found: set[str] = set()
        for part in ast.walk(value):
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                found.add(part.value)
            elif isinstance(part, ast.Name):
                found |= strings.get(part.id, set())
        return found

    grown = True
    while grown:
        grown = False
        for name, value in bindings:
            new = literals(value) - strings.get(name, set())
            if new:
                strings.setdefault(name, set()).update(new)
                grown = True
    found: list[str] = []
    for node in nodes:
        if not isinstance(node, ast.Call) or any(kw.arg == "env" for kw in node.keywords):
            continue
        func = node.func
        spawns = (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in modules
            and func.attr in _SUBPROCESS_CALLS
        ) or (isinstance(func, ast.Name) and func.id in functions)
        if not spawns:
            continue
        argv = {text for arg in node.args for text in literals(arg)}
        tools = sorted(t for t in argv if _PACKAGE_TOOL.fullmatch(t))
        if tools:
            found.append(f"{_terminal_name(func)}({tools[0]})")
    return found


def _subprocess_inventory(
    modules: tuple[tuple[str, ast.Module], ...] | None = None, roots: tuple[str, ...] = ("src", "shared")
) -> dict[str, list[str]]:
    """Owner → unscrubbed package-tool subprocesses (B12) in the server
    packages (the ``bifrost`` CLI runs on the developer's own machine)."""
    found: dict[str, list[str]] = {}
    for module, tree in _source_modules() if modules is None else modules:
        if not module.startswith(tuple(f"{root}." for root in roots)):
            continue
        module_aliases, function_aliases = _subprocess_names(tree)
        if not module_aliases and not function_aliases:
            continue
        for owner, nodes in _owned_nodes(module, tree).items():
            if spawned := _unscrubbed_package_subprocesses(nodes, module_aliases, function_aliases):
                found[owner] = spawned
    return found


def _redis_inventory() -> dict[str, list[str]]:
    """Owner → Redis reads (B10) across ``src`` and ``shared`` (the server)
    and ``bifrost`` (the workflow runtime)."""
    return {owner: reads for owner, nodes in _nodes_by_owner().items() if (reads := _redis_reads(nodes))}


def _own_flag_classes(classes: list[tuple[str, ast.ClassDef]]) -> set[str]:
    """Blind spot B11: names of the classes whose methods read their own
    flag copy (``self.is_superuser``), and of every subclass of one."""
    names = {
        cls.name
        for _qualname, cls in classes
        if any(
            isinstance(node, ast.Attribute)
            and node.attr in _ELEVATED_ATTRS
            and isinstance(node.ctx, ast.Load)
            and isinstance(node.value, ast.Name)
            and node.value.id in ("self", "cls")
            for node in ast.walk(cls)
        )
    }
    while True:
        grown = {
            cls.name
            for _q, cls in classes
            if any(_terminal_name(b.value if isinstance(b, ast.Subscript) else b) in names for b in cls.bases)
        } - names
        if not grown:
            return names
        names |= grown


def _constructor_sites(
    class_names: set[str], modules: tuple[tuple[str, ast.Module], ...] | None = None
) -> dict[str, set[str]]:
    """Class name → owners that construct it: ``Cls(...)``, ``mod.Cls(...)``
    and ``Alias(...)`` after ``from x import Cls as Alias``."""
    sites: dict[str, set[str]] = {}
    for module, tree in _source_modules() if modules is None else modules:
        aliases = {name: name for name in class_names}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                aliases |= {a.asname: a.name for a in node.names if a.asname and a.name in class_names}
        for owner, nodes in _owned_nodes(module, tree).items():
            for node in nodes:
                if isinstance(node, ast.Call) and _terminal_name(node.func) in aliases:
                    sites.setdefault(aliases[_terminal_name(node.func)], set()).add(owner)
    return sites


def _unscanned_constructor_sites(
    scanned: set[str], modules: tuple[tuple[str, ast.Module], ...] | None = None
) -> list[str]:
    """Blind spot B11: ``class: owner`` for every construction of a class
    whose own flag copy the scan trusts, by an owner no entry reaches."""
    modules = _source_modules() if modules is None else modules
    classes = [c for module, tree in modules for c in _class_defs(module, tree.body)]
    return sorted(
        f"{cls}: {owner}"
        for cls, owners in _constructor_sites(_own_flag_classes(classes), modules).items()
        for owner in owners
        if owner not in scanned
    )


def _inventory(rule, roots: tuple[str, ...] = _SOURCE_ROOTS) -> dict[str, set[str]]:
    """Owner → tokens for every owner in the scanned packages under
    ``roots`` where a per-node rule fires."""
    found: dict[str, set[str]] = {}
    for owner, nodes in _nodes_by_owner().items():
        if not owner.startswith(tuple(f"{root}." for root in roots)):
            continue
        tokens = {token for node in nodes if (token := rule(node))}
        if tokens:
            found[owner] = tokens
    return found


@functools.cache
def _elevated_site_nodes(source: str) -> tuple[tuple[ast.AST, str], ...]:
    """``(node, token)`` for every token that makes a function an
    elevated-check site: a read used to decide, widen, or hand the decision
    to a callee. Not a site: a pure echo, where the token is itself a dict
    entry's value or an f-string interpolation (claims, responses, audit
    and log details), or a use of an elevated dependency (the gate resolver
    is that site). A token inside a ternary, boolean, comparison or call
    within a dict or f-string still decides something and counts."""
    tree = _parse_source(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    return tuple(
        (node, token)
        for node, token in _elevated_token_nodes(tree)
        if token not in _ELEVATED_DEPENDENCY_NAMES and not _is_pure_echo(node, parents.get(node))
    )


def _elevated_site_tokens(source: str) -> set[str]:
    return {token for _node, token in _elevated_site_nodes(source)}


def _is_pure_echo(node: ast.AST, parent: ast.AST | None) -> bool:
    """A bare flag read (``x.flag``, ``x["flag"]``, ``getattr(x, "flag")``,
    ``x.get("flag")``) that is a dict entry's value or an f-string
    interpolation as is. A comparison, sentinel check, boolean, ternary or
    call there is a decision, not an echo."""
    is_bare_read = isinstance(node, (ast.Attribute, ast.Subscript)) or (
        isinstance(node, ast.Call) and _string_keyed_flag_read(node) is not None
    )
    if not is_bare_read:
        return False
    if isinstance(parent, ast.Dict):
        return any(value is node for value in parent.values)
    return isinstance(parent, ast.FormattedValue) and parent.value is node


def _route_functions(route: APIRoute | WebSocketRoute, visited: set[int]) -> list[tuple[object, str]]:
    """A REST or WebSocket route's handler and non-canonical dependencies,
    transitively. Authorization now happens in evaluator calls reached from
    that graph, not in a legacy elevated dependency resolver."""
    found: list[tuple[object, str]] = []
    for root in [route.endpoint, *_custom_dependency_callables(route)]:
        found.extend(_reachable_functions(root, None, visited))
    return found


def _entry_functions(entry: AccessEntry, routes: dict) -> list[tuple[str, str]]:
    """``(qualified name, source)`` of every function an entry reaches, minus
    the plumbing in ``_ELEVATED_PLUMBING``. A REST/WebSocket entry scans its
    route; an MCP tool scans its function and, when bound to a REST route in
    the operation catalog, that route too (a thin HTTP wrapper reaches the
    route's checks over HTTP, which the source scan cannot follow)."""
    from src.services.mcp_server.server import get_system_tool_function

    visited: set[int] = set()
    found: list[tuple[object, str]] = []
    if entry.mcp_tool is None:
        found.extend(_route_functions(routes[entry.key], visited))
    else:
        tool = get_system_tool_function(entry.mcp_tool)
        if tool is not None:
            found.extend(_reachable_functions(tool, None, visited))
        op = _catalog_by_mcp().get(entry.mcp_tool)
        if op is not None and op.rest is not None and (op.rest.method, op.rest.path) in routes:
            found.extend(_route_functions(routes[(op.rest.method, op.rest.path)], visited))
    return [(_qualname(func), source) for func, source in found if _qualname(func) not in _ELEVATED_PLUMBING]


# ---------------------------------------------------------------------------
# Blind spot B6: entry points that are not an access-list route or tool.
# Each returns label → root functions; their reach is scanned like a route's.
# ---------------------------------------------------------------------------


def _unbound(func: object) -> object:
    """The plain function behind a bound method or a decorator wrapper
    (``@asynccontextmanager`` lifespans)."""
    return inspect.unwrap(getattr(func, "__func__", func))


def _in_scope_objects(value: object) -> list[object]:
    """In-scope objects a middleware holds: the value itself, or one level
    down (the MCP bearer backend holds the auth provider as its verifier)."""
    if _in_scope(type(value)):
        return [value]
    return [held for held in vars(value).values() if _in_scope(type(held))] if hasattr(value, "__dict__") else []


def _object_methods(obj: object) -> list[object]:
    """Every method an in-scope object's class defines, its ``__call__``
    included: whatever holds the object can call any of them."""
    return [
        func
        for cls in type(obj).__mro__
        if _in_scope(cls)
        for name, func in _member_functions(cls).items()
        if not name.startswith("__") or name == "__call__"
    ]


def _middleware_roots(middleware: list) -> list[object]:
    """The functions a Starlette middleware stack runs: in-scope middleware
    classes (``dispatch``/``__call__``), ``@app.middleware`` functions, and
    in-scope objects passed to a middleware."""
    roots: list[object] = []
    for mw in middleware:
        if _in_scope(mw.cls):
            roots.extend(getattr(mw.cls, name) for name in ("dispatch", "__call__") if name in vars(mw.cls))
        for value in mw.kwargs.values():
            if inspect.isfunction(value) and _in_scope(value):
                roots.append(value)
            else:
                for held in _in_scope_objects(value):
                    roots.extend(_object_methods(held))
    return roots


def _mount_roots() -> dict[str, list[object]]:
    """Starlette routes and mounts outside the access list: each mounted
    app's in-scope ASGI layers, routes, middleware and lifespan, plus the MCP
    SDK's registered policy callbacks and dynamic ``WorkflowTool.run``."""
    from starlette.routing import Mount, Route

    from src.services.mcp_server import server as mcp_server

    roots: dict[str, list[object]] = {
        "MCP WorkflowTool.run": [mcp_server.WorkflowTool.run],
        "MCP SDK policy": [
            mcp_server.BifrostSDKServer.list_tools,
            mcp_server.BifrostSDKServer.call_tool,
        ],
        "APP middleware": _middleware_roots(app.user_middleware),
    }
    for route in app.routes:
        if isinstance(route, Route) and not isinstance(route, APIRoute) and _in_scope(_unbound(route.endpoint)):
            roots[f"ROUTE {route.path}"] = [_unbound(route.endpoint)]
        if not isinstance(route, Mount):
            continue
        layers: list[object] = []
        layer: object | None = route.app
        while layer is not None:
            if _in_scope(type(layer)):
                layers.append(type(layer).__call__)
            layers.extend(
                _unbound(r.endpoint)
                for r in getattr(layer, "routes", ())
                if isinstance(r, Route) and _in_scope(_unbound(r.endpoint))
            )
            layers.extend(_middleware_roots(getattr(layer, "user_middleware", [])))
            lifespan = getattr(layer, "lifespan", None)
            if inspect.isfunction(lifespan) and _in_scope(lifespan):
                layers.append(lifespan)
            layer = getattr(layer, "app", None)
        roots[f"MOUNT {route.path or '/'}"] = layers
    return roots


def _consumer_classes() -> list[type]:
    """Every consumer class whose handler the executor runs."""
    from src.jobs.consumers.agent_run import AgentRunConsumer
    from src.jobs.consumers.package_install import PackageInstallConsumer
    from src.jobs.consumers.workflow_execution import WorkflowExecutionConsumer

    return [AgentRunConsumer, PackageInstallConsumer, WorkflowExecutionConsumer]


def _scheduler_job_functions() -> list[object]:
    """The functions the trigger leader schedules: every catalog callback,
    whichever process (scheduler or API) hosts control."""
    from src.scheduler.control import resolve_callback
    from src.scheduler.registry import SCHEDULED_TASKS

    found: dict[str, object] = {}
    for task in SCHEDULED_TASKS:
        func = resolve_callback(task.callback)
        found[_qualname(func)] = func
    return [found[key] for key in sorted(found)]


def _module_functions(module: types.ModuleType) -> list[object]:
    """Every function and method a module defines."""
    found: list[object] = []
    for value in vars(module).values():
        if getattr(value, "__module__", None) != module.__name__:
            continue
        if inspect.isfunction(value):
            found.append(value)
        elif inspect.isclass(value):
            found.extend(_member_functions(value).values())
    return found


def _sdk_package_functions() -> list[object]:
    """Every function in the ``bifrost`` package: the code workflow runs
    import, and the client the CLI runs."""
    import bifrost

    found: list[object] = []
    for info in pkgutil.walk_packages(bifrost.__path__, "bifrost."):
        found.extend(_module_functions(importlib.import_module(info.name)))
    return found


def _extra_entry_roots() -> dict[str, list[object]]:
    """Blind spot B6: every entry point the access list does not hold, as
    label → root functions. The authentication resolvers and the execution
    worker process are here too: they construct principals and contexts
    whose own flag copies the scan otherwise trusts (B11)."""
    from src.jobs.platform.registry import list_platform_job_definitions
    from src.main import lifespan
    from src.services.execution import template_process

    roots = _mount_roots()
    roots |= {f"JOB {d.job_type}": [d.handler] for d in list_platform_job_definitions()}
    roots |= {
        f"CONSUMER {cls.__name__}": [cls.process_message]
        for cls in _consumer_classes()
        if "process_message" in vars(cls) and not getattr(cls.process_message, "__isabstractmethod__", False)
    }
    roots |= {f"SCHEDULE {func.__qualname__}": [func] for func in _scheduler_job_functions()}
    roots["STARTUP lifespan"] = [lifespan]
    # principal_from_claims builds the runtime principal from a token's
    # claims, for the auth dependency (through the validator) and for the
    # middleware's attribution.
    roots["AUTH resolvers"] = [
        *_GATE_FUNCS,
        auth_mod.get_current_user_optional,
        auth_mod.get_current_user_ws,
        tokens_mod.principal_from_claims,
    ]
    roots["WORKER process"] = [template_process._template_subprocess_entry]
    roots["SDK bifrost package"] = _sdk_package_functions()
    return roots


def _extra_entry_functions() -> dict[str, list[tuple[str, str]]]:
    """``(qualified name, source)`` of every function each extra entry
    reaches, minus the plumbing (as ``_entry_functions`` for a route)."""
    reached: dict[str, list[tuple[str, str]]] = {}
    for label, roots in _extra_entry_roots().items():
        visited: set[int] = set()
        found = [pair for root in roots for pair in _reachable_functions(_unbound(root), None, visited)]
        reached[label] = [(_qualname(f), s) for f, s in found if _qualname(f) not in _ELEVATED_PLUMBING]
    return reached


# Functions that mention an elevated token without deciding anything about
# the caller. Each must be agreed by a reviewer; never list a function that
# branches on the flag to allow or widen something (the plumbing test below
# fails if a listed function uses a token in a condition, or computes an
# elevation anywhere: see ``_plumbing_disqualifiers``).
_ELEVATED_PLUMBING: dict[str, str] = {}


def _resolve_qualname(qualname: str) -> object | None:
    """The function a ``module.Qual.name`` string names, or None."""
    parts = qualname.split(".")
    for split in range(len(parts) - 1, 0, -1):
        try:
            obj: object = importlib.import_module(".".join(parts[:split]))
        except ImportError:
            continue
        for attr in parts[split:]:
            obj = getattr(obj, attr, None)
            if obj is None:
                return None
        return obj
    return None


def _plumbing_disqualifiers(tree: ast.AST) -> set[str]:
    """What keeps a function off the plumbing and flag-carrier lists: an
    elevated token inside a branch condition (if/while/ternary/assert/
    boolean expression/comprehension filter), or anywhere an elevating
    keyword (B4), a string-keyed flag read (B1) or a sentinel identity
    check (B7) — computed elevation decides as much as a branch does."""
    token_nodes = _elevated_token_nodes(tree)
    aliases = _flag_aliases(tree, {id(node) for node, _token in token_nodes})
    in_a_test = {id(node) for test in _condition_tests(tree) for node in ast.walk(test)}
    found = {token for node, token in token_nodes if id(node) in in_a_test}
    found |= {
        f"alias {node.id}"
        for test in _condition_tests(tree)
        for node in ast.walk(test)
        if isinstance(node, ast.Name) and node.id in aliases
    }
    for node in ast.walk(tree):
        token = _elevating_keyword(node) or _string_keyed_flag_read(node) or _sentinel_identity_check(node)
        if token:
            found.add(token)
    return found


def _flag_aliases(tree: ast.AST, token_ids: set[int]) -> set[str]:
    """Local names that hold a flag: assigned (``=``, ``:=``, ``+=``, a
    ``for`` target) from an expression holding a token or another such
    name. Conservative: once a name holds a flag it keeps holding one."""
    bindings: list[tuple[list[ast.AST], ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            bindings.append((node.targets, node.value))
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None:
            bindings.append(([node.target], node.value))
        elif isinstance(node, ast.NamedExpr):
            bindings.append(([node.target], node.value))
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            bindings.append(([node.target], node.iter))
    aliases: set[str] = set()
    while True:
        grown = {
            name.id
            for targets, value in bindings
            if any(
                id(n) in token_ids or (isinstance(n, ast.Name) and n.id in aliases) for n in ast.walk(value)
            )
            for target in targets
            for name in ast.walk(target)
            if isinstance(name, ast.Name)
        } - aliases
        if not grown:
            return aliases
        aliases |= grown


def _mcp_tool_ids() -> set[str]:
    return {str(tool["id"]) for tool in get_system_tools()}


def _catalog_by_mcp() -> dict[str, object]:
    return {op.mcp.name: op for op in OPERATION_CATALOG if op.mcp}


@pytest.fixture(scope="module")
def rest_routes() -> list[tuple[str, str, APIRoute]]:
    return _rest_routes()


@pytest.fixture(scope="module")
def entries_by_key() -> dict:
    return {entry.key: entry for entry in ACCESS_LIST}


class TestCompleteness:
    def test_no_duplicate_entries(self) -> None:
        keys = [entry.key for entry in ACCESS_LIST]
        assert len(keys) == len(set(keys)), "duplicate AccessEntry keys"

    def test_every_rest_route_has_an_entry(self, rest_routes, entries_by_key) -> None:
        missing = [
            (method, path)
            for method, path, _route in rest_routes
            if (method, path) not in entries_by_key
        ]
        assert not missing, f"REST routes missing an access-list entry: {missing}"

    def test_every_mcp_tool_has_an_entry(self, entries_by_key) -> None:
        missing = [name for name in _mcp_tool_ids() if name not in entries_by_key]
        assert not missing, f"MCP tools missing an access-list entry: {missing}"

    def test_websocket_routes_have_entries(self, entries_by_key) -> None:
        missing = []
        for route in app.routes:
            if isinstance(route, WebSocketRoute):
                path = _openapi_path(route.path)
                if ("WS", path) not in entries_by_key:
                    missing.append(path)
        assert not missing, f"WebSocket routes missing an access-list entry: {missing}"

    def test_no_stale_rest_entries(self, rest_routes) -> None:
        live = {(method, path) for method, path, _route in rest_routes}
        live |= {("WS", _openapi_path(r.path)) for r in app.routes if isinstance(r, WebSocketRoute)}
        stale = [
            (entry.method, entry.path)
            for entry in ACCESS_LIST
            if entry.method is not None and (entry.method, entry.path) not in live
        ]
        assert not stale, f"access-list entries point at routes that no longer exist: {stale}"

    def test_no_stale_mcp_entries(self) -> None:
        live = _mcp_tool_ids()
        stale = [
            entry.mcp_tool
            for entry in ACCESS_LIST
            if entry.mcp_tool is not None and entry.mcp_tool not in live
        ]
        assert not stale, f"access-list entries point at MCP tools that no longer exist: {stale}"


class TestGateAgreement:
    def test_rest_current_gate_matches_dependency_tree_only(self, rest_routes, entries_by_key) -> None:
        """current_gate must equal the DEPENDENCY-derived gate — never
        narrowed by an inline check. A route whose handler does an extra
        is_superuser-style check on top of `authenticated` still records
        current_gate=authenticated; the extra check lives in inline_checks.
        """
        mismatches = []
        for method, path, route in rest_routes:
            entry = entries_by_key.get((method, path))
            if entry is None:
                continue
            actual = _dependency_gate(route)
            # An evaluator entry's dependency is CurrentActiveUser; the
            # evaluator half is checked by TestEvaluatorEnforcement.
            expected = (
                CurrentGate.AUTHENTICATED
                if entry.current_gate == CurrentGate.EVALUATOR
                else entry.current_gate
            )
            if actual != expected:
                mismatches.append((method, path, entry.current_gate, actual))
        assert not mismatches, (
            "access-list current_gate disagrees with the route's actual dependency gate "
            f"(method, path, recorded, actual): {mismatches}"
        )

    def test_mcp_current_gate_is_authenticated(self, entries_by_key) -> None:
        """MCP tools all sit behind the FastMCP OAuth session — the transport-
        level floor is `authenticated` for every one of them; anything
        narrower is an inline_checks fact, not a different current_gate."""
        wrong = [
            entry.mcp_tool
            for entry in ACCESS_LIST
            if entry.mcp_tool is not None and entry.current_gate != CurrentGate.AUTHENTICATED
        ]
        assert not wrong, f"MCP entries with current_gate != authenticated: {wrong}"

    def test_inline_checks_tokens_are_reachable_from_source(self, rest_routes) -> None:
        """Every token in inline_checks must actually be found by the same
        one-hop reachable-source scan the generator uses — so a removed
        check fails this test, not just a stale docstring."""
        by_key = {(m, p): r for m, p, r in rest_routes}
        mismatches = []
        for entry in ACCESS_LIST:
            if not entry.inline_checks or entry.method is None:
                continue
            route = by_key.get((entry.method, entry.path))
            if route is None:
                continue
            actual = set(_inline_checks(route))
            missing = set(entry.inline_checks) - actual
            if missing:
                mismatches.append((entry.method, entry.path, sorted(missing)))
        assert not mismatches, (
            f"inline_checks tokens not found in reachable source (method, path, missing): {mismatches}"
        )


class TestConsistency:
    def test_permission_entries_have_permission_and_boundary(self) -> None:
        # AccessEntry's own validator already enforces this at construction
        # time; re-assert here so a future relaxation of the model doesn't
        # silently drop the guarantee.
        widening = {
            InlineEffect.WIDENS_FOR_SUPERUSER,
            InlineEffect.WIDENS_FOR_BYPASS,
            InlineEffect.WIDENS_FOR_PERMISSION,
        }
        for entry in ACCESS_LIST:
            if entry.access_class == AccessClass.PERMISSION:
                assert entry.permission, entry
            if entry.permission:
                assert entry.boundary, entry
            else:
                assert entry.boundary is None, entry
            if entry.permission and entry.access_class != AccessClass.PERMISSION:
                assert entry.inline_effect in widening, entry

    def test_catalogued_permission_matches_action_scopes(self) -> None:
        catalog_by_id = {op.operation_id: op for op in OPERATION_CATALOG}
        mismatches = []
        for entry in ACCESS_LIST:
            if entry.operation_id is None or entry.permission is None:
                continue
            op = catalog_by_id.get(entry.operation_id)
            if op is None:
                mismatches.append((entry.operation_id, "no such catalog operation"))
                continue
            if entry.permission not in op.action_scopes:
                mismatches.append((entry.operation_id, entry.permission, op.action_scopes))
        assert not mismatches, f"permission not in catalogued action_scopes vocabulary: {mismatches}"

    def test_permission_domains_are_in_the_closed_vocabulary(self) -> None:
        # AccessEntry's own validator already enforces this at construction
        # time (see PERMISSION_DOMAINS); re-assert here for the same reason
        # as test_permission_entries_have_permission_and_boundary above.
        unknown = []
        for entry in ACCESS_LIST:
            if entry.permission is None:
                continue
            try:
                parse_permission(entry.permission)
            except ValueError as exc:
                unknown.append((entry.key, str(exc)))
        assert not unknown, f"permission outside the grammar or PERMISSION_DOMAINS: {unknown}"

    # A (domain, current_gate) group is allowed mixed boundaries only when the
    # domain is one of the intentionally-collapsed multi-resource buckets
    # (settings/metrics/platform) or genuinely holds two differently-scoped
    # sub-resources under the same gate — each entry's own `reason` states
    # which. Any OTHER (domain, gate) group must use one boundary throughout:
    # the same resource's read and write routes can't arbitrarily disagree.
    _ALLOWED_MIXED_BOUNDARY_GROUPS = {
        # Settings bucket: some sub-resources are inherently global (AI
        # pricing, branding), others inherently per-org (OAuth SSO config,
        # embed secrets, workflow signing keys) — see the domain description.
        ("settings", CurrentGate.SUPERUSER),
        # The same settings vocabulary covers Global platform settings and
        # organization-backed settings such as workflow keys.
        ("settings", CurrentGate.EVALUATOR),
        ("settings", CurrentGate.AUTHENTICATED),
        # Metrics bucket: ROI reports are per-org; the rest (audit,
        # cross-org dashboards, scheduler diagnostics) are platform-wide.
        ("metrics", CurrentGate.SUPERUSER),
        # Report aggregates are organization-backed; scheduler diagnostics
        # remain Global under the metrics vocabulary.
        ("metrics", CurrentGate.EVALUATOR),
        # Platform bucket: the org-scoped external-service registry
        # (/api/services/*) sits alongside genuinely global maintenance/
        # packages/github/kubernetes/worker admin.
        ("platform", CurrentGate.SUPERUSER),
        # Services are organization-backed platform resources, while queue
        # and maintenance operations are Global.
        ("platform", CurrentGate.AUTHENTICATED),
        # Execution cleanup spans Global worker state, while diagnostics and
        # retained runs are organization-backed.
        ("executions", CurrentGate.EVALUATOR),
        # MCP connection definitions can be Global, while gateway resources
        # are organization-backed.
        ("mcp", CurrentGate.AUTHENTICATED),
        # Solution deployment is Global; Solution-owned resources are scoped
        # to the installation organization.
        ("solutions", CurrentGate.AUTHENTICATED),
        # Organizations domain: creating an organization has no existing
        # organization to apply to, so it is Platform-boundary; reading,
        # updating and disabling one apply to that organization. The MCP
        # tools inherit the same split (authenticated transport floor).
        ("organizations", CurrentGate.SUPERUSER),
        ("organizations", CurrentGate.AUTHENTICATED),
        ("organizations", CurrentGate.EVALUATOR),
        # required-instructions (settings, folded in above) has a
        # platform-wide GET/PUT and a deliberate per-org
        # /organizations/{organization_id} variant (see reason text).
    }

    def test_same_domain_same_gate_entries_share_one_boundary(self) -> None:
        groups: dict[tuple[str, CurrentGate], set[str]] = {}
        for entry in ACCESS_LIST:
            if entry.permission is None:
                continue
            domain = parse_permission(entry.permission).domain
            groups.setdefault((domain, entry.current_gate), set()).add(entry.boundary)
        unjustified = {
            key: boundaries
            for key, boundaries in groups.items()
            if len(boundaries) > 1 and key not in self._ALLOWED_MIXED_BOUNDARY_GROUPS
        }
        assert not unjustified, (
            "same (permission domain, current_gate) group uses more than one "
            f"boundary with no listed justification: {unjustified}"
        )


# The enforcement helpers that name an evaluator entry by its operation key
# (``src.services.authorization.enforce``). In a module that calls one, the
# operation keys are the string constants passed to those calls, passed to
# any call as an ``operation=`` keyword, or bound to a module-level
# ``*_OPERATION`` name or a local ``operation`` variable (how a handler names
# the key it passes along to a helper).
# The shared Identity adapter loads the target and enforces its exact
# operation through require_operation, including organization/privilege checks.
_ENFORCE_CALLS = {"require_operation", "authorize_operation", "operation_reach", "allows_operation", "_managed_identity"}
_REPORT_SCOPE_HELPER = "report_scope"


def _uses_request_operation_key(source: str) -> bool:
    """Recognize the exact method + matched route key passed to enforcement."""
    expected = ast.parse('f"{request.method} {request.scope[\'route\'].path}"', mode="eval").body
    return any(
        isinstance(node, ast.Call)
        and _terminal_name(node.func) == "authorize_operation"
        and len(node.args) >= 3
        and ast.dump(node.args[2]) == ast.dump(expected)
        for node in ast.walk(_parse_source(source))
    )


def _enforced_operation_keys() -> set[str]:
    keys: set[str] = set()
    for root in ("src", "shared"):
        for path in sorted((_API_ROOT / root).rglob("*.py")):
            tree = ast.parse(path.read_text(), filename=str(path))
            calls = [
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and (node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", None))
                in _ENFORCE_CALLS
            ]
            report_scope_calls = [
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.Call) and _terminal_name(node.func) == _REPORT_SCOPE_HELPER
            ]
            if (not calls and not report_scope_calls) or path.name == "enforce.py":
                continue
            for call in calls:
                keys |= {
                    arg.value
                    for arg in call.args
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                }
            # ``report_scope`` is a shared exact-operation adapter: it first
            # obtains ``operation_reach`` and then calls
            # ``require_operation`` for a selected org or Global target.
            # A literal second argument is therefore the same exact-key
            # proof as a direct enforcement call, not a loose helper match.
            keys |= {
                call.args[1].value
                for call in ast.walk(tree)
                if isinstance(call, ast.Call)
                and _terminal_name(call.func) == _REPORT_SCOPE_HELPER
                and len(call.args) >= 2
                and isinstance(call.args[1], ast.Constant)
                and isinstance(call.args[1].value, str)
            }
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    keys |= {
                        kw.value.value
                        for kw in node.keywords
                        if kw.arg == "operation"
                        and isinstance(kw.value, ast.Constant)
                        and isinstance(kw.value.value, str)
                    }
            for node in ast.walk(tree):
                if not (
                    isinstance(node, ast.Assign)
                    and isinstance(node.value, ast.Constant)
                    and isinstance(node.value.value, str)
                ):
                    continue
                for target in node.targets:
                    if isinstance(target, ast.Name) and (
                        target.id == "operation" or target.id.endswith("_OPERATION")
                    ):
                        keys.add(node.value.value)
    # Router-level dependencies authorize using the matched route, avoiding
    # a second hand-maintained list of operations in each router. Inspect
    # the live dependency tree, so a detached helper cannot satisfy this.
    for method, path, route in _rest_routes():
        if any(
            _uses_request_operation_key(inspect.getsource(call))
            for call in _custom_dependency_callables(route)
        ):
            keys.add(f"{method} {path}")
    return keys


class TestEvaluatorEnforcement:
    """An ``evaluator`` entry is a route cut over to the R3 evaluator: the
    code must decide it through the enforcement helper, by the entry's
    operation key, and every key the code decides by must be an evaluator
    entry. The helpers must also record the decision; matching a helper name
    or a loose permission string is not evidence of an enforced judgment."""

    @pytest.mark.parametrize(
        ("key", "recognized"),
        [
            ('f"{request.method} {request.scope[\'route\'].path}"', True),
            ('f"{request.method} {request.url.path}"', False),
            ('"settings.read"', False),
        ],
    )
    def test_dynamic_dependency_requires_the_matched_operation_key(self, key, recognized):
        source = f"async def gate(request, db, user):\n    await authorize_operation(db, user, {key}, GLOBAL)\n"
        assert _uses_request_operation_key(source) is recognized

    def test_every_evaluator_entry_is_enforced(self) -> None:
        enforced = _enforced_operation_keys()
        missing = [
            enforce.operation_key(entry)
            for entry in ACCESS_LIST
            if entry.current_gate == CurrentGate.EVALUATOR and enforce.operation_key(entry) not in enforced
        ]
        assert not missing, f"evaluator entries no handler or service decides: {missing}"

    def test_operation_enforcement_records_the_matched_decision(self) -> None:
        """The exact-key proof above reaches ``require_operation`` (directly
        or through ``authorize_operation``). Keep the recording contract
        explicit so a future refactor cannot retain route-shaped strings but
        silently turn enforcement into a report-only predicate."""
        def records_decision(func: object) -> bool:
            return any(
                isinstance(node, ast.Call)
                and _terminal_name(node.func) == "_note_enforced_decision"
                and [_terminal_name(arg) for arg in node.args] == ["caller", "entry", "target"]
                for node in ast.walk(_parse_source(_function_source(func)))
            )

        assert records_decision(enforce.require_operation)
        assert records_decision(enforce.require_named_permission)

    def test_every_enforced_key_is_an_evaluator_entry(self) -> None:
        evaluator_keys = {
            enforce.operation_key(entry)
            for entry in ACCESS_LIST
            if entry.current_gate == CurrentGate.EVALUATOR and entry.mcp_tool is None
        }
        operation_like = {key for key in _enforced_operation_keys() if "." in key or " /" in key}
        stray = sorted(operation_like - evaluator_keys)
        assert not stray, f"enforcement helper called with a key that is not an evaluator entry: {stray}"

    def test_evaluator_entries_are_permission_class_rest_routes(self) -> None:
        wrong = [
            entry.key
            for entry in ACCESS_LIST
            if entry.current_gate == CurrentGate.EVALUATOR
            and (entry.mcp_tool is not None or entry.access_class != AccessClass.PERMISSION)
        ]
        assert not wrong, f"evaluator entries must be permission-class REST routes: {wrong}"


class TestMcpMatchesRest:
    def test_bound_mcp_tools_inherit_their_rest_entry(self, entries_by_key) -> None:
        catalog_by_mcp = _catalog_by_mcp()
        tool_ids = _mcp_tool_ids()
        mismatches = []
        for name in tool_ids:
            op = catalog_by_mcp.get(name)
            if op is None or op.rest is None:
                continue
            rest_key = (op.rest.method, op.rest.path)
            rest_entry = entries_by_key.get(rest_key)
            mcp_entry = entries_by_key.get(name)
            if rest_entry is None or mcp_entry is None:
                continue
            if (mcp_entry.access_class, mcp_entry.permission, mcp_entry.boundary) != (
                rest_entry.access_class,
                rest_entry.permission,
                rest_entry.boundary,
            ):
                mismatches.append((name, rest_key))
        assert not mismatches, f"MCP tool entry disagrees with its bound REST route's entry: {mismatches}"


class TestInlineEffect:
    """`inline_effect` says what an inline check does to the caller; the R2c
    decision matrix reads it, so it must be present wherever a check is."""

    def test_required_when_inline_checks_are_present(self) -> None:
        with pytest.raises(ValueError, match="inline_effect is required"):
            AccessEntry(
                method="GET",
                path="/x",
                access_class=AccessClass.PERSONAL,
                current_gate=CurrentGate.AUTHENTICATED,
                inline_checks=("is_superuser",),
                reason="test",
            )

    def test_may_stand_without_tokens_when_the_check_is_deeper(self) -> None:
        entry = AccessEntry(
            method="GET",
            path="/x",
            access_class=AccessClass.PERSONAL,
            current_gate=CurrentGate.AUTHENTICATED,
            inline_effect=InlineEffect.DENY_UNLESS_SUPERUSER,
            reason="test",
        )
        assert entry.inline_checks == ()

    def test_every_entry_with_inline_checks_has_an_effect(self) -> None:
        missing = [e.key for e in ACCESS_LIST if e.inline_checks and e.inline_effect is None]
        assert not missing, f"entries with inline_checks but no inline_effect: {missing}"

    def test_entries_with_an_effect_but_no_tokens_say_where_the_check_lives(self) -> None:
        unexplained = [
            e.key
            for e in ACCESS_LIST
            if e.inline_effect is not None and not e.inline_checks and "one-hop" not in e.reason
        ]
        assert not unexplained, f"inline_effect without inline_checks needs a reason naming where: {unexplained}"

    def test_bound_mcp_tools_share_their_rest_routes_effect(self, entries_by_key) -> None:
        catalog_by_mcp = _catalog_by_mcp()
        mismatches = []
        for name in _mcp_tool_ids():
            op = catalog_by_mcp.get(name)
            if op is None or op.rest is None:
                continue
            rest_entry = entries_by_key.get((op.rest.method, op.rest.path))
            mcp_entry = entries_by_key.get(name)
            if rest_entry is None or mcp_entry is None or mcp_entry.inline_effect is None:
                continue
            if rest_entry.inline_effect not in (None, mcp_entry.inline_effect):
                mismatches.append((name, mcp_entry.inline_effect, rest_entry.inline_effect))
        assert not mismatches, f"MCP tool effect differs from its bound REST route: {mismatches}"


class TestPermissionOnOtherClasses:
    """A permission on a class other than ``permission`` gates only the
    elevated branch, so it needs a boundary and a widening effect."""

    def _personal(self, **kwargs) -> AccessEntry:
        return AccessEntry(
            method="GET",
            path="/x",
            access_class=AccessClass.PERSONAL,
            current_gate=CurrentGate.AUTHENTICATED,
            reason="test",
            **kwargs,
        )

    def test_accepted_with_a_boundary_and_a_widening_effect(self) -> None:
        entry = self._personal(
            inline_effect=InlineEffect.WIDENS_FOR_SUPERUSER,
            permission="platformjobs.read.all",
            boundary="organization",
        )
        assert entry.permission == "platformjobs.read.all"

    def test_rejected_without_a_widening_effect(self) -> None:
        with pytest.raises(ValueError, match="gates only the elevated branch"):
            self._personal(
                inline_effect=InlineEffect.NO_CALLER_EFFECT,
                permission="platformjobs.read.all",
                boundary="organization",
            )

    def test_rejected_without_a_boundary(self) -> None:
        with pytest.raises(ValueError, match="boundary is required when permission is set"):
            self._personal(inline_effect=InlineEffect.WIDENS_FOR_SUPERUSER, permission="platformjobs.read.all")

    def test_boundary_without_a_permission_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="boundary must be unset"):
            self._personal(boundary="organization")


class TestIntendedChangeCoverage:
    """Any entry that admits a provider-org non-admin beyond a customer
    member — engine_or_bypass gate, an inline has_scope_bypass /
    mcp_write_scope_bypass check, or an inline effect that admits or widens
    for scope-bypass callers — must say so via intended_change, unless
    its reason already states why permanent provider-org access is
    intended (none currently do)."""

    def test_bypass_admitting_entries_have_intended_change(self) -> None:
        missing = []
        for entry in ACCESS_LIST:
            admits_bypass = _admits_provider_bypass(entry)
            if admits_bypass and not entry.intended_change:
                missing.append(entry.key)
        assert not missing, (
            f"entries admitting provider-org bypass with no intended_change: {missing}"
        )

    def test_intended_change_only_on_bypass_admitting_entries(self) -> None:
        """Catch drift the other way too: intended_change should not be set
        on an entry that doesn't actually admit bypass — it would be a
        stale note left over from a removed check."""
        extra = []
        for entry in ACCESS_LIST:
            admits_bypass = _admits_provider_bypass(entry)
            if entry.intended_change and not admits_bypass:
                extra.append(entry.key)
        assert not extra, f"intended_change set without a bypass-admitting gate/check: {extra}"


def _entry_target(entry: AccessEntry) -> str:
    return f"MCP {entry.mcp_tool}" if entry.mcp_tool else f"{entry.method} {entry.path}"


@pytest.fixture(scope="module")
def entry_functions() -> dict:
    """Every entry's reached functions, scanned once for both rules below."""
    routes: dict = {(m, p): r for m, p, r in _rest_routes()}
    routes |= {("WS", _openapi_path(r.path)): r for r in app.routes if isinstance(r, WebSocketRoute)}
    return {entry.key: _entry_functions(entry, routes) for entry in ACCESS_LIST}


@pytest.fixture(scope="module")
def scanned_functions(entry_functions) -> dict[str, list[tuple[str, str]]]:
    """Entry label → reached ``(qualified name, source)``: every access-list
    entry plus every extra entry point (B6)."""
    by_target = {_entry_target(entry): entry_functions[entry.key] for entry in ACCESS_LIST}
    return by_target | _extra_entry_functions()


# Every elevated-check site, mapped to what replaces the flag at the cutover:
#   "reach": the flag only widens which organizations or rows the caller
#            sees; it becomes the run user's reach.
#   "route": the site is a route's own gate (a superuser/bypass dependency
#            or the evaluator's admin short-circuit); the entry's named
#            permission replaces it.
#   "delete": a follow-up change removes the branch outright.
#   "cutover": closed at the cutover (workflows stop calling as superuser,
#            Redis-held authority goes).
#   "system": internal work on an object an entry already authorized (a
#            platform job, an import); it moves to the platform service
#            principal at the cutover.
#   "actor_facts": copies current persisted actor facts into a bounded
#            runtime context; it cannot grant an authority.
#   "current_role_derivation": builds the current role/reach facts that
#            named permission enforcement consumes.
#   "internal_authorized_resource": reads state named by a previously
#            verified runtime authority, with no caller-selected target.
#   "credential_schema": validates an exact credential wire shape; legacy
#            privilege fields are format markers, never permission grants.
#            Current durable runtime facts decide authority separately.
#   a permission string: the power the flag unlocks. No such permission is
#            held by the User or Platform Operator role.
# A site with several checks maps to a tuple of these. Each entry is
# (count, replacement): count is the number of elevated-check nodes the
# function holds (``_elevated_site_nodes``), so a new elevated branch in a
# registered function fails until it is counted and its replacement named.
_ELEVATED_SITES: dict[str, tuple[int, str | tuple[str, ...]]] = {
    # Every current site is a verified fact copy, role/reach derivation, a
    # post-gate internal load, exact credential schema, or the reviewed
    # Platform Admin self-edit bridge.
    "bifrost.cli._run_direct": (2, "actor_facts"),
    "bifrost.solution_dev.function_host.set_dev_execution_context": (2, "actor_facts"),
    "shared.claims.preresolve._load_source_policies": (1, "internal_authorized_resource"),
    "shared.event_emission.emit_topic_event": (1, "current_role_derivation"),
    # Both form routes authorize the persisted form before this provider lookup;
    # callers cannot select a provider outside that form's configured fields.
    "shared.form_provider._resolve_provider": (1, "internal_authorized_resource"),
    "shared.form_provider.execute_form_field_provider": (2, "internal_authorized_resource"),
    "shared.form_execution.create_form_execution_context": (1, "actor_facts"),
    "shared.form_publication._resolve_form_workflow": (1, "internal_authorized_resource"),
    # Excludes protected recipients at issuance and redemption.
    "shared.magic_login._eligible": (1, "current_role_derivation"),
    "shared.sdk_agent_runs.enqueue_sdk_agent_run": (2, "actor_facts"),
    "shared.sdk_config.get_sdk_config_value": (1, "internal_authorized_resource"),
    "shared.sdk_config.list_sdk_config_values": (1, "internal_authorized_resource"),
    "shared.sdk_integrations.get_sdk_integration_dict": (2, "internal_authorized_resource"),
    "shared.sdk_integrations.refresh_sdk_oauth_token": (2, "current_role_derivation"),
    "shared.sdk_table_metadata.delete_sdk_table": (1, "internal_authorized_resource"),
    "shared.sdk_table_metadata.list_sdk_tables": (1, "internal_authorized_resource"),
    "shared.sdk_users.bulk_update_users": (1, "current_role_derivation"),
    "shared.sdk_users.create_user": (4, "current_role_derivation"),
    "shared.sdk_users.list_users": (2, "current_role_derivation"),
    "shared.sdk_users.update_user": (9, "current_role_derivation"),
    "shared.sdk_workflow_execution.execute_sdk_workflow": (5, "current_role_derivation"),
    "shared.system_account_guard.is_system_account": (1, "actor_facts"),
    "shared.unattended_execution.create_unattended_context": (2, "actor_facts"),
    "shared.browser_impersonation.validate_browser_impersonation": (2, "actor_facts"),
    "src.core.auth._get_current_user_optional": (3, "actor_facts"),
    "src.core.auth.get_original_human_user": (2, "actor_facts"),
    "src.core.auth.get_current_user_ws": (3, "actor_facts"),
    "src.jobs.consumers.workflow_execution.WorkflowExecutionConsumer.process_message": (4, "actor_facts"),
    "src.jobs.consumers.workflow_execution._legacy_unattended_pending_actor": (3, "actor_facts"),
    "src.jobs.consumers.agent_run._load_acting_user": (2, "actor_facts"),
    "src.jobs.consumers.agent_run._load_run_as": (3, "actor_facts"),
    "src.jobs.platform.application_publish.run_application_publish": (1, "internal_authorized_resource"),
    "src.jobs.schedulers.deferred_execution_promoter._pending_record": (2, "actor_facts"),
    "src.repositories.oauth.OAuthTokenRepository.get_exact_org_level_for_provider": (1, "internal_authorized_resource"),
    "src.repositories.oauth.OAuthTokenRepository.get_org_level_for_provider": (1, "internal_authorized_resource"),
    "src.repositories.org_scoped.OrgScopedRepository._authenticated_tier_grants": (1, "internal_authorized_resource"),
    "src.repositories.users.UserRepository.has_any_users": (1, "internal_authorized_resource"),
    "src.routers.agent_runs.execute_agent_run": (2, "actor_facts"),
    "src.routers.agent_runs.rerun_agent_run": (2, "actor_facts"),
    "src.routers.auth.get_frame_signin_settings": (1, "route"),  # Instance-wide framing policy is Platform Admin only.
    "src.routers.auth.get_magic_login_admin_settings": (1, "route"),  # Instance-wide framing policy is Platform Admin only.
    "src.routers.auth.get_current_user_info": (2, "actor_facts"),
    "src.routers.auth.register_user": (4, "actor_facts"),
    "src.routers.endpoints.execute_endpoint": (1, "internal_authorized_resource"),
    "src.routers.files._test_principal": (2, "actor_facts"),
    "src.routers.forms.execute_startup_workflow": (3, "internal_authorized_resource"),
    "src.routers.forms.submit_form": (5, "internal_authorized_resource"),
    # Only interactive Platform Admins may repair App-wide signing or discover
    # new installations. Scoped access to existing connections is checked separately.
    "src.routers.github.configure_app_webhook": (1, "route"),
    "src.routers.github.get_connections": (1, "route"),
    "src.routers.integrations.test_integration_connection": (2, "actor_facts"),
    "src.routers.mcp.get_mcp_asgi_app": (1, "internal_authorized_resource"),
    "src.routers.policy_rules.list_policy_rules": (1, "internal_authorized_resource"),
    "src.routers.profile.delete_avatar": (2, "actor_facts"),
    "src.routers.profile.get_profile": (2, "actor_facts"),
    "src.routers.profile.update_profile": (2, "actor_facts"),
    "src.routers.profile.upload_avatar": (2, "actor_facts"),
    "src.routers.tables.create_table": (1, "internal_authorized_resource"),
    "src.routers.tables.update_table": (1, "internal_authorized_resource"),
    "src.routers.tables.validate_policies": (1, "internal_authorized_resource"),
    # Conversion deliberately adds a current Platform Admin restriction to
    # its named operation gate, both at enqueue and in the durable runner.
    "src.routers.workflow_conversions._admin_caller": (1, "route"),
    "shared.workflow_conversions._require_current_conversion_admin": (1, "route"),
    "src.routers.users.create_user": (2, "actor_facts"),
    "src.routers.users.get_user_forms": (2, "internal_authorized_resource"),
    "src.routers.users.update_user": (2, "actor_facts"),
    "src.routers.websocket._load_policies_for_table": (1, "internal_authorized_resource"),
    "src.services.access_check_policies.load_policy_principal": (1, "actor_facts"),
    "src.services.access_check_policies.load_policy_user_principal": (1, "actor_facts"),
    "src.services.authorization.callers.load_human_caller": (2, "current_role_derivation"),
    "src.services.authorization.enforce.Caller.is_platform_admin": (1, "current_role_derivation"),
    "src.services.authorization.enforce.permitted_organizations": (1, "current_role_derivation"),
    "src.services.authorization.enforce.user_reach": (1, "current_role_derivation"),
    "src.services.authorization.evaluator.decide": (1, "current_role_derivation"),
    "src.services.authorization.explain.RunUser.is_platform_admin": (1, "current_role_derivation"),
    "src.services.authorization.explain.in_reach": (1, "current_role_derivation"),
    "src.services.authorization.explain.load_run_as_target": (3, "current_role_derivation"),
    "src.services.authorization.runtime_auth._principal_from_authority": (1, "actor_facts"),
    # The signed old header must match v1.4.1's shape, but its admin field
    # grants nothing: live DB authority determines the resulting principal.
    "src.services.authorization.runtime_auth._previous_stable_engine_execution_id": (1, "credential_schema"),
    "src.services.authorization.tokens._human_principal": (2, "actor_facts"),
    "src.services.authorization.tokens._workload_principal": (2, "actor_facts"),
    "src.services.authorization.tokens._snapshot_human_claims": (1, "current_role_derivation"),
    "src.services.authorization.tokens.parse_human_claims": (1, "current_role_derivation"),
    "src.services.authorization.tokens.principal_from_claims": (1, "actor_facts"),
    "src.services.chat_runs.create_chat_run": (2, "actor_facts"),
    "src.services.docs_indexer.index_platform_docs": (2, "internal_authorized_resource"),
    "src.services.embeddings.reindex.run_reindex_for_group": (1, "internal_authorized_resource"),
    "src.services.execution.agent_workflow_tools.execute_agent_workflow_tool": (2, "actor_facts"),
    "src.services.execution.async_executor._pending_run": (1, "actor_facts"),
    "src.services.execution.async_executor.enqueue_code_execution": (2, "actor_facts"),
    "src.services.execution.autonomous_agent_executor.AutonomousAgentExecutor.run": (3, "actor_facts"),
    "src.services.execution.engine.execute": (2, "actor_facts"),
    "src.services.execution.engine.execute_service": (2, "actor_facts"),
    "src.services.execution.service.execute_tool": (1, "actor_facts"),
    "src.services.execution.worker.run_execution": (2, "actor_facts"),
    "src.services.execution.worker.run_service": (2, "actor_facts"),
    "src.services.manifest_import.ManifestResolver._resolve_file_policy": (1, "internal_authorized_resource"),
    "src.services.manifest_import.ManifestResolver._resolve_table": (1, "internal_authorized_resource"),
    # Changing a global role relationship can change resource-policy access even
    # when both roles grant zero named permissions.
    "src.services.role_inclusions.change_role_inclusion": (1, "route"),
    "src.services.mcp_server.auth.BifrostAuthProvider.verify_token": (4, "actor_facts"),
    "src.services.mcp_server.gateway.MCPAgentGatewayService._dispatch_delegation": (2, "actor_facts"),
    "src.services.mcp_server.server._get_context_from_token": (3, "actor_facts"),
    "src.services.mcp_server.server._get_runtime_context": (3, "actor_facts"),
    "src.services.mcp_server.server.context_from_principal": (3, "actor_facts"),
    # Shared login policy derives the legacy recovery exclusion from persisted
    # Platform Admin facts; explicit user/org exclusions replace blanket exemption.
    "src.services.oauth_config_service.OAuthConfigService._is_login_method_allowed_for": (1, "current_role_derivation"),
    "src.services.oauth_config_service.OAuthConfigService.get_login_preference_for_settings": (1, "current_role_derivation"),
    "src.services.policy_rule_service.PolicyRuleService._get": (1, "internal_authorized_resource"),
    "src.services.solutions.deploy.SolutionDeployer._upsert_file_policies": (1, "internal_authorized_resource"),
    "src.services.solutions.deploy.SolutionDeployer._upsert_tables": (1, "internal_authorized_resource"),
    "src.services.solutions.workspace_bundle_import.WorkspaceBundleImporter._set_config_values": (1, "internal_authorized_resource"),
    "src.services.solutions.zip_install._apply_config_values": (1, "internal_authorized_resource"),
    "src.services.table_policy_loader.load_resolved_table_policies": (1, "internal_authorized_resource"),
    "src.services.user_access_map._place_for": (1, "current_role_derivation"),
    "src.services.user_access_map.build_access_map": (2, "current_role_derivation"),
    "src.services.user_provisioning.ensure_user_provisioned": (4, "internal_authorized_resource"),
    # Temporary Platform Admin self-edit bridge. The ordinary
    # roleassignments.readwrite gate remains downstream; protected-account
    # changes additionally require this non-everyday permission.
    "src.services.user_role_assignments.replace_role_assignments": (1, "privilegedaccess.readwrite"),
    "src.services.user_role_assignments.authorization_summary": (2, "current_role_derivation"),
}

_SITE_KINDS = {
    "reach",
    "route",
    "delete",
    "cutover",
    "system",
    "actor_facts",
    "current_role_derivation",
    "internal_authorized_resource",
    "credential_schema",
}

# Where a token is minted or a principal is handed on (blind spot B2), and
# what replaces the flag claim: "cutover" (the claim or hand-off goes with
# the flag checks) or "route" (a token minted with no flag claim).
_TOKEN_MINTING_SITES: dict[str, str] = {
    "shared.browser_impersonation.create_browser_impersonation": "cutover",
    "shared.sdk_workflow_execution.insert_scheduled_execution": "cutover",
    "src.core.redis_client.pending_execution_record": "cutover",
    "src.core.security.create_embed_access_token": "route",
    "src.jobs.consumers.workflow_execution.WorkflowExecutionConsumer.process_message": "cutover",
    "src.services.execution.workflow_dispatch.stage_workflow_run": "cutover",
    "src.services.execution.agent_run_service.stage_agent_run_request": "cutover",
    "src.services.execution.async_executor._context_fields": "cutover",
    "src.services.execution.solution_invocation._authorize": "cutover",  # Passes acting and original user facts to the export fork.
    "src.services.mcp_server.auth.BifrostAuthProvider.verify_token": "cutover",
}
_MINTING_KINDS = {"cutover", "route"}

# Owners that only echo a flag into a response, a report, a request body or
# a field rule (B2's dict shape, but nothing is minted or handed on). Each
# is guarded like plumbing.
_FLAG_CARRIERS: dict[str, str] = {
    "bifrost._execution_context.ExecutionContext.to_public_dict": "Shows workflow code the run's own admin bit.",
    "bifrost.users.users.create": "Sends the requested user's flag to the API, which decides.",
    "shared.sdk_context.get_sdk_context": "Reports the caller's own flag in the SDK context response.",
    "shared.sdk_users.UPDATE_FIELD_PERMISSIONS": "Names the permission that changing a user's flag needs.",
    "shared.sdk_users.create_user": "Records the created user's own flag in the audit event.",
    "src.routers.auth._generate_login_tokens": (
        "Audits the authenticated user's current role fact; HumanSubject mints the session token."
    ),
    "src.routers.auth.register_user": "Reports and audits the registered user's current role fact.",
    "src.routers.mcp.mcp_status": "Reports the caller's own flag in the MCP status response.",
    "src.services.authorization.explain._run_user_step": "Copies the run user's flag into an explain trace.",
    "src.services.service_claim.ServiceClaimLoop._launch_claimed": "Copies the pinned run user's current role fact into parent-owned child context; runtime authorization reloads durable authority.",
}

# Any remaining platform-seeded policy on a legacy flag must be deleted.
# The retained role-ID user term is allowlisted by _RETAINED_ROLE_POLICY_FIELDS.
_FLAG_POLICY_SEEDS: dict[str, str] = {}

# Every Redis read (blind spot B10, ``_redis_reads``) is classified, with
# the number of reads the function makes (a new read in a classified
# function fails until it is counted). An authority read feeds identity,
# authorization or code (who a run is for, a role, a sign-in code, a lock's
# owner, a module's source, an embed's grant, a result a waiting caller
# trusts); workflow code can write Redis today, so each one closes at the
# cutover.
_REDIS_AUTHORITY_READS: dict[str, tuple[int, str]] = {
    "bifrost._logging.append_log_to_stream": (2, "cutover"),
    "bifrost._logging.append_log_to_stream_async": (2, "cutover"),
    "bifrost._logging.read_logs_from_stream": (1, "cutover"),
    "shared.app_frame_signin.consume_app_frame_signin_code": (1, "cutover"),  # One-time browser handoff to a durable human session.
    "shared.browser_impersonation.revoke_browser_impersonation_marker": (1, "cutover"),
    "shared.browser_impersonation.validate_browser_impersonation": (1, "cutover"),
    "shared.device_auth.decide_device_login": (2, "cutover"),  # Index GET and atomic decision EVAL.
    "shared.form_runtime.load_startup_result": (1, "cutover"),
    "shared.form_runtime.validate_embed_upload_references": (1, "cutover"),
    "shared.github_git_app._user_token": (1, "cutover"),  # Encrypted GitHub setup credential.
    "shared.github_git_app.GitAppCredentials.get_token": (2, "cutover"),  # Installation credential and cooldown.
    "shared.role_cache.get_user_roles": (1, "cutover"),
    "shared.sdk_agent_runs.get_sdk_agent_run": (1, "cutover"),
    "src.core.embed_middleware.embed_session_owns_execution": (1, "cutover"),
    "src.core.locks.DistributedLockService.extend_lock": (1, "cutover"),
    "src.core.locks.DistributedLockService.release_lock": (1, "cutover"),
    "src.core.module_cache.get_module": (2, "cutover"),  # Source read and generation-fenced refill.
    "src.core.module_cache.get_module_resolution_generation": (1, "cutover"),
    "src.core.module_cache.read_module_resolution": (2, "cutover"),  # Generation, then the metadata it guards.
    "src.core.module_cache.refresh_modules_from_directory": (1, "cutover"),  # Executable-source index reconciliation.
    "src.core.module_cache.set_module_resolution_cache": (1, "cutover"),
    "src.core.module_cache_sync._get_cached_module_resolution": (2, "cutover"),
    "src.core.module_cache_sync._get_exact_scoped_module": (1, "cutover"),
    "src.core.module_cache_sync.get_module_sync": (1, "cutover"),
    "src.core.redis_client.RedisClient.get_endpoint_workflow_cache": (1, "cutover"),
    "src.core.redis_client.RedisClient.get_workflow_metadata_cache": (1, "cutover"),
    "src.core.redis_client.RedisClient.wait_for_result": (1, "cutover"),
    "src.core.requirements_cache.get_requirements": (2, "cutover"),
    "src.core.requirements_cache.get_requirements_sync": (1, "cutover"),
    "src.repositories.organizations.OrganizationRepository._get_from_cache": (1, "cutover"),
    "src.routers.auth.exchange_device_token": (1, "cutover"),
    "src.routers.oauth_sso.oauth_callback": (1, "cutover"),
    "src.services.app_storage.AppStorageService.get_render_cache": (1, "cutover"),
    "src.services.execution.agent_run_service.wait_for_agent_run_result": (1, "cutover"),
    "src.services.execution.solution_invocation._get_grant": (1, "cutover"),  # Signed, call-bound grant with live principal revalidation.
    "src.services.github_sync.GitHubSyncService.load_connect_preview": (1, "cutover"),
    "src.services.legacy_broker_drain._redis_json": (1, "cutover"),
    "src.services.legacy_broker_drain.recover_agent_run": (1, "cutover"),
    "src.services.legacy_broker_drain.recover_workflow_run": (2, "cutover"),
    "shared.app_connections.begin_mcp_connection": (1, "cutover"),  # One-way import of legacy callback metadata into the durable registry.
    "shared.app_connections._pending_mcp": (1, "cutover"),  # Signed state is authenticated before consent.
    "shared.app_connections.decide_app_connection": (1, "cutover"),  # One-time, user-bound consent consumes state.
    "src.services.mcp_server.auth.BifrostAuthProvider._token": (1, "cutover"),
    "shared.runtime_io.service_control": (2, "internal_authorized_resource"),
    "src.services.notification_service.NotificationService._is_admin_notification": (1, "cutover"),
    "src.services.notification_service.NotificationService.dismiss_notification": (1, "cutover"),
    "src.services.notification_service.NotificationService.get_notification": (1, "cutover"),
    "src.services.notification_service.NotificationService.get_user_notifications": (3, "cutover"),
    "src.services.passkey_service.PasskeyService.verify_authentication": (1, "cutover"),
    "src.services.passkey_service.PasskeyService.verify_registration": (1, "cutover"),
    "src.services.passkey_service.PasskeyService.verify_setup_registration": (1, "cutover"),
}
# Redis reads whose value never reaches a principal, a token, an
# authorization decision or code loading: (count, reason).
_REDIS_PLAIN_READS: dict[str, tuple[int, str]] = {
    "src.services.github_webhook.receive": (1, "Replay marker checked after delivery authentication."),
    "bifrost._logging.recover_terminal_execution_logs": (
        1, "Bounded maintenance scan for terminal execution-log streams.",
    ),
    "bifrost._logging.stage_logs_to_postgres": (
        1, "Reads the Redis source stream before staging durable log rows.",
    ),
    "shared.role_cache.invalidate_role": (1, "Scans role-cache entries to delete them."),
    "shared.runtime_modules.read_runtime_modules": (
        1,
        "Worker-reported installed import roots for permission-scan diagnostics; never grants access or loads code.",
    ),
    "src.core.cache.data_provider_cache.get_cached_result": (1, "Cached data-provider options for a form field."),
    "src.core.cache.keys._current_global_version": (1, "Cache version counter."),
    "src.core.cache.keys.config_hash_key_versioned": (
        1, "Organization cache invalidation generation; does not grant access or select a principal.",
    ),
    "src.core.locks.DistributedLockService.get_lock_info": (1, "Lock diagnostics."),
    "src.core.module_cache.clear_module_cache": (1, "Lists cached module keys to delete them."),
    "src.core.pubsub.publish_chat_run_event": (
        1, "Returns a sequence for a chat event; subscriber authorization is checked separately.",
    ),
    "src.core.pubsub.replay_chat_run_events": (
        1,
        "Replays a chat run's events to a subscriber authorized for the run.",
    ),
    "src.core.rate_limit.RateLimiter.get_remaining": (1, "Rate-limit counter."),
    "src.core.redis_client.RedisClient.check_agent_run_cancel_flag": (1, "Cancel flag; only stops a run."),
    "src.core.redis_client.RedisClient.get": (
        1,
        "Generic accessor; each caller reads through a redis-named receiver and is classified itself.",
    ),
    "src.core.redis_client.RedisClient.get_active_execution": (
        1,
        "Which worker holds a running execution (timeouts, cancel).",
    ),
    "src.core.repo_dirty.get_repo_dirty_since": (1, "Workspace dirty timestamp."),
    "src.jobs.consumers.agent_run.AgentRunConsumer._cancel_watcher": (1, "Cancel flag; only stops a run."),
    "src.jobs.schedulers.worker_metrics_sampling.sample_worker_metrics": (1, "Worker metrics."),
    "src.jobs.schedulers.workflow_operation_usage_flush._drain_day_key": (1, "Operation usage counters."),
    "src.jobs.schedulers.usage_metering_flush._stage_day_key": (
        5,
        "Stages and recovers Reporting activity counter batches.",
    ),
    "src.services.usage_metering.record_resource_activity": (
        1,
        "Atomically preserves one reporting activity high-water mark.",
    ),
    "src.repositories.config.ConfigRepository.get_for_sdk": (
        1, "Point read of database-backed config after caller authorization; external callers bypass this cache.",
    ),
    "src.repositories.config.ConfigRepository.merged_for_sdk": (
        3,
        "Database-backed config for an authorized caller; external callers bypass this cache. "
        "The scanner also counts two completion-marker dict.get calls on the hgetall result.",
    ),
    "src.routers.events._get_rate_limited_count": (1, "Rate-limit counter."),
    "src.routers.health.check_redis": (1, "Health probe."),
    "src.routers.jobs.get_job_status": (2, "Status of a job the caller started."),
    "src.routers.packages.get_packages_from_workers": (1, "Installed packages reported by workers."),
    "src.routers.platform.workers.get_pool": (3, "Worker pool diagnostics."),
    "src.routers.platform.workers.get_pool_stats": (1, "Worker pool diagnostics."),
    "src.routers.platform.workers.list_pools": (2, "Worker pool diagnostics."),
    "src.routers.platform.workers.recycle_all_processes": (2, "Checks a pool exists before asking it to recycle."),
    "src.routers.platform.workers.recycle_process": (1, "Checks a pool exists before asking it to recycle."),
    "src.services.access_check_writer._Writer._claim": (
        1, "Atomic marker claim: whether a decision is held, complete, or available for this report-only write.",
    ),
    "src.services.access_check_writer._Writer.settle": (
        1, "Checks marker ownership before retaining or releasing a diagnostic deduplication marker.",
    ),
    "src.services.access_check_writer._Writer._write_once": (
        1,
        "Audit-write marker: whether a report-only row is committed or still being inserted.",
    ),
    "src.services.run_retention.deleter.reclaim_orphaned_execution_log_streams": (
        1, "Bounded retention scan for execution-log streams without a durable row.",
    ),
    "src.services.agent_run_step_streams.inspect_orphaned_agent_run_step_streams": (
        1, "Reads the newest step timestamp for an aggregate-only orphan preview; never grants access or loads code.",
    ),
    "src.services.ai_usage_service._notify_missing_pricing": (1, "Notification de-duplication marker."),
    "src.services.ai_usage_service.get_cached_pricing": (1, "Model pricing cache."),
    "src.services.ai_usage_service.get_usage_totals": (1, "AI usage totals cache."),
    "src.services.ai_usage_service.get_used_models": (1, "Models seen in usage."),
    "src.services.embeddings.reindex.is_cancelled": (1, "Cancel flag; only stops a reindex."),
    "src.services.execution.autonomous_agent_executor.AutonomousAgentExecutor._check_cancelled": (
        1,
        "Cancel flag; only stops a run.",
    ),
    "src.services.execution.install_progress.report_phase": (1, "Package install progress."),
    "src.services.file_backend._cached_digest": (
        1,
        "Content digest of one stored object version for file stat and the expected_version conflict check; "
        "never selects a principal, grants access or loads code.",
    ),
    "src.services.notification_service.NotificationService.find_admin_notification_by_title": (
        2,
        "De-duplicates an admin notification before creating one.",
    ),
    "src.services.notification_service.NotificationService.find_admin_notification_by_metadata": (
        2,
        "De-duplicates an admin notification by an id where titles repeat.",
    ),
    "src.services.notification_service.NotificationService.update_notification": (
        1,
        "Rewrites a notification's status for its writer.",
    ),
    "src.services.service_claim.ServiceClaimLoop._clear_reported_memory": (1, "Service memory report."),
    "src.services.service_claim.ServiceClaimLoop._drain_ready": (1, "Service ready flag."),
    "src.services.service_claim.ServiceClaimLoop._report_memory": (1, "Service memory report."),
    "src.services.service_log_flush.flush_attempt_logs": (2, "Moves a service attempt's log lines into the database."),
    "src.services.service_memory.read_service_memory": (1, "Service memory report."),
    "src.services.watch_sessions.active_watch_sessions": (2, "Active CLI watch sessions (diagnostics)."),
    "src.services.work_dispatch.largest_budget": (1, "Largest executor budget the worker controller can launch."),
    "src.services.worker_pool.controller._publish_live": (
        1, "Which worker controllers are live and the builds they run (replacing outdated Jobs).",
    ),
}

# Package-tool subprocesses that pass no ``env=`` (blind spot B12), mapped
# to "hardening". Empty: every one passes a scrubbed environment.
_UNSCRUBBED_SUBPROCESS: dict[str, str] = {}


class TestEveryElevatedCheckHasAScope:
    """Every route and MCP tool names the permission that gates it, except
    public entry points, personal routes and table/file-policy data.
    ``own_private_agent`` always names one. An elevated check (superuser,
    platform admin, provider org, scope bypass) anywhere in any entry's call
    chain names its replacement in ``_ELEVATED_SITES`` — so neither a
    permissioned route nor a public or personal one can unlock something
    extra on a flag without saying what replaces it."""

    _SITE_REGISTERED = {AccessClass.PUBLIC, AccessClass.PERSONAL}
    _POLICY_GOVERNED = {AccessClass.TABLE_POLICY}

    def test_entries_name_a_permission_where_the_rule_requires_one(self, entry_functions) -> None:
        offenders: list[tuple[str, str]] = []
        for entry in ACCESS_LIST:
            if entry.permission or entry.access_class in self._POLICY_GOVERNED:
                continue
            cls = entry.access_class.value
            if entry.access_class in self._SITE_REGISTERED:
                unregistered = sorted(
                    where
                    for where, source in entry_functions[entry.key]
                    if where not in _ELEVATED_SITES and _elevated_site_tokens(source)
                )
                if unregistered:
                    detail = f"elevated-check sites not in _ELEVATED_SITES: {', '.join(unregistered)}"
                    offenders.append((cls, f"{_entry_target(entry)} | {cls} | {detail}"))
                continue
            offenders.append((cls, f"{_entry_target(entry)} | {cls} | needs a permission"))
        offenders.sort()
        assert not offenders, (
            f"{len(offenders)} entries fail the rule (METHOD path | class | why):\n"
            + "\n".join(line for _cls, line in offenders)
        )

    def test_every_elevated_check_site_names_its_replacement(self, scanned_functions) -> None:
        sites: dict[str, tuple[set[str], set[str]]] = {}
        nodes: dict[str, list[str]] = {}
        for target, functions in scanned_functions.items():
            for where, source in functions:
                found = _elevated_site_nodes(source)
                if found:
                    site_tokens, targets = sites.setdefault(where, (set(), set()))
                    site_tokens |= {token for _node, token in found}
                    targets.add(target)
                    nodes[where] = [token for _node, token in found]
        unregistered = []
        for where in sorted(set(sites) - set(_ELEVATED_SITES)):
            tokens, targets = sites[where]
            examples = "; ".join(sorted(targets)[:3])
            unregistered.append(f"{where} | {', '.join(sorted(tokens))} | {len(targets)} entries: {examples}")
        stale = sorted(set(_ELEVATED_SITES) - set(sites))
        miscounted = _site_count_problems(nodes, _ELEVATED_SITES)
        assert not unregistered and not stale and not miscounted, (
            f"{len(unregistered)} elevated-check sites with no replacement in _ELEVATED_SITES "
            "(qualified function | tokens | entries that reach it):\n"
            + "\n".join(unregistered)
            + (f"\n_ELEVATED_SITES entries that are no longer sites: {stale}" if stale else "")
            + "".join(f"\n{line}" for line in miscounted)
        )

    def test_registered_replacements_are_a_site_kind_or_a_permission(self) -> None:
        invalid = []
        for where, (_count, replacement) in sorted(_ELEVATED_SITES.items()):
            items = (replacement,) if isinstance(replacement, str) else replacement
            if not items:
                invalid.append(f"{where}: empty tuple")
            for item in items:
                if item in _SITE_KINDS:
                    continue
                try:
                    parse_permission(item)
                except ValueError as exc:
                    invalid.append(f"{where}: {exc}")
        assert not invalid, (
            "_ELEVATED_SITES replacements that are not a reviewed site kind or permission:\n"
            + "\n".join(invalid)
        )

    def test_site_permissions_are_held_by_neither_user_nor_operator(self) -> None:
        everyday = USER_BASE_PERMISSIONS | PLATFORM_OPERATOR_PERMISSIONS
        held = sorted(
            f"{where}: {item}"
            for where, (_count, replacement) in _ELEVATED_SITES.items()
            for item in ((replacement,) if isinstance(replacement, str) else replacement)
            if item in everyday
        )
        assert not held, (
            "_ELEVATED_SITES permissions that the User or Platform Operator role holds "
            "(a flag replacement must not be an everyday permission):\n" + "\n".join(held)
        )

    def test_plumbing_exclusions_exist_and_never_branch_on_a_flag(self) -> None:
        problems = []
        for qualname in sorted(_ELEVATED_PLUMBING):
            func = _resolve_qualname(qualname)
            if func is None or not inspect.isfunction(func):
                problems.append(f"{qualname}: no such function")
                continue
            deciding = _plumbing_disqualifiers(_parse_source(_function_source(func)))
            if deciding:
                problems.append(f"{qualname}: decides on {sorted(deciding)}")
        assert not problems, "_ELEVATED_PLUMBING entries that are stale or decide something:\n" + "\n".join(
            problems
        )


# Entries that launch or open something shared (a workflow, an agent, an AI
# call, an app or a form), with the launch permissions their call chain
# notes (``note_launch``) where the launched or opened object's organization
# is known. A nested launch can record a stronger capability after the route
# has already authorized the caller; a chat without an agent spends AI directly.
_CHAT_LAUNCH = frozenset({"agents.execute", "ai.execute"})
_LAUNCH_ENTRIES: dict[tuple[str, str] | str, frozenset[str]] = {
    ("GET", "/api/forms/{form_id}/logo"): frozenset({"forms.read", "forms.readbasic"}),
    ("GET", "/api/forms/{form_id}/runtime"): frozenset({"forms.read", "forms.readbasic"}),
    ("GET", "/api/sdk/ai/info"): frozenset({"ai.read"}),
    ("POST", "/api/chat/conversations/{conversation_id}/messages"): _CHAT_LAUNCH,
    ("POST", "/api/chat/runs"): _CHAT_LAUNCH,
    ("POST", "/api/forms/{form_id}/captcha/challenge"): frozenset({"forms.read", "forms.readbasic"}),
    ("POST", "/api/forms/{form_id}/fields/{field_name}/options"): frozenset({"forms.read", "forms.readbasic", "workflows.execute"}),
    ("POST", "/api/forms/{form_id}/startup"): frozenset({"forms.read", "forms.readbasic", "workflows.execute"}),
    ("POST", "/api/forms/{form_id}/submissions"): frozenset({"forms.read", "forms.readbasic", "workflows.execute"}),
    ("POST", "/api/forms/{form_id}/upload"): frozenset({"forms.read", "forms.readbasic"}),
    ("POST", "/api/sdk/ai/complete"): frozenset({"ai.execute"}),
    ("POST", "/api/sdk/ai/stream"): frozenset({"ai.execute"}),
    ("POST", "/api/sdk/artifacts/image"): frozenset({"ai.execute"}),
    ("POST", "/api/workflows/execute"): frozenset({"workflows.execute", "code.execute"}),
    "bifrost_workflow_execute": frozenset({"workflows.execute", "code.execute"}),
}


def _noted_permissions(node: ast.expr) -> set[str]:
    """The permission strings a ``note_power`` call's first argument names:
    a literal, or a ternary choosing between literals."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return _noted_permissions(node.body) | _noted_permissions(node.orelse)
    return {"<computed>"}


def _noted_powers(source: str, helper: str = "note_power") -> set[str]:
    """Every permission a function's own source notes with ``helper``
    (``note_power`` for elevated branches, ``note_launch`` for launches)."""
    return {
        permission
        for node in ast.walk(_parse_source(source))
        if isinstance(node, ast.Call) and _terminal_name(node.func) == helper and node.args
        for permission in _noted_permissions(node.args[0])
    }


class TestEveryPowerIsNoted:
    """A named replacement must be an enforced judgment, not report-only
    telemetry. ``require_permission`` and ``require_named_permission`` both
    record through ``_note_enforced_decision``; the evaluator tripwire above
    proves that recording contract. Launch notes remain separate telemetry."""

    def test_named_permission_entry_points_record_enforced_judgments(self) -> None:
        def records_decision(func: object) -> bool:
            return any(
                isinstance(node, ast.Call)
                and _terminal_name(node.func) == "_note_enforced_decision"
                and [_terminal_name(arg) for arg in node.args] == ["caller", "entry", "target"]
                for node in ast.walk(_parse_source(_function_source(func)))
            )

        assert records_decision(enforce.require_named_permission)
        assert "require_named_permission" in {
            _terminal_name(node.func)
            for node in ast.walk(_parse_source(inspect.getsource(enforce.require_permission)))
            if isinstance(node, ast.Call)
        }

    def test_launch_entries_are_permission_routes(self) -> None:
        by_key = {entry.key: entry for entry in ACCESS_LIST}
        wrong = sorted(
            str(key)
            for key in _LAUNCH_ENTRIES
            if key not in by_key or by_key[key].access_class is not AccessClass.PERMISSION
        )
        assert not wrong, f"_LAUNCH_ENTRIES that are not permission routes: {wrong}"

    def test_launch_notes_match_the_registered_permissions(self, entry_functions) -> None:
        """Launch telemetry records a post-authorization capability.

        Some form launches record ``forms.read`` when the caller holds that
        stronger permission and ``forms.readbasic`` otherwise.  It reports the
        capability used; it does not grant either permission."""
        actual = {
            key: set().union(*(_noted_powers(source, "note_launch") for _where, source in functions))
            for key, functions in entry_functions.items()
        }
        mismatches = {
            key: (sorted(_LAUNCH_ENTRIES.get(key, ())), sorted(notified))
            for key, notified in actual.items()
            if notified or key in _LAUNCH_ENTRIES
            if notified != _LAUNCH_ENTRIES.get(key, frozenset())
        }
        assert not mismatches, f"launch-note registry differs from source:\n{mismatches}"

    def test_app_and_agent_launches_keep_named_resource_judgments(self) -> None:
        """App and Agent launches stopped using report-only ``note_launch``.

        Preserve their useful authorization signal by proving the live
        resource loaders and execution routes require the named permission at
        the persisted resource organization.  This deliberately inspects the
        enforcement call and its target rather than treating a permission
        string or helper name as proof.
        """
        from shared import sdk_agent_runs
        from src.routers import agent_runs, app_code_files, applications

        by_key = {entry.key: entry for entry in ACCESS_LIST}
        app_routes = {
            ("GET", "/api/applications/{app_id}/render"): (
                app_code_files.render_app,
                "apps.readbasic",
            ),
            ("GET", "/api/applications/{app_id}/bundle-manifest"): (
                app_code_files.get_bundle_manifest,
                "apps.readbasic",
            ),
            ("GET", "/api/applications/{app_id}/bundle-asset/{filename}"): (
                app_code_files.get_bundle_asset,
                "apps.readbasic",
            ),
        }
        for key, (route, permission) in app_routes.items():
            entry = by_key[key]
            assert (entry.permission, entry.boundary) == (permission, "organization")
            loader_calls = {
                _terminal_name(node.func)
                for node in ast.walk(_parse_source(inspect.getsource(route)))
                if isinstance(node, ast.Call)
            }
            assert loader_calls & {"get_application_or_404", "_get_application_by_id_or_404"}

        for loader, reference in (
            (applications.get_application_by_id_or_404, "app_id"),
            (applications.get_application_or_404, "slug"),
        ):
            loader_source = _parse_source(inspect.getsource(loader))
            assert any(
                isinstance(node, ast.Call)
                and _terminal_name(node.func) == "_get_application_for_caller"
                and [_terminal_name(arg) for arg in node.args]
                == ["ctx", "caller", reference, "permission"]
                for node in ast.walk(loader_source)
            )
        application_source = _parse_source(inspect.getsource(applications._get_application_for_caller))
        require_calls = [
            node
            for node in ast.walk(application_source)
            if isinstance(node, ast.Call) and _terminal_name(node.func) == "require_named_permission"
        ]
        assert any(
            [_terminal_name(arg) for arg in call.args] == ["caller", "permission", "target_org"]
            for call in require_calls
        )
        assert any(
            isinstance(node, ast.Attribute)
            and node.attr == "organization_id"
            and _terminal_name(node.value) == "application"
            for node in ast.walk(application_source)
        )

        agent_routes = {
            ("POST", "/api/agent-runs/enqueue"): sdk_agent_runs.enqueue_sdk_agent_run,
            ("POST", "/api/agent-runs/execute"): agent_runs.execute_agent_run,
            ("POST", "/api/agent-runs/{run_id}/dry-run"): agent_runs.dry_run_agent_run,
            ("POST", "/api/agent-runs/{run_id}/rerun"): agent_runs.rerun_agent_run,
        }
        for key, route in agent_routes.items():
            entry = by_key[key]
            assert (entry.permission, entry.boundary) == ("agents.execute", "organization")
            calls = [
                node
                for node in ast.walk(_parse_source(inspect.getsource(route)))
                if isinstance(node, ast.Call) and _terminal_name(node.func) == "require_permission"
            ]
            assert any(
                len(call.args) >= 3
                and isinstance(call.args[1], ast.Constant)
                and call.args[1].value == "agents.execute"
                and isinstance(call.args[2], ast.Attribute)
                and call.args[2].attr == "org_id"
                for call in calls
            ), key


def _redis_registry_problems(
    found: dict[str, list[str]],
    authority: dict[str, tuple[int, str]],
    plain: dict[str, tuple[int, str]],
) -> list[str]:
    """Unclassified, stale, double-classified, invalid authority kind and
    miscounted owners: a registered function with a new read fails, named."""
    registered = {**authority, **plain}
    problems = _registry_drift(set(found), set(registered))
    problems += [f"in both: {name}" for name in sorted(set(authority) & set(plain))]
    problems += [
        f"invalid authority kind: {name} ({kind})"
        for name, (_count, kind) in sorted(authority.items())
        if kind not in {"cutover", "internal_authorized_resource"}
    ]
    problems += [
        f"{owner}: registered {registered[owner][0]} read(s), found {len(reads)} ({', '.join(reads)})"
        for owner, reads in sorted(found.items())
        if owner in registered and registered[owner][0] != len(reads)
    ]
    return problems


def _site_count_problems(
    found: dict[str, list[str]], registry: dict[str, tuple[int, str | tuple[str, ...]]]
) -> list[str]:
    """A registered site whose number of elevated-check nodes differs from
    its registered count, named with the tokens found."""
    return [
        f"{where}: registered {registry[where][0]} elevated check(s), found {len(tokens)} ({', '.join(tokens)})"
        for where, tokens in sorted(found.items())
        if where in registry and registry[where][0] != len(tokens)
    ]


def _registry_drift(found: set[str], registered: set[str]) -> list[str]:
    """``unregistered: x`` / ``stale: y`` lines for an inventory against its registry."""
    return [f"unregistered: {name}" for name in sorted(found - registered)] + [
        f"stale: {name}" for name in sorted(registered - found)
    ]


class TestElevatedInventories:
    """Shapes the reachability scan cannot be trusted with are inventoried
    across the whole source instead: token minting and principal hand-offs
    (B2), flag-conditioned seed policies (B9), Redis reads (B10), package
    tools run with the platform's environment (B12), and objects whose own
    flag copy the scan trusts (B11). Each registry fails on an unregistered
    owner and on a stale entry."""

    def test_every_token_minting_site_is_registered(self) -> None:
        found = _inventory(_token_minting)
        drift = _registry_drift(set(found), set(_TOKEN_MINTING_SITES) | set(_FLAG_CARRIERS))
        both = sorted(set(_TOKEN_MINTING_SITES) & set(_FLAG_CARRIERS))
        assert not drift and not both, (
            "token minting / flag hand-off owners vs _TOKEN_MINTING_SITES + _FLAG_CARRIERS:\n"
            + "\n".join(drift + [f"in both: {name}" for name in both])
        )

    def test_minting_replacements_are_cutover_or_route(self) -> None:
        invalid = sorted(f"{k}: {v}" for k, v in _TOKEN_MINTING_SITES.items() if v not in _MINTING_KINDS)
        assert not invalid, "_TOKEN_MINTING_SITES values must be cutover or route:\n" + "\n".join(invalid)

    def test_flag_carriers_only_echo_or_are_registered_sites(self) -> None:
        problems = []
        owned = _nodes_by_owner()
        for qualname in sorted(_FLAG_CARRIERS):
            if qualname not in owned:
                problems.append(f"{qualname}: no such function or module-level name")
                continue
            deciding = _plumbing_disqualifiers(owned[qualname][0])
            if deciding and qualname not in _ELEVATED_SITES:
                problems.append(f"{qualname}: decides on {sorted(deciding)} but is not in _ELEVATED_SITES")
        assert not problems, "_FLAG_CARRIERS entries that are stale or decide something:\n" + "\n".join(problems)

    def test_every_flag_conditioned_seed_policy_is_registered(self) -> None:
        drift = _registry_drift(set(_inventory(_flag_policy_seed)), set(_FLAG_POLICY_SEEDS))
        invalid = sorted(k for k, v in _FLAG_POLICY_SEEDS.items() if v != "delete")
        assert not drift and not invalid, (
            "seeded policy bodies on a flag vs _FLAG_POLICY_SEEDS (value: delete):\n" + "\n".join(drift + invalid)
        )

    def test_every_redis_read_is_classified(self) -> None:
        problems = _redis_registry_problems(_redis_inventory(), _REDIS_AUTHORITY_READS, _REDIS_PLAIN_READS)
        assert not problems, (
            "Redis reads vs _REDIS_AUTHORITY_READS ((count, cutover)) + _REDIS_PLAIN_READS ((count, reason)):\n"
            + "\n".join(problems)
        )

    def test_package_tool_subprocesses_pass_an_environment(self) -> None:
        drift = _registry_drift(set(_subprocess_inventory()), set(_UNSCRUBBED_SUBPROCESS))
        invalid = sorted(k for k, v in _UNSCRUBBED_SUBPROCESS.items() if v != "hardening")
        assert not drift and not invalid, (
            "package-tool subprocesses with no env= vs _UNSCRUBBED_SUBPROCESS (hardening):\n"
            + "\n".join(drift + invalid)
        )

    def test_own_flag_copies_are_built_only_where_the_scan_looks(self, scanned_functions) -> None:
        scanned = {where for functions in scanned_functions.values() for where, _source in functions}
        outside = _unscanned_constructor_sites(scanned | set(_ELEVATED_PLUMBING))
        assert not outside, (
            "classes whose self.<flag> reads the scan trusts are constructed outside every scanned entry "
            "(add the entry point, or the flag copy goes unchecked):\n" + "\n".join(outside)
        )


class TestScannerBlindSpots:
    """Each scanner extension catches its shape in a minimal source."""

    @staticmethod
    def _nodes(source: str) -> list[ast.AST]:
        return list(ast.walk(ast.parse(textwrap.dedent(source))))

    def test_b1_string_keyed_flag_reads_are_tokens(self) -> None:
        source = """
            def check(user, claims):
                if getattr(user, "is_platform_admin", False) or claims.get("is_superuser"):
                    return claims["is_provider_org"]
                claims["is_superuser"] = False
        """
        assert _elevated_tokens_in(textwrap.dedent(source)) == {
            "'is_platform_admin'",
            "'is_superuser'",
            "'is_provider_org'",
        }

    def test_b2_flag_claims_and_token_minting_are_inventoried(self) -> None:
        minted = {t for n in self._nodes("create_access_token({'sub': u.id, 'is_superuser': u.is_superuser})") if (t := _token_minting(n))}
        assert minted == {"create_access_token()", "{'is_superuser': ...}"}
        assert not [n for n in self._nodes("x = {'is_superuser': False}") if _token_minting(n)]

    def test_b3_a_branch_on_a_flag_parameter_is_a_token(self) -> None:
        source = """
            def may_change(target, actor_is_platform_admin, bypass, verbose):
                send(bypass)
                if actor_is_platform_admin and verbose:
                    return target
        """
        assert _elevated_tokens_in(textwrap.dedent(source)) == {"param actor_is_platform_admin"}

    def test_b4_computed_elevating_keywords_are_tokens(self) -> None:
        source = """
            def repos(db, external, admin):
                Repo(db, is_superuser=not external)
                Service(db, bypass=admin)
                Repo(db, is_superuser=False)
        """
        assert _elevated_tokens_in(textwrap.dedent(source)) == {"is_superuser=<computed>", "bypass=<computed>"}

    def test_b5_returned_and_annotated_classes_are_followed(self) -> None:
        from src.core.principal import UserPrincipal
        from src.routers.mcp import _gateway_service
        from src.services.mcp_server.gateway import MCPAgentGatewayService

        lookup = {"UserPrincipal": UserPrincipal, "Optional": typing.Optional, "CurrentUser": auth_mod.CurrentUser}.get
        for annotation in ("UserPrincipal | None", "Optional[UserPrincipal]", "CurrentUser", "'UserPrincipal'"):
            assert _annotated_class(ast.parse(annotation, mode="eval").body, lookup) is UserPrincipal, annotation
        call = ast.parse("_gateway_service(user)", mode="eval").body
        assert _called_class(call, {"_gateway_service": _gateway_service}.get) is MCPAgentGatewayService

    def test_b6_middleware_and_scheduler_entries_are_found(self) -> None:
        from starlette.middleware import Middleware

        from src.core.embed_middleware import EmbedScopeMiddleware

        roots = _middleware_roots([Middleware(EmbedScopeMiddleware)])
        assert [_qualname(r) for r in roots] == ["src.core.embed_middleware.EmbedScopeMiddleware.__call__"]
        assert "promote_due_executions" in {f.__name__ for f in _scheduler_job_functions()}
        labels = set(_extra_entry_roots())
        for label in ("MCP WorkflowTool.run", "MOUNT /", "JOB application.deploy", "CONSUMER AgentRunConsumer",
                      "STARTUP lifespan", "AUTH resolvers", "WORKER process", "SDK bifrost package"):
            assert label in labels, label

    def test_b7_sentinel_identity_checks_are_tokens(self) -> None:
        source = """
            def attribute(user, other):
                if user.user_id == SYSTEM_USER_UUID or str(SYSTEM_USER_ID) == other:
                    return is_engine_user(user)
        """
        assert _elevated_tokens_in(textwrap.dedent(source)) == {
            "== SYSTEM_USER_UUID",
            "== SYSTEM_USER_ID",
            "is_engine_user()",
        }

    def test_b8_flag_reading_properties_are_transitively_tokens(self, monkeypatch) -> None:
        """A property can hide a principal flag read from its call site.

        Keep this edge self-contained: production helpers are intentionally
        deleted when their authority path is retired, while this synthetic
        graph proves the scanner still follows a two-property chain.
        """
        tree = _parse_source(textwrap.dedent("""
            class SyntheticPrincipal:
                @property
                def current_role(self):
                    return self.is_superuser

                @property
                def can_manage(self):
                    return self.current_role
        """))
        monkeypatch.setattr(sys.modules[__name__], "_source_modules", lambda: (("src.synthetic", tree),))
        _principal_token_members.cache_clear()
        try:
            assert {"current_role", "can_manage"} <= _principal_token_members()
        finally:
            _principal_token_members.cache_clear()

    def test_b9_flag_conditioned_policy_bodies_are_inventoried(self) -> None:
        seeded = {t for n in self._nodes("P = {'when': {'user': 'is_provider_org'}}") if (t := _flag_policy_seed(n))}
        assert seeded == {"user: is_provider_org"}
        assert not [n for n in self._nodes("P = {'when': {'user': 'is_platform_admin'}}") if _flag_policy_seed(n)]
        from src.models.contracts.policies import KNOWN_USER_FIELDS
        assert _RETAINED_ROLE_POLICY_FIELDS == {"is_platform_admin"}
        assert _RETAINED_ROLE_POLICY_FIELDS <= KNOWN_USER_FIELDS
        assert not [n for n in self._nodes("P = {'when': {'user': 'email'}}") if _flag_policy_seed(n)]

    def test_b10_redis_reads_are_recognised_by_receiver(self) -> None:
        source = """
            async def read(self, key, cache):
                r = await get_shared_redis()
                await r.get(key)
                await r.getdel(key)
                await r.eval("return redis.call('GET', KEYS[1])", 1, key)
                await r.evalsha("digest", 1, key)
                pending = await self._redis_client.get_pending_execution(key)
                pending.get("user_id")
                await self._redis.hget(key, "f")
                async with get_redis() as conn:
                    await conn.exists(key)
                cache.get(key)
                expression.eval(key)
        """
        assert _redis_reads(self._nodes(source)) == [
            "r.get",
            "r.getdel",
            "r.eval",
            "r.evalsha",
            "self._redis.hget",
            "conn.exists",
        ]

    def test_b11_own_flag_classes_include_subclasses(self) -> None:
        tree = ast.parse(textwrap.dedent("""
            class Base:
                def widen(self):
                    return self.is_superuser
            class Child(Base[int]):
                pass
            class Other:
                pass
        """))
        assert _own_flag_classes(_class_defs("m", tree.body)) == {"Base", "Child"}

    def test_b12_package_tools_without_an_environment_are_found(self) -> None:
        tree = ast.parse(textwrap.dedent("""
            import asyncio
            import subprocess
            import subprocess as sp
            from subprocess import run as go

            def literal():
                subprocess.run(["npm", "install"])

            def interpreter():
                asyncio.create_subprocess_exec(sys.executable, "-m", "pip", "install", "x")

            def built_up():
                cmd = ["npm"]
                cmd.append("install")
                sp.run(cmd)

            def imported():
                go(["pip", "install", "x"])

            def scrubbed():
                sp.run(["npm", "install"], env=package_tool_env())

            def other_tool():
                subprocess.run(["git", "status"])
        """))
        assert _subprocess_inventory((("src.synthetic", tree),)) == {
            "src.synthetic.literal": ["run(npm)"],
            "src.synthetic.interpreter": ["create_subprocess_exec(pip)"],
            "src.synthetic.built_up": ["run(npm)"],
            "src.synthetic.imported": ["go(pip)"],
        }


class TestScannerReviewFindings:
    """Shapes the first version of the extended scan let through."""

    @pytest.fixture
    def synthetic_module(self, tmp_path, monkeypatch):
        """Imports a source string as an in-scope module (``src.<name>``)."""

        def make(name: str, source: str) -> types.ModuleType:
            path = tmp_path / f"{name}.py"
            path.write_text(textwrap.dedent(source))
            spec = importlib.util.spec_from_file_location(f"src.{name}", path)
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            monkeypatch.setitem(sys.modules, f"src.{name}", module)
            spec.loader.exec_module(module)
            return module

        return make

    def test_a_decision_inside_a_dict_value_or_f_string_is_a_site(self) -> None:
        source = """
            def listing(claims, user, own, every):
                return {
                    "items": every if claims.get("is_superuser") else own,
                    "label": f"{'admin' if user.is_provider_org else 'member'}",
                    "admin": user.is_platform_admin,
                    "text": f"{user.is_superuser}",
                }
        """
        assert _elevated_site_tokens(textwrap.dedent(source)) == {"'is_superuser'", "is_provider_org"}

    def test_the_plumbing_guard_follows_a_local_flag_alias(self) -> None:
        source = """
            def report(user, rows):
                admin = user.is_superuser
                widened = admin
                if widened:
                    return rows
        """
        assert "alias widened" in _plumbing_disqualifiers(ast.parse(textwrap.dedent(source)))

    def test_a_module_qualified_factory_is_followed_to_the_method_it_returns(self, synthetic_module) -> None:
        synthetic_module(
            "synthetic_factories",
            """
            class Gate:
                def authorize(self, user):
                    return user.is_superuser

            def make_gate():
                return Gate()
            """,
        )
        entry = synthetic_module(
            "synthetic_entry",
            """
            import src.synthetic_factories as factories

            def handler(user):
                return factories.make_gate().authorize(user)
            """,
        )
        reached = {_qualname(func) for func, _source in _reachable_functions(entry.handler, None)}
        assert "src.synthetic_factories.Gate.authorize" in reached

    def test_a_new_elevated_branch_in_a_registered_site_fails(self) -> None:
        source = """
            def list_things(user, query):
                if user.is_superuser:
                    query = query.all()
                if user.is_superuser:
                    query = query.with_secrets()
                return query
        """
        found = {"src.synthetic.list_things": [token for _node, token in _elevated_site_nodes(textwrap.dedent(source))]}
        problems = _site_count_problems(found, {"src.synthetic.list_things": (1, "reach")})
        assert problems == [
            "src.synthetic.list_things: registered 1 elevated check(s), found 2 (is_superuser, is_superuser)"
        ]

    def test_a_new_redis_read_in_a_classified_function_fails(self) -> None:
        found = {"src.synthetic.read": ["r.get", "r.hget"], "src.synthetic.lock": ["r.get"]}
        problems = _redis_registry_problems(
            found, {"src.synthetic.lock": (1, "cutover")}, {"src.synthetic.read": (1, "Cache.")}
        )
        assert problems == ["src.synthetic.read: registered 1 read(s), found 2 (r.get, r.hget)"]

    def test_redis_clients_are_recognised_by_annotation_and_factory(self) -> None:
        source = """
            async def read(conn: "Redis", key):
                client: Redis = await connect()
                await client.get(key)
                pinned: Final[Redis] = connect()
                pinned.get(key)
                await conn.exists(key)
                cache = make_cache_client()
                cache.get(key)
                settings.get(key)
        """
        nodes = list(ast.walk(ast.parse(textwrap.dedent(source))))
        assert sorted(_redis_reads(nodes, frozenset({"make_cache_client"}))) == [
            "cache.get",
            "client.get",
            "conn.exists",
            "pinned.get",
        ]

    def test_a_sentinel_comparison_inside_a_dict_value_or_f_string_is_a_site(self) -> None:
        source = """
            def describe(user):
                return {"system": user.id == SYSTEM_USER_UUID}
        """
        assert _elevated_site_tokens(textwrap.dedent(source)) == {"== SYSTEM_USER_UUID"}
        source = """
            def describe(user):
                return f"system={user.id == SYSTEM_USER_UUID}"
        """
        assert _elevated_site_tokens(textwrap.dedent(source)) == {"== SYSTEM_USER_UUID"}

    def test_package_tools_named_through_a_variable_are_found(self) -> None:
        tree = ast.parse(textwrap.dedent("""
            import subprocess

            def listed():
                tool = "npm"
                cmd = [tool, "install"]
                subprocess.run(cmd)

            def appended():
                tool = "pip"
                cmd = []
                cmd.append(tool)
                subprocess.run(cmd)
        """))
        assert _subprocess_inventory((("src.synthetic", tree),)) == {
            "src.synthetic.listed": ["run(npm)"],
            "src.synthetic.appended": ["run(pip)"],
        }

    def test_a_container_of_redis_clients_is_not_a_client(self) -> None:
        def annotation(text: str) -> ast.AST:
            return ast.parse(text, mode="eval").body

        for text in (
            "Redis",
            "redis.Redis",
            "'Redis'",
            "Redis | None",
            "Optional[Redis]",
            "Annotated[Redis, 1]",
            "typing.Annotated[Redis, 1]",
            "Final[Redis]",
            "typing.Final[Redis]",
            "ClassVar[Redis]",
            "Final[Optional[Redis]]",
        ):
            assert _is_redis_type(annotation(text)), text
        for text in ("dict[str, Redis]", "list[Redis]", "Optional[list[Redis]]", "Final[list[Redis]]", "RedisSettings"):
            assert not _is_redis_type(annotation(text)), text

    def test_lock_owner_reads_are_authority(self) -> None:
        # The stored owner is compared with the requester before the lock is
        # extended or released: a write to it hands the lock to someone else.
        for qualname in ("extend_lock", "release_lock"):
            assert f"src.core.locks.DistributedLockService.{qualname}" in _REDIS_AUTHORITY_READS

    def test_constructions_through_an_import_alias_or_module_are_found(self) -> None:
        principal = next(entry for entry in _source_modules() if entry[0] == "src.core.principal")
        tree = ast.parse(textwrap.dedent("""
            import src.core.principal as principal
            from src.core.principal import UserPrincipal as Principal

            def build_aliased():
                return Principal(user_id=1)

            def build_qualified():
                return principal.UserPrincipal(user_id=1)

            def build_scanned():
                return Principal(user_id=2)
        """))
        outside = _unscanned_constructor_sites({"src.synthetic.build_scanned"}, (principal, ("src.synthetic", tree)))
        assert [site for site in outside if "src.synthetic." in site] == [
            "UserPrincipal: src.synthetic.build_aliased",
            "UserPrincipal: src.synthetic.build_qualified",
        ]


class TestGeneratedJsonFreshness:
    def test_access_list_json_is_fresh(self) -> None:
        result = subprocess.run(
            [sys.executable, str(_API_ROOT / "scripts/generate_access_list.py"), "--check"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, (
            f"docs/generated/access-list.json is stale — run "
            f"./test.sh generate and commit the result.\n{result.stdout}\n{result.stderr}"
        )


# ---------------------------------------------------------------------------
# User-base-role rule: no personal/own_private_agent write route on a
# platform-managed entity, except this reviewed allow-list.
# ---------------------------------------------------------------------------
_REVIEWED_WRITE_ALLOWLIST: dict[tuple[str, str], str] = {
    ("POST", "/api/home/collections"): "Own home-dashboard collection.",
    ("PUT", "/api/home/collections/{collection_id}"): "Own home-dashboard collection.",
    ("DELETE", "/api/home/collections/{collection_id}"): "Own home-dashboard collection.",
    ("PUT", "/api/home/preferences/{resource_key}"): "Own home-dashboard preference.",
    ("POST", "/auth/logout"): "Own session.",
    ("POST", "/auth/app-frame-signin/code"): "Own live browser session, bound to a sealed one-time frame approval.",
    ("POST", "/auth/app-frame-signin/logout"): "Own durable session, identified by the authenticated principal.",
    ("POST", "/auth/impersonation/end"): "Own browser-session marker; revocation is restricted to its original authenticated operator.",
    ("POST", "/auth/revoke-all"): "Own sessions.",
    ("POST", "/auth/device/authorize"): "Own device-code authorization.",
    ("POST", "/auth/device/deny"): "Own device-code denial.",
    ("POST", "/auth/app-connections/{request_id}"): "Own account connection; approval proof binds the authenticated human/session to the signed request.",
    ("POST", "/auth/mfa/totp/setup"): "Own MFA enrollment.",
    ("POST", "/auth/mfa/totp/verify"): "Own MFA enrollment.",
    ("DELETE", "/auth/mfa"): "Own MFA enrollment.",
    ("POST", "/auth/mfa/recovery-codes/regenerate"): "Own MFA recovery codes.",
    ("DELETE", "/auth/mfa/trusted-devices/{device_id}"): "Own trusted device.",
    ("DELETE", "/auth/mfa/trusted-devices"): "Own trusted devices.",
    ("DELETE", "/auth/oauth/accounts/{provider}"): "Own linked OAuth account.",
    ("POST", "/auth/passkeys/register/options"): "Own passkey.",
    ("POST", "/auth/passkeys/register/verify"): "Own passkey.",
    ("DELETE", "/auth/passkeys/{passkey_id}"): "Own passkey.",
    ("POST", "/api/executions/{execution_id}/cancel"): "Cancel an own/accessible execution.",
    ("POST", "/api/workflows/executions/{execution_id}/cancel"): "Cancel an own/accessible execution.",
    ("POST", "/api/sdk/artifacts"): "Own execution-workspace artifact.",
    ("POST", "/api/sdk/artifacts/document"): "Own execution-workspace artifact.",
    ("POST", "/api/sdk/artifacts/spreadsheet"): "Own execution-workspace artifact.",
    ("POST", "/api/sdk/artifacts/text"): "Own execution-workspace artifact.",
    ("POST", "/api/sdk/runtime/logs"): "Own runtime log stream, keyed by server-derived execution authority.",
    ("POST", "/api/sdk/runtime/data-provider-cache/read"): "Own server-derived data-provider cache partition.",
    ("POST", "/api/sdk/runtime/data-provider-cache/write"): "Own server-derived data-provider cache partition.",
    ("POST", "/api/sdk/runtime/service-control"): "Own parent-bound service control state.",
    ("DELETE", "/api/notifications/{notification_id}"): "Own notification.",
    ("PATCH", "/api/profile"): "Own profile.",
    ("POST", "/api/profile/avatar"): "Own profile.",
    ("DELETE", "/api/profile/avatar"): "Own profile.",
    ("POST", "/api/profile/password"): "Own profile.",
    ("PUT", "/api/memory/settings"): "Own memory on/off setting.",
    ("POST", "/api/memory"): "Own memory entry.",
    ("POST", "/api/memory/search"): "Own memory entries.",
    ("DELETE", "/api/memory/{memory_id}"): "Own memory entry.",
    ("POST", "/api/agents"): "Own private agent.",
    ("PUT", "/api/agents/{agent_id}"): "Own private agent.",
    ("DELETE", "/api/agents/{agent_id}"): "Own private agent.",
    ("POST", "/api/agents/{agent_id}/promote"): "Own private agent.",
    ("POST", "/api/agents/{agent_id}/logo"): "Own private agent.",
    ("DELETE", "/api/agents/{agent_id}/logo"): "Own private agent.",
    ("POST", "/api/agents/{agent_id}/tuning-session"): "Own private agent (tuning).",
    ("POST", "/api/agents/{agent_id}/tuning-session/dry-run"): "Own private agent (tuning).",
    ("POST", "/api/agents/{agent_id}/tuning-session/apply"): "Own private agent (tuning).",
    ("POST", "/api/agent-runs/{run_id}/verdict"): "Own private agent's run (tuning).",
    ("DELETE", "/api/agent-runs/{run_id}/verdict"): "Own private agent's run (tuning).",
    ("POST", "/api/agent-runs/{run_id}/flag-conversation/message"): "Own private agent's run (tuning).",
    ("POST", "/api/agent-runs/{run_id}/cancel"): "Own agent run (or any, for a scope-bypass caller).",
    ("POST", "/api/integrations/{integration_id}/personal/oauth/authorize"): "Start only the caller's flow on an approved template.",
    ("POST", "/api/integrations/{integration_id}/personal/oauth/callback"): "Exchange state bound to this user, destination and callback.",
    ("DELETE", "/api/integrations/{integration_id}/personal/oauth"): "Remove only the caller's exact personal grant.",
    ("POST", "/api/me/mcp-connections/{connection_id}/connect"): "Start OAuth for the caller using allowed personal fields only.",
    ("DELETE", "/api/me/mcp-connections/{connection_id}"): "Own MCP tool connection.",
    ("POST", "/api/platform-jobs/{job_id}/cancel"): "Own platform job (or any, for a platform admin).",
    ("PATCH", "/api/threads/{thread_id}"): "Original thread owner updates operational state.",
    ("POST", "/api/threads/{thread_id}/share"): "Original thread owner grants persistent access.",
    ("DELETE", "/api/threads/{thread_id}/share/{grant_id}"): "Original thread owner revokes persistent access.",
}


def test_personal_and_own_agent_writes_are_all_on_the_reviewed_allowlist() -> None:
    write_methods = {"POST", "PUT", "PATCH", "DELETE"}
    narrow_classes = {AccessClass.PERSONAL, AccessClass.OWN_PRIVATE_AGENT}
    offenders = [
        (entry.method, entry.path)
        for entry in ACCESS_LIST
        if entry.access_class in narrow_classes
        and entry.method in write_methods
        and (entry.method, entry.path) not in _REVIEWED_WRITE_ALLOWLIST
    ]
    assert not offenders, (
        "personal/own_private_agent write route not on the reviewed "
        f"allow-list — narrow the class or add it with a reason: {offenders}"
    )


def test_allowlist_has_no_unused_entries() -> None:
    actual = {
        (entry.method, entry.path)
        for entry in ACCESS_LIST
        if entry.access_class
        in {AccessClass.PERSONAL, AccessClass.OWN_PRIVATE_AGENT}
        and entry.method in {"POST", "PUT", "PATCH", "DELETE"}
    }
    unused = set(_REVIEWED_WRITE_ALLOWLIST) - actual
    assert not unused, f"allow-list entries with no matching access-list route: {unused}"


def test_source_cache_preserves_distinct_functions_without_repeated_filesystem_reads(monkeypatch):
    def first():
        return "first"
    def second():
        return "second"
    original = inspect.getsource
    calls = []
    def source(func):
        calls.append(func)
        return original(func)
    monkeypatch.setattr(inspect, "getsource", source)
    assert _function_source(first) == _function_source(first)
    assert _function_source(first) != _function_source(second)
    assert calls == [first, second]
