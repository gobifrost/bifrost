"""Pure-function policy evaluator.

Takes an Expr, a row dict, and a user-like object; returns bool.
No DB access. No side effects. Used at REST handler call sites for
per-row decisions and at websocket fanout for per-message filtering.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID
from shared.claims.registry import unresolved_claim_names
from shared.path_matching import path_within_any
from shared.policies.functions import FUNCTIONS
from shared.policies.mapped import MAPPED_ROW_FIELDS, field_family, mapped_field, normalize_mapped
from src.models.contracts.policies import Expr

Resolver = Callable[[str], Any]



def _is_dynamic_row(node: Any) -> bool:
    return isinstance(node, dict) and set(node) == {"row"} and node["row"] not in MAPPED_ROW_FIELDS


def uses_dynamic_json_ordering(left: Any, right: Any) -> bool:
    def is_resolved_reference(node: Any) -> bool:
        return isinstance(node, dict) and set(node) in ({"user"}, {"authority"})

    left_is_dynamic = _is_dynamic_row(left)
    right_is_dynamic = _is_dynamic_row(right)
    if left_is_dynamic and right_is_dynamic:
        return True
    if left_is_dynamic:
        return right is None or type(right) in (str, int, float, bool) or is_resolved_reference(right)
    if right_is_dynamic:
        return left is None or type(left) in (str, int, float, bool) or is_resolved_reference(left)
    return False


def evaluate(
    expr: Expr,
    row: dict | None,
    user: Any,
    resolvers: Mapping[str, Resolver] | None = None,
) -> bool:
    """Evaluate an expression against a row + user, return bool.

    `row` may be a dict (the typical case) or None (e.g., DELETE events
    with no payload). Missing keys resolve to None. UUID-typed values
    in user are stringified before comparison.
    """
    if unresolved_claim_names(expr, user):
        return False
    return bool(_eval_node(expr.root, row, user, resolvers or {}))


def _eval_node(
    node: Any,
    row: dict | None,
    user: Any,
    resolvers: Mapping[str, Resolver],
) -> Any:
    """Resolve a node to its value (literal, reference, or operator result)."""
    # Literals
    if isinstance(node, (str, int, float, bool)) or node is None:
        return node
    if isinstance(node, list):
        return [_eval_node(item, row, user, resolvers) for item in node]

    # References
    if isinstance(node, dict):
        keys = set(node.keys())
        if keys == {"exists"}:
            resolver = resolvers.get("exists")
            # Existence predicates require the opt-in permission-aware lookup
            # resolver.  The pure evaluator has no database authority, so a
            # missing resolver is deliberately a denial rather than an error
            # or a raw, policy-bypassing lookup.
            return False if resolver is None else resolver(node["exists"])
        if keys == {"row"}:
            return _resolve_row_path(row, node["row"])
        if keys == {"user"}:
            return resolve_user_field(user, node["user"])
        if keys == {"authority"}:
            return resolve_policy_authority(user, node["authority"])
        if keys == {"claims"}:
            return _resolve_claims_field(user, node["claims"])
        if len(keys) == 1:
            namespace = next(iter(keys))
            resolver = resolvers.get(namespace)
            if resolver is not None:
                return resolver(node[namespace])
        if "call" in keys:
            return _eval_call(node, row, user, resolvers)
        # Operators: single-key dict
        if len(keys) == 1:
            op = next(iter(keys))
            return _eval_op(op, node[op], row, user, resolvers)

    raise ValueError(f"unevaluatable node: {node!r}")


def _resolve_row_path(row: dict | None, path: str) -> Any:
    """Resolve dot-path against the row dict; missing keys return None."""
    parts = path.split(".")
    cur: Any = row
    for part in parts:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
        if cur is None:
            return None
    return cur


def resolve_user_field(user: Any, field: str) -> Any:
    """Pull a policy user field from ``user``.

    Policy ``is_platform_admin`` is the retained legacy term. It holds for a
    member of the built-in Platform Admin role at any boundary, and for a Full
    Access workflow run, which carries the platform-admin policy authority.
    Before Zero Trust Automation every workflow call was evaluated as a
    superuser, so policies written with this term admitted workflows; Full
    Access keeps that. A direct call or a Declared Permissions run without the
    authority does not hold it.
    """
    if field == "is_platform_admin":
        return "platform_admin" in getattr(user, "policy_authorities", ()) or any(
            str(role_id) == str(PLATFORM_ADMIN_ROLE_ID)
            for role_id in getattr(user, "role_ids", ())
        )
    val = getattr(user, field, None)
    if isinstance(val, UUID):
        return str(val)
    if isinstance(val, list):
        # role_ids list of UUIDs -> list of strings
        return [str(v) if isinstance(v, UUID) else v for v in val]
    return val


def resolve_policy_authority(user: Any, authority: str) -> bool:
    """Return an internal policy authority without changing role membership.

    The built-in Platform Admin authority is held by an actual Platform Admin
    role member, or materializes the configured power of a Full workflow; it
    is the same fact as the legacy ``is_platform_admin`` term.
    """
    if authority == "workflow":
        return "workflow" in getattr(user, "policy_authorities", ())
    return authority == "platform_admin" and bool(resolve_user_field(user, "is_platform_admin"))


def _resolve_claims_field(user: Any, name: str) -> Any:
    """Look up a pre-resolved claim on the principal.

    The evaluator MUST NOT trigger DB I/O — the REST handler / websocket
    fanout pre-resolves every claim referenced in the expression BEFORE
    invoking the evaluator. If the claim is absent here, fail-closed.
    """
    cache = getattr(user, "claims", None) or {}
    if name not in cache:
        return []  # fail-closed
    return cache[name]


def _eval_call(
    node: dict,
    row: dict | None,
    user: Any,
    resolvers: Mapping[str, Resolver],
) -> bool:
    target = node["call"]
    args = [_eval_node(a, row, user, resolvers) for a in node.get("args", [])]
    fn = FUNCTIONS[target]
    return fn.evaluate(args, user, row or {})


def _eval_op(
    op: str,
    value: Any,
    row: dict | None,
    user: Any,
    resolvers: Mapping[str, Resolver],
) -> bool | None:
    if op in ("and", "or"):
        unknown = False
        for item in value:
            result = _eval_node(item, row, user, resolvers)
            if result is None:
                unknown = True
            elif bool(result) == (op == "or"):
                return op == "or"
        return None if unknown else op == "and"
    if op == "not":
        result = _eval_node(value, row, user, resolvers)
        return None if result is None else not result
    if op in ("eq", "neq", "lt", "lte", "gt", "gte"):
        left_field, right_field = mapped_field(value[0]), mapped_field(value[1])
        if left_field or right_field:
            field = left_field or right_field
            assert field is not None
            other = value[1] if left_field else value[0]
            if left_field and right_field and field_family(left_field) != field_family(right_field):
                return None
            left = _eval_node(value[0], row, user, resolvers)
            right = _eval_node(value[1], row, user, resolvers)
            if _is_dynamic_row(other):
                other_value = right if left_field else left
                if field_family(field) != "string" or not isinstance(other_value, str):
                    return None
            a = normalize_mapped(field, left)
            b = normalize_mapped(field, right)
            if a is None or b is None:
                return None
            return {"eq": lambda: a == b, "neq": lambda: a != b,
                    "lt": lambda: a < b, "lte": lambda: a <= b,
                    "gt": lambda: a > b, "gte": lambda: a >= b}[op]()
    if op in ("eq", "neq"):
        result = (_json_scalar_eq if uses_dynamic_json_ordering(*value) else _scalar_eq)(
            _eval_node(value[0], row, user, resolvers),
            _eval_node(value[1], row, user, resolvers),
        )
        return result if result is None or op == "eq" else not result
    if op in ("lt", "lte", "gt", "gte"):
        a = _eval_node(value[0], row, user, resolvers)
        b = _eval_node(value[1], row, user, resolvers)
        if a is None or b is None:
            return None
        if uses_dynamic_json_ordering(*value):
            if type(a) in (int, float) and type(b) in (int, float):
                # PostgreSQL compares the decimal representations stored in JSONB.
                a, b = Decimal(str(a)), Decimal(str(b))
                if not a.is_finite() or not b.is_finite():
                    return None
            elif type(a) is not type(b) or type(a) not in (str, bool):
                return None
        try:
            if op == "lt":
                return a < b
            if op == "lte":
                return a <= b
            if op == "gt":
                return a > b
            if op == "gte":
                return a >= b
        except TypeError:
            return None
    if op == "in":
        a = _eval_node(value[0], row, user, resolvers)
        b = _eval_node(value[1], row, user, resolvers)
        if not isinstance(b, list) or not b:
            return False
        if a is None:
            return None
        field = mapped_field(value[0])
        if field:
            a = normalize_mapped(field, a)
            b = [normalize_mapped(field, item) for item in b]
            if a is None:
                return None
        compare = _json_scalar_eq if _is_dynamic_row(value[0]) else _scalar_eq
        unknown = False
        for item in b:
            result = compare(a, item)
            if result is True:
                return True
            if result is None:
                unknown = True
        return None if unknown else False
    if op == "path_within_any":
        path = _eval_node(value[0], row, user, resolvers)
        prefixes = _eval_node(value[1], row, user, resolvers)
        return path_within_any(path, prefixes)
    if op == "is_null":
        return _eval_node(value, row, user, resolvers) is None
    raise ValueError(f"unknown operator {op!r}")


def _scalar_eq(a: Any, b: Any) -> bool | None:
    """Return SQL equality, including unknown for null operands."""
    if a is None or b is None:
        return None
    return a == b


def _is_json_value(value: Any) -> bool:
    if value is None or type(value) in (str, bool, int):
        return True
    if type(value) is float:
        return Decimal(str(value)).is_finite()
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_json_value(item) for key, item in value.items())
    return False


def _json_scalar_eq(a: Any, b: Any) -> bool | None:
    """JSON equality with SQL unknown for null and decimal number semantics."""
    if a is None or b is None:
        return None
    if any(type(v) is float and not Decimal(str(v)).is_finite() for v in (a, b)):
        return None
    if not _is_json_value(a) or not _is_json_value(b):
        return False
    return _json_nested_eq(a, b)


def _json_nested_eq(a: Any, b: Any) -> bool:
    if type(a) in (int, float) and type(b) in (int, float):
        return Decimal(str(a)) == Decimal(str(b))
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_nested_eq(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_json_nested_eq(a[k], b[k]) for k in a)
    return a == b
