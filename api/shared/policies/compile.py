"""SQL compiler for policy expressions.

Compiles an Expr to a SQLAlchemy boolean expression suitable for ANDing
into a SELECT against the documents table. User-side facts and function
calls are resolved at compile time; the resulting SQL contains only
parameterized literals against the `documents` table.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import json
import math
import operator

from sqlalchemy import Text
from sqlalchemy import and_ as sa_and
from sqlalchemy import cast as sa_cast
from sqlalchemy import case
from sqlalchemy import false as sa_false
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import not_ as sa_not
from sqlalchemy import null
from sqlalchemy import or_ as sa_or
from sqlalchemy import true as sa_true
from sqlalchemy.dialects.postgresql import JSONB, array
from sqlalchemy.sql import ColumnElement

from shared.claims.registry import unresolved_claim_names
from shared.policies.evaluate import (
    _is_dynamic_row,
    _is_json_value,
    resolve_policy_authority,
    resolve_user_field,
    uses_dynamic_json_ordering,
)
from shared.policies.functions import FUNCTIONS
from shared.policies.mapped import MAPPED_ROW_FIELDS, field_family, mapped_field, normalize_mapped
from src.models.contracts.policies import Expr
from src.models.orm.tables import Document

# Column-mapped row references — read from the SQL column, not JSONB.
_COLUMN_MAPPED_ROW_FIELDS = {field: getattr(Document, field) for field in MAPPED_ROW_FIELDS}
_ORDERING_OPERATORS = {"lt": operator.lt, "lte": operator.le, "gt": operator.gt, "gte": operator.ge}

# NOTE on `organization_id`: documents are scoped via their parent table.
# When the compiler is invoked from a query handler, the handler already
# applies a `Table.organization_id` filter at the join. References to
# `row.organization_id` in policies fall through to the data JSONB lookup
# (`data->>'organization_id'`) — apps that need this should denormalize
# the org id into the row's data JSONB at insert time.


def compile_to_sql(expr: Expr, user: Any) -> ColumnElement:
    """Compile an Expr to a SQLAlchemy boolean expression."""
    if unresolved_claim_names(expr, user):
        return sa_false()
    return _compile_node(expr.root, user)


def _compile_node(node: Any, user: Any) -> ColumnElement:
    if isinstance(node, dict):
        keys = set(node.keys())
        if keys == {"exists"}:
            # Only server-prepared predicates belonging to this exact AST are usable.
            spec = node["exists"]
            prepared = getattr(user, "_policy_lookups", {}).get(id(spec))
            return prepared[1] if prepared is not None and prepared[0] is spec else sa_false()
        if keys == {"user"}:
            return _resolve_user_to_literal(user, node["user"])
        if keys == {"authority"}:
            return literal(resolve_policy_authority(user, node["authority"]))
        if keys == {"row"}:
            return _resolve_row_to_column(node["row"])
        if "call" in keys:
            return _compile_call(node, user)
        if len(keys) == 1:
            op = next(iter(keys))
            return _compile_op(op, node[op], user)
    if isinstance(node, (str, int, float, bool)) or node is None:
        return literal(node)
    raise ValueError(f"unrendable node: {node!r}")


def _resolve_user_to_literal(user: Any, field: str) -> ColumnElement:
    val = resolve_user_field(user, field)
    if isinstance(val, UUID):
        val = str(val)
    return literal(val)


class _ClaimsLiteral:
    """Marker carried through compile to signal a resolved claim list."""

    __slots__ = ("values",)

    def __init__(self, values: object) -> None:
        self.values = values


def _resolve_claims_to_literal(user: Any, name: str) -> _ClaimsLiteral:
    """Fold a pre-resolved claim into a marker for the `in` op handler."""
    cache = getattr(user, "claims", None) or {}
    return _ClaimsLiteral(cache.get(name, []))


def _resolve_row_to_column(path: str) -> ColumnElement:
    if path in _COLUMN_MAPPED_ROW_FIELDS:
        return _COLUMN_MAPPED_ROW_FIELDS[path]
    parts = path.split(".")
    # JSONB path
    if len(parts) == 1:
        return Document.data[parts[0]].astext
    # Nested: data #>> '{a,b,c}'
    return Document.data[parts].astext  # SQLAlchemy supports list keys


def _resolve_row_to_jsonb(path: str) -> ColumnElement | None:
    """Return the JSONB-form extract (data->'field') for a row path, or None
    if the path resolves to a column-mapped field (which is not JSONB).

    Used for comparisons against non-string Python literals (bool, int, float),
    where the text-form `data->>'field' = TRUE` produces invalid Postgres SQL.
    The JSONB compare form `data->'field' = 'true'::jsonb` is type-aware and
    silently returns false on type mismatch instead of raising.
    """
    if path in _COLUMN_MAPPED_ROW_FIELDS:
        return None  # column-mapped — caller uses the native column
    parts = path.split(".")
    if len(parts) == 1:
        return Document.data[parts[0]]
    return Document.data[parts]


def _jsonb_literal(value: Any) -> ColumnElement:
    """Wrap a Python value as a JSONB literal: `'{json}'::jsonb`."""
    return sa_cast(literal(json.dumps(value)), JSONB)


def _compile_call(node: dict, user: Any) -> ColumnElement:
    target = node["call"]
    args = [_resolve_arg_for_call(a, user) for a in node.get("args", [])]
    fn = FUNCTIONS[target]
    result = fn.compile(args, user)
    return sa_true() if result else sa_false()


def _resolve_arg_for_call(arg: Any, user: Any) -> Any:
    """Resolve a call arg to its concrete Python value at compile time.

    Function args must be literals or {"user": ...} references — row
    references can't be resolved at compile time. The validator allows
    {"row": ...} structurally, but reaching it here is a programming error;
    surfacing as ValueError prevents silently-wrong SQL.
    """
    if isinstance(arg, dict):
        keys = set(arg.keys())
        if keys == {"user"}:
            return resolve_user_field(user, arg["user"])
        if keys == {"authority"}:
            return resolve_policy_authority(user, arg["authority"])
        raise ValueError(
            f"function call args must be literals or {{user: ...}}; "
            f"got {arg!r} which the SQL compiler cannot resolve"
        )
    return arg  # literal


def _resolve_to_scalar(node: Any, user: Any) -> Any:
    """If `node` resolves to a concrete Python scalar at compile time, return it.

    Returns the scalar for: bare literals, `{user: field}` references whose
    resolved value is a non-UUID scalar, and `{call: ...}` results (already
    a Python bool from `has_role`). Returns a sentinel `_NOT_SCALAR` otherwise
    (notably for `{row: ...}` references, which only resolve at SQL execution).
    """
    if isinstance(node, (str, int, float, bool)) or node is None:
        return node
    if isinstance(node, dict):
        keys = set(node.keys())
        if keys == {"user"}:
            val = resolve_user_field(user, node["user"])
            if isinstance(val, UUID):
                return str(val)
            return val
        if keys == {"authority"}:
            return resolve_policy_authority(user, node["authority"])
    return _NOT_SCALAR


_NOT_SCALAR = object()


def _compile_comparison_operands(
    left_node: Any, right_node: Any, user: Any
) -> tuple[ColumnElement, ColumnElement]:
    """Compile both sides of a comparison, switching to JSONB-compare form
    when one side is a JSONB-backed row reference and the other resolves to
    a non-string Python scalar (bool / int / float).

    The default text-form (`data->>'field' = '<value>'`) only works when the
    right side is a string. For bool/int/float, `data->>'field' = TRUE` is
    invalid Postgres SQL. JSONB-compare (`data->'field' = '<json>'::jsonb`)
    is type-aware: type mismatches in row data return false instead of
    raising. Spec: docs/superpowers/specs/2026-04-30-table-policies-design.md
    """
    left_field, right_field = mapped_field(left_node), mapped_field(right_node)
    if left_field or right_field:
        field = left_field or right_field
        assert field is not None
        if left_field and right_field:
            if field_family(left_field) != field_family(right_field):
                return literal(None), literal(None)
            return _compile_node(left_node, user), _compile_node(right_node, user)
        other = right_node if left_field else left_node
        if field_family(field) == "string" and _is_dynamic_row(other):
            json_value, text_value = _json_ordering_operand(other, user)
            operand = case((func.jsonb_typeof(json_value) == "string", text_value), else_=None).collate("C")
            column = _compile_node(left_node if left_field else right_node, user).collate("C")
            return (column, operand) if left_field else (operand, column)
        scalar = _resolve_to_scalar(other, user)
        if scalar is not _NOT_SCALAR:
            typed = normalize_mapped(field, scalar)
            operand = literal(typed)
            column = _compile_node(left_node if left_field else right_node, user)
            return (column, operand) if left_field else (operand, column)
        return literal(None), literal(None)

    left_row = (
        left_node["row"]
        if isinstance(left_node, dict) and set(left_node.keys()) == {"row"}
        else None
    )
    right_row = (
        right_node["row"]
        if isinstance(right_node, dict) and set(right_node.keys()) == {"row"}
        else None
    )

    # Detect the "JSONB row vs non-string scalar literal" shape on either side.
    if left_row is not None and right_row is None:
        scalar = _resolve_to_scalar(right_node, user)
        if scalar is not _NOT_SCALAR and isinstance(scalar, (bool, int, float)) and not isinstance(scalar, str):
            jsonb_col = _resolve_row_to_jsonb(left_row)
            if jsonb_col is not None:
                return func.nullif(jsonb_col, _jsonb_literal(None)), _jsonb_literal(scalar)
    if right_row is not None and left_row is None:
        scalar = _resolve_to_scalar(left_node, user)
        if scalar is not _NOT_SCALAR and isinstance(scalar, (bool, int, float)) and not isinstance(scalar, str):
            jsonb_col = _resolve_row_to_jsonb(right_row)
            if jsonb_col is not None:
                return _jsonb_literal(scalar), func.nullif(jsonb_col, _jsonb_literal(None))

    return _compile_node(left_node, user), _compile_node(right_node, user)


def _json_ordering_operand(node: Any, user: Any) -> tuple[ColumnElement, ColumnElement]:
    if isinstance(node, dict) and set(node) == {"row"}:
        value = Document.data.expression
        for key in node["row"].split("."):
            # Text keys traverse objects, matching the evaluator's row lookup.
            value = value.op("->", return_type=JSONB)(key)
        return value, value.op("#>>", return_type=Text)(array([], type_=Text))

    node = _resolve_to_scalar(node, user)
    if isinstance(node, float) and not math.isfinite(node):
        node = None
    # The text expression is only used when the JSON value is a string.
    return _jsonb_literal(node), literal(node if isinstance(node, str) else "", type_=Text)


def _compile_op(op: str, value: Any, user: Any) -> ColumnElement:
    if op == "and":
        return sa_and(*(_compile_node(item, user) for item in value))
    if op == "or":
        return sa_or(*(_compile_node(item, user) for item in value))
    if op == "not":
        # `.self_group()` prevents SQLAlchemy from collapsing
        # `not_(x == y)` into `x != y`; we want a literal NOT(...) so
        # SQL unknown semantics survive the negation.
        return sa_not(_compile_node(value, user).self_group())
    if op in ("eq", "neq", "lt", "lte", "gt", "gte"):
        if op in _ORDERING_OPERATORS and uses_dynamic_json_ordering(*value):
            left, left_text = _json_ordering_operand(value[0], user)
            right, right_text = _json_ordering_operand(value[1], user)
            compare = _ORDERING_OPERATORS[op]
            left_type, right_type = func.jsonb_typeof(left), func.jsonb_typeof(right)

            # C collation follows UTF-8 code point order, as Python strings do.
            return case(
                (
                    sa_and(left_type == "string", right_type == "string"),
                    compare(left_text.collate("C"), right_text.collate("C")),
                ),
                (
                    sa_and(left_type == right_type, left_type.in_(["number", "boolean"])),
                    compare(left, right),
                ),
                else_=None,
            )
        if op in ("eq", "neq") and uses_dynamic_json_ordering(*value):
            left, _ = _json_ordering_operand(value[0], user)
            right, _ = _json_ordering_operand(value[1], user)
            left = func.nullif(left, _jsonb_literal(None))
            right = func.nullif(right, _jsonb_literal(None))
        else:
            left, right = _compile_comparison_operands(value[0], value[1], user)
        if op == "eq":
            return left == right
        if op == "neq":
            return left != right
        return _ORDERING_OPERATORS[op](left, right)
    if op == "in":
        left_node, right_node = value[0], value[1]
        if _is_dynamic_row(left_node):
            if isinstance(right_node, dict) and set(right_node) == {"claims"}:
                marker = _resolve_claims_to_literal(user, right_node["claims"])
                values = marker.values if isinstance(marker.values, list) else []
            else:
                values = right_node
            if not values:
                return sa_false()
            left, _ = _json_ordering_operand(left_node, user)
            left = func.nullif(left, _jsonb_literal(None))
            operands = []
            for item in values:
                if item is None or (isinstance(item, float) and not math.isfinite(item)):
                    operands.append(sa_cast(null(), JSONB))
                elif _is_json_value(item):
                    operands.append(_jsonb_literal(item))
            if not operands:
                return case((left.is_(None), None), else_=False)
            return left.in_(operands)
        field = mapped_field(left_node)
        if field:
            if isinstance(right_node, dict) and set(right_node) == {"claims"}:
                marker = _resolve_claims_to_literal(user, right_node["claims"])
                values = marker.values if isinstance(marker.values, list) else []
            else:
                values = right_node
            if not values:
                return sa_false()
            operands = [normalize_mapped(field, item) for item in values]
            return _compile_node(left_node, user).in_([literal(item) if item is not None else null() for item in operands])
        # Claims-RHS short-circuit: `{in: [{row: x}, {claims: name}]}` expands
        # to a SQL IN clause over the user's pre-resolved claim list.
        if isinstance(right_node, dict) and set(right_node.keys()) == {"claims"}:
            marker = _resolve_claims_to_literal(user, right_node["claims"])
            values = marker.values if isinstance(marker.values, list) else []
            if not values:
                return sa_false()
            left_sql = _compile_node(left_node, user)
            return left_sql.in_([literal(v) for v in values])
        left = _compile_node(left_node, user)
        return left.in_(right_node)
    if op == "is_null":
        if _is_dynamic_row(value):
            operand, _ = _json_ordering_operand(value, user)
            return func.nullif(operand, _jsonb_literal(None)).is_(None)
        return _compile_node(value, user).is_(None)
    raise ValueError(f"unknown operator {op!r}")
