"""Pydantic types for table policies — the AST validates here."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    ValidationInfo,
    field_validator,
    model_validator,
)

from shared.policies.functions import FUNCTIONS

# Known fields on the USER namespace — the validator rejects anything else.
KNOWN_USER_FIELDS: Final[frozenset[str]] = frozenset({
    "user_id",
    "email",
    "organization_id",
    # The only legacy admin term retained after cutover: policies resolve it by the
    # built-in Platform Admin role ID, never an administrative flag.
    "is_platform_admin",
    "is_provider_org",
    "is_external",
    "organization_created_at",
    "organization_is_active",
    "role_ids",
    "role_names",
})

_FILE_AUTHORITIES: Final = frozenset({"platform_admin"})
_TABLE_AUTHORITIES: Final = frozenset({"platform_admin", "workflow"})

# Operators that produce boolean results.
_LOGIC_OPS: Final[frozenset[str]] = frozenset({"and", "or", "not"})
_COMPARE_OPS: Final[frozenset[str]] = frozenset({"eq", "neq", "lt", "lte", "gt", "gte"})
_OTHER_OPS: Final[frozenset[str]] = frozenset({"in", "is_null", "call"})
_ALL_OPS: Final[frozenset[str]] = _LOGIC_OPS | _COMPARE_OPS | _OTHER_OPS
_FILE_ONLY_OPS: Final[frozenset[str]] = frozenset({"path_within_any"})

# Bound on AST recursion depth. Prevents pathological deeply-nested imports
# (e.g., manifest expressions from an untrusted source) from hitting Python's
# recursion limit and surfacing as an opaque RecursionError → 500.
_DEPTH_LIMIT: Final[int] = 64


def _validate_operand(
    node: Any,
    depth: int = 0,
    path: str = "$",
    extra_ref_namespaces: Mapping[str, frozenset[str] | None] | None = None,
    *,
    allow_exists: bool = False,
) -> None:
    """Recursively validate that a node is a literal, reference, or expression."""
    if depth >= _DEPTH_LIMIT:
        raise ValueError(
            f"{path}: expression nested too deeply (>{_DEPTH_LIMIT} levels)"
        )
    if isinstance(node, (str, int, float, bool)) or node is None:
        return
    if isinstance(node, list):
        for i, item in enumerate(node):
            _validate_operand(
                item,
                depth + 1,
                f"{path}[{i}]",
                extra_ref_namespaces=extra_ref_namespaces,
            )
        return
    if not isinstance(node, dict):
        raise ValueError(f"{path}: unexpected operand type: {type(node).__name__}")

    keys = set(node.keys())
    if keys == {"exists"}:
        if not allow_exists:
            raise ValueError(f"{path}: exists requires a positive and/or branch or root")
        _validate_exists(node["exists"], path)
        return
    if extra_ref_namespaces and len(keys) == 1:
        namespace = next(iter(keys))
        allowed_fields = extra_ref_namespaces.get(namespace)
        if namespace in extra_ref_namespaces:
            ref = node[namespace]
            if not isinstance(ref, str) or not ref:
                raise ValueError(
                    f"{path}: {namespace} reference must be a non-empty string, "
                    f"got {ref!r}"
                )
            if allowed_fields is not None and ref not in allowed_fields:
                raise ValueError(
                    f"{path}: unknown {namespace} field {ref!r}; "
                    f"available: {sorted(allowed_fields)}"
                )
            return
    if keys == {"row"}:
        ref = node["row"]
        if not isinstance(ref, str) or not ref:
            raise ValueError(
                f"{path}: row reference must be a non-empty string, got {ref!r}"
            )
        return
    if keys == {"user"}:
        ref = node["user"]
        if ref not in KNOWN_USER_FIELDS:
            raise ValueError(
                f"{path}: unknown user field {ref!r}; "
                f"available: {sorted(KNOWN_USER_FIELDS)}"
            )
        return
    if keys == {"call", "args"} or keys == {"call"}:
        _validate_call(
            node,
            depth=depth,
            path=path,
            extra_ref_namespaces=extra_ref_namespaces,
        )
        return
    # Any other operator dict
    if len(keys) != 1:
        raise ValueError(
            f"{path}: operator node must have exactly one key, got {sorted(keys)}"
        )
    op = next(iter(keys))
    allowed_ops = _ALL_OPS
    if extra_ref_namespaces and "file" in extra_ref_namespaces:
        allowed_ops |= _FILE_ONLY_OPS
    if op not in allowed_ops:
        raise ValueError(f"{path}: unknown operator {op!r}")
    _validate_op_node(
        op,
        node[op],
        depth=depth,
        path=path,
        extra_ref_namespaces=extra_ref_namespaces,
        allow_exists=allow_exists,
    )


def _validate_exists(spec: Any, path: str) -> None:
    """Only match named target fields against the current file or row."""
    if not isinstance(spec, dict) or spec.keys() - {"table", "where", "active_organization_field"}:
        raise ValueError(f"{path}.exists: unexpected lookup fields")
    for name in ("table", "active_organization_field"):
        if name == "table" or name in spec:
            if not isinstance(spec.get(name), str) or not spec[name].strip():
                raise ValueError(f"{path}.exists: invalid {name}")
    where = spec.get("where")
    if not isinstance(where, dict) or set(where) != {"and"}:
        raise ValueError(f"{path}.exists.where: expected an exact conjunction")
    conditions = where["and"]
    if not isinstance(conditions, list) or not 1 <= len(conditions) <= 16:
        raise ValueError(f"{path}.exists.where: expected 1 to 16 field matches")
    for term in conditions:
        pair = term["eq"] if isinstance(term, dict) and set(term) == {"eq"} else None
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError(f"{path}.exists.where: expected eq with two operands")
        for operand, namespace in zip(pair, ("row", "subject"), strict=True):
            if not isinstance(operand, dict) or set(operand) != {namespace}:
                raise ValueError(f"{path}.exists.where: expected a {namespace} reference")
            field = operand[namespace]
            if not isinstance(field, str) or not field.strip():
                raise ValueError(f"{path}.exists.where: invalid {namespace} field")


def _validate_op_node(
    op: str,
    value: Any,
    depth: int,
    path: str,
    extra_ref_namespaces: Mapping[str, frozenset[str] | None] | None = None,
    *,
    allow_exists: bool,
) -> None:
    if op in _LOGIC_OPS - {"not"}:
        if not isinstance(value, list) or len(value) < 2:
            raise ValueError(f"{path}.{op}: {op} requires at least two operands")
        for i, item in enumerate(value):
            _validate_operand(
                item,
                depth + 1,
                f"{path}.{op}[{i}]",
                extra_ref_namespaces=extra_ref_namespaces,
                allow_exists=allow_exists,
            )
        return
    if op == "not":
        if isinstance(value, list):
            raise ValueError(
                f"{path}.{op}: not requires exactly one operand (not a list)"
            )
        _validate_operand(
            value,
            depth + 1,
            f"{path}.{op}",
            extra_ref_namespaces=extra_ref_namespaces,
        )
        return
    if op in _COMPARE_OPS:
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError(f"{path}.{op}: {op} requires exactly two operands")
        if op in {"eq", "neq"}:
            for operand in value:
                if operand is None:
                    raise ValueError(
                        f"{path}.{op}: {op} does not accept null literals "
                        "(NULL semantics differ between evaluator and SQL "
                        "pushdown); use is_null instead"
                    )
        for i, item in enumerate(value):
            _validate_operand(
                item,
                depth + 1,
                f"{path}.{op}[{i}]",
                extra_ref_namespaces=extra_ref_namespaces,
            )
        return
    if op in {"in", "path_within_any"}:
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError(
                f"{path}.{op}: {op} requires [operand, [literal, ...]] or "
                f"[operand, {{claims: <name>}}]"
            )
        left, right = value
        _validate_operand(
            left,
            depth + 1,
            f"{path}.{op}[0]",
            extra_ref_namespaces=extra_ref_namespaces,
        )

        # Claims reference RHS: {claims: <name>} — scoped to in-RHS only.
        if isinstance(right, dict) and set(right.keys()) == {"claims"}:
            ref = right["claims"]
            if not isinstance(ref, str) or not ref:
                raise ValueError(
                    f"{path}.{op}[1]: claims reference must be a non-empty string, "
                    f"got {ref!r}"
                )
            return

        if not isinstance(right, list) or not right:
            raise ValueError(
                f"{path}.{op}: {op} requires a non-empty literal list or "
                f"{{claims: <name>}} as RHS"
            )
        for i, item in enumerate(right):
            if op == "path_within_any" and not isinstance(item, str):
                raise ValueError(
                    f"{path}.{op}[1][{i}]: path_within_any literal list items "
                    "must be strings"
                )
            if (
                op == "in"
                and not isinstance(item, (str, int, float, bool))
                and item is not None
            ):
                raise ValueError(
                    f"{path}.{op}[1][{i}]: in literal list items must be scalars or null"
                )
        return
    if op == "is_null":
        # Single operand (not a list)
        if isinstance(value, list):
            raise ValueError(
                f"{path}.{op}: is_null requires exactly one operand (not a list)"
            )
        _validate_operand(
            value,
            depth + 1,
            f"{path}.{op}",
            extra_ref_namespaces=extra_ref_namespaces,
        )
        return


def _validate_call(
    node: dict,
    depth: int,
    path: str,
    extra_ref_namespaces: Mapping[str, frozenset[str] | None] | None = None,
) -> None:
    target = node.get("call")
    args = node.get("args", [])
    if not isinstance(target, str):
        raise ValueError(f"{path}: call target must be a string")
    if target not in FUNCTIONS:
        raise ValueError(
            f"{path}: unknown function {target!r}; available: {sorted(FUNCTIONS)}"
        )
    fn = FUNCTIONS[target]
    if len(args) != len(fn.arg_types):
        raise ValueError(
            f"{path}: function {target!r} expects {len(fn.arg_types)} args, "
            f"got {len(args)}"
        )
    for i, (arg, t) in enumerate(zip(args, fn.arg_types)):
        # `arg_types` is the contract for LITERAL args only. Reference args
        # ({"row": "..."}, {"user": "..."}) bypass the type check here because
        # their resolved value is only known at evaluate time. The evaluator
        # is responsible for handling type mismatches at the row.
        if isinstance(arg, dict):
            _validate_operand(
                arg,
                depth + 1,
                f"{path}.args[{i}]",
                extra_ref_namespaces=extra_ref_namespaces,
            )
            continue
        if not isinstance(arg, t):
            raise ValueError(
                f"{path}.args[{i}]: function {target!r} arg {i} expected "
                f"{t.__name__}, got {type(arg).__name__}"
            )


class Expr(RootModel[dict]):
    """Policy expression AST. Validated at construction."""

    @model_validator(mode="after")
    def _validate(self):
        _validate_operand(self.root, allow_exists=True, extra_ref_namespaces={"authority": _TABLE_AUTHORITIES})
        return self


class FileExpr(RootModel[dict]):
    """File policy expression AST.

    Reuses the same operator/function/user/claims validation as table
    policies, with one additional reference namespace: ``{file: ...}``.
    Unknown file fields are accepted here and resolve to null at evaluation
    time, which makes persisted policy JSON fail closed instead of widening
    access.
    """

    @model_validator(mode="after")
    def _validate(self):
        _validate_operand(
            self.root,
            depth=0,
            path="$",
            allow_exists=True,
            extra_ref_namespaces={"file": None, "authority": _FILE_AUTHORITIES},
        )
        for spec in lookup_specs(self.root):
            pairs = [term["eq"] for term in spec["where"]["and"]]
            if sorted(right["subject"] for _, right in pairs) != ["location", "path"]:
                raise ValueError("File exists must match both location and path")
            fields = {left["row"] for left, _ in pairs}
            if len(fields) != 2 or any("." in name for name in fields):
                raise ValueError("File exists requires two distinct top-level fields")
        return self


Action = Literal["read", "create", "update", "delete"]
FileAction = Literal["read", "write", "delete", "list"]


class PolicyRuleRef(BaseModel):
    """A reference to a named PolicyRule, spliced inline at resolution time."""

    ref: str = Field(alias="$ref", min_length=1, max_length=100)
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


def lookup_specs(node: Any):
    """Yield only positive policy lookups, never arbitrary literal data."""
    if isinstance(node, dict):
        if "exists" in node:
            yield node["exists"]
        for child in node.get("and", node.get("or", [])):
            yield from lookup_specs(child)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    actions: list[Action] = Field(min_length=1)
    when: Expr | None = None

    @field_validator("when")
    @classmethod
    def _check_lookup(cls, when: Expr | None, info: ValidationInfo) -> Expr | None:
        if when is not None:
            for spec in lookup_specs(when.root):
                if info.data.get("actions") != ["read"]:
                    raise ValueError("Table lookups require a read-only policy")
                if not any(term["eq"][0]["row"] == "id" for term in spec["where"]["and"]):
                    raise ValueError("Table lookups must match the target document id")
        return when

    @model_validator(mode="before")
    @classmethod
    def _reject_ref_field(cls, data):
        if isinstance(data, dict) and "$ref" in data:
            raise ValueError('an inline rule must not carry $ref; use a bare {"$ref": name} entry')
        return data

    @field_validator("actions")
    @classmethod
    def _no_dup_actions(cls, v: list[Action]) -> list[Action]:
        if len(set(v)) != len(v):
            raise ValueError("actions must not contain duplicates")
        return v


class TablePolicies(BaseModel):
    policies: list[Policy | PolicyRuleRef] = Field(default_factory=list)


class FilePolicyRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    actions: list[FileAction] = Field(min_length=1)
    when: FileExpr | None = None
    max_signed_url_ttl: int | None = Field(
        default=None, ge=1, le=604800, strict=True, exclude_if=lambda value: value is None,
        description="Maximum signed URL lifetime in seconds for the prefix and actions, across all rules.",
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_ref_field(cls, data):
        if isinstance(data, dict) and "$ref" in data:
            raise ValueError('an inline rule must not carry $ref; use a bare {"$ref": name} entry')
        return data

    @field_validator("actions")
    @classmethod
    def _no_dup_actions(cls, v: list[FileAction]) -> list[FileAction]:
        if len(set(v)) != len(v):
            raise ValueError("actions must not contain duplicates")
        return v


class FilePolicies(BaseModel):
    policies: list[FilePolicyRule | PolicyRuleRef] = Field(default_factory=list)


class PolicyValidationError(BaseModel):
    """Single structured validation error for a policy document.

    `path` is a JSONPath-like string pointing into the document (e.g.
    ``$.policies[0].when.eq[1]``); `message` is the validator's prose
    error stripped of any embedded path prefix.
    """

    path: str
    message: str


class PolicyValidationResponse(BaseModel):
    """Outcome of a `POST /api/tables/policies/validate` call.

    `ok` mirrors whether the document validated cleanly. On failure, every
    error from the AST validator is surfaced via `errors`. Endpoint always
    returns 200 — callers parse this body to render structured feedback,
    which is why the validator's `ValueError` is not allowed to escape into
    a FastAPI 422.
    """

    ok: bool
    errors: list[PolicyValidationError] = Field(default_factory=list)
