"""Pure-function evaluator tests."""

from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID
from shared.policies.evaluate import evaluate
from src.models.contracts.policies import Expr


@dataclass
class FakeUser:
    user_id: UUID = field(default_factory=uuid4)
    email: str = "u@example.com"
    organization_id: UUID | None = None
    is_platform_admin: bool = False
    role_ids: list[UUID] = field(default_factory=list)
    role_names: list[str] = field(default_factory=list)
    policy_authorities: frozenset[str] = field(default_factory=frozenset)


def _e(d: dict) -> Expr:
    return Expr.model_validate(d)


# --- Literals and references ---


def test_eq_literal_literal():
    assert evaluate(_e({"eq": [1, 1]}), row={}, user=FakeUser()) is True
    assert evaluate(_e({"eq": [1, 2]}), row={}, user=FakeUser()) is False


def test_eq_row_reference():
    expr = _e({"eq": [{"row": "x"}, 5]})
    assert evaluate(expr, row={"x": 5}, user=FakeUser()) is True
    assert evaluate(expr, row={"x": 6}, user=FakeUser()) is False
    assert evaluate(expr, row={}, user=FakeUser()) is False  # missing → null → ne


def test_eq_user_reference():
    uid = uuid4()
    user = FakeUser(user_id=uid)
    expr = _e({"eq": [{"row": "owner"}, {"user": "user_id"}]})
    assert evaluate(expr, row={"owner": str(uid)}, user=user) is True
    assert evaluate(expr, row={"owner": str(uuid4())}, user=user) is False


def test_user_is_platform_admin_is_false_without_the_built_in_role():
    expr = _e({"user": "is_platform_admin"})
    assert evaluate(expr, row={}, user=FakeUser(is_platform_admin=False)) is False


def test_user_is_platform_admin_uses_role_id_instead_of_a_flag():
    expr = _e({"user": "is_platform_admin"})

    assert evaluate(
        expr,
        row={},
        user=FakeUser(is_platform_admin=False, role_ids=[PLATFORM_ADMIN_ROLE_ID]),
    ) is True
    assert evaluate(expr, row={}, user=FakeUser(is_platform_admin=True)) is False


def test_direct_admin_does_not_match_workflow_authority():
    admin = FakeUser(role_ids=[PLATFORM_ADMIN_ROLE_ID])
    assert not evaluate(_e({"authority": "workflow"}), row={}, user=admin)


def test_full_access_satisfies_the_legacy_admin_term_and_the_authority():
    """Policies written with ``user.is_platform_admin`` admitted every workflow
    before Zero Trust Automation; a Full Access run keeps that, while a direct
    caller or a run without the authority does not."""
    user_fact = _e({"user": "is_platform_admin"})
    authority = _e({"authority": "platform_admin"})
    full_execution = FakeUser(policy_authorities=frozenset({"platform_admin"}))
    direct_person = FakeUser()

    assert evaluate(user_fact, row={}, user=full_execution) is True
    assert evaluate(authority, row={}, user=full_execution) is True
    assert evaluate(user_fact, row={}, user=direct_person) is False
    assert evaluate(authority, row={}, user=direct_person) is False


# --- Logic ---


def test_and_short_circuits_on_false():
    expr = _e({
        "and": [
            {"eq": [1, 2]},  # false
            {"eq": [{"row": "missing"}, 1]},  # would be false too
        ]
    })
    assert evaluate(expr, row={}, user=FakeUser()) is False


def test_and_all_true():
    expr = _e({"and": [{"eq": [1, 1]}, {"eq": [2, 2]}]})
    assert evaluate(expr, row={}, user=FakeUser()) is True


def test_or_short_circuits_on_true():
    expr = _e({"or": [{"eq": [1, 1]}, {"eq": [{"row": "x"}, 99]}]})
    assert evaluate(expr, row={}, user=FakeUser()) is True


def test_not():
    assert evaluate(_e({"not": {"eq": [1, 1]}}), row={}, user=FakeUser()) is False
    assert evaluate(_e({"not": {"eq": [1, 2]}}), row={}, user=FakeUser()) is True


# --- Comparisons ---


def test_lt_lte_gt_gte_numbers():
    user = FakeUser()
    assert evaluate(_e({"lt": [1, 2]}), row={}, user=user) is True
    assert evaluate(_e({"lt": [2, 2]}), row={}, user=user) is False
    assert evaluate(_e({"lte": [2, 2]}), row={}, user=user) is True
    assert evaluate(_e({"gt": [3, 2]}), row={}, user=user) is True
    assert evaluate(_e({"gte": [2, 2]}), row={}, user=user) is True


def test_neq():
    assert evaluate(_e({"neq": [1, 2]}), row={}, user=FakeUser()) is True
    assert evaluate(_e({"neq": [1, 1]}), row={}, user=FakeUser()) is False


# --- Membership ---


def test_in_membership():
    user = FakeUser()
    expr = _e({"in": [{"row": "status"}, ["draft", "review"]]})
    assert evaluate(expr, row={"status": "draft"}, user=user) is True
    assert evaluate(expr, row={"status": "done"}, user=user) is False
    assert evaluate(expr, row={}, user=user) is False  # missing


# --- is_null ---


def test_is_null_missing_field():
    expr = _e({"is_null": {"row": "absent"}})
    assert evaluate(expr, row={}, user=FakeUser()) is True
    assert evaluate(expr, row={"absent": "x"}, user=FakeUser()) is False


def test_is_null_explicit_null():
    expr = _e({"is_null": {"row": "x"}})
    assert evaluate(expr, row={"x": None}, user=FakeUser()) is True


def test_not_is_null_pattern():
    """Common idiom: 'is set' check."""
    expr = _e({"not": {"is_null": {"row": "manager_user_id"}}})
    user = FakeUser()
    assert evaluate(expr, row={"manager_user_id": "abc"}, user=user) is True
    assert evaluate(expr, row={}, user=user) is False


# --- Calls ---


def test_has_role_match_by_name():
    expr = _e({"call": "has_role", "args": ["admin"]})
    assert evaluate(expr, row={}, user=FakeUser(role_names=["admin"])) is True
    assert evaluate(expr, row={}, user=FakeUser(role_names=["viewer"])) is False


def test_has_role_match_by_uuid_string():
    role_id = uuid4()
    expr = _e({"call": "has_role", "args": [str(role_id)]})
    assert evaluate(expr, row={}, user=FakeUser(role_ids=[role_id])) is True


# --- Realistic policy scenarios ---


def test_owner_can_edit_open_policy():
    """User owns row AND status is open."""
    uid = uuid4()
    user = FakeUser(user_id=uid)
    policy = _e({
        "and": [
            {"eq": [{"row": "created_by"}, {"user": "user_id"}]},
            {"eq": [{"row": "status"}, "open"]},
        ]
    })
    # Owner, open: allow
    assert evaluate(policy, row={"created_by": str(uid), "status": "open"}, user=user) is True
    # Owner, done: deny
    assert evaluate(policy, row={"created_by": str(uid), "status": "done"}, user=user) is False
    # Other, open: deny
    assert evaluate(policy, row={"created_by": str(uuid4()), "status": "open"}, user=user) is False


def test_manager_reads_reports_policy():
    """Manager can read rows where ROW.manager_user_id == USER.user_id."""
    mgr_id = uuid4()
    mgr = FakeUser(user_id=mgr_id)
    policy = _e({"eq": [{"row": "manager_user_id"}, {"user": "user_id"}]})
    assert evaluate(policy, row={"manager_user_id": str(mgr_id)}, user=mgr) is True
    assert evaluate(policy, row={"manager_user_id": str(uuid4())}, user=mgr) is False


def test_admin_bypass_policy():
    """Platform admin shortcut."""
    policy = _e({"user": "is_platform_admin"})
    assert evaluate(policy, row={"any": "row"}, user=FakeUser(role_ids=[PLATFORM_ADMIN_ROLE_ID])) is True
    assert evaluate(policy, row={"any": "row"}, user=FakeUser(is_platform_admin=False)) is False


def test_own_org_policy():
    """User can see rows in their own org."""
    org_id = uuid4()
    user = FakeUser(organization_id=org_id)
    policy = _e({"eq": [{"row": "organization_id"}, {"user": "organization_id"}]})
    assert evaluate(policy, row={"organization_id": str(org_id)}, user=user) is True
    assert evaluate(policy, row={"organization_id": str(uuid4())}, user=user) is False


# --- Type semantics ---


def test_string_eq_with_uuid_value_from_user():
    """UUID values from user namespace stringify before compare."""
    uid = uuid4()
    user = FakeUser(user_id=uid)
    expr = _e({"eq": [{"row": "user_id"}, {"user": "user_id"}]})
    # Row has the UUID as a string (JSONB extraction yields string)
    assert evaluate(expr, row={"user_id": str(uid)}, user=user) is True


def test_null_propagates_in_eq():
    """eq([missing, anything]) is false (does not error)."""
    expr = _e({"eq": [{"row": "x"}, "value"]})
    assert evaluate(expr, row={}, user=FakeUser()) is False


def test_boolean_field_eq():
    """Boolean fields compare correctly."""
    expr = _e({"eq": [{"row": "enabled"}, True]})
    user = FakeUser()
    assert evaluate(expr, row={"enabled": True}, user=user) is True
    assert evaluate(expr, row={"enabled": False}, user=user) is False


# --- Top-level boolean coercion ---


def test_bare_literal_top_level_coerces_to_bool():
    """A top-level bare literal coerces to bool (truthy → True)."""
    user = FakeUser()
    assert evaluate(_e({"eq": ["yes", "yes"]}), row={}, user=user) is True
    # A reference resolving to a non-empty string is truthy
    expr = _e({"eq": [{"row": "x"}, "v"]})
    assert evaluate(expr, row={"x": "v"}, user=user) is True


# --- row=None contract (DELETE events) ---


def test_row_none_resolves_refs_to_none():
    """row=None makes every {"row": ...} reference resolve to None."""
    user = FakeUser()
    expr = _e({"eq": [{"row": "x"}, "v"]})
    # Null left side -> NULL-as-false
    assert evaluate(expr, row=None, user=user) is False
    # User-only refs still work
    expr_user = _e({"user": "is_platform_admin"})
    assert evaluate(expr_user, row=None, user=FakeUser(role_ids=[PLATFORM_ADMIN_ROLE_ID])) is True


# --- is_null on nested paths ---


def test_is_null_nested_missing_path():
    """is_null on a nested path where an intermediate is missing."""
    expr = _e({"is_null": {"row": "a.b.c"}})
    assert evaluate(expr, row={}, user=FakeUser()) is True
    assert evaluate(expr, row={"a": None}, user=FakeUser()) is True
    assert evaluate(expr, row={"a": "scalar"}, user=FakeUser()) is True
    assert evaluate(expr, row={"a": {"b": {"c": "v"}}}, user=FakeUser()) is False


# --- in-membership with mixed types ---


def test_in_membership_mixed_types():
    """`in` with a list containing both an int and a string matches by Python equality."""
    expr = _e({"in": [{"row": "x"}, [1, "1"]]})
    user = FakeUser()
    # String "1" matches the literal "1" in the list
    assert evaluate(expr, row={"x": "1"}, user=user) is True
    # Int 1 matches the literal 1 in the list
    assert evaluate(expr, row={"x": 1}, user=user) is True
    assert evaluate(expr, row={"x": 2}, user=user) is False


# --- eq against literal None is rejected at validate time ---


def test_eq_against_literal_none_rejected():
    """eq/neq with a literal None is rejected at construction. Evaluator and SQL
    pushdown disagree on its meaning, so the only safe shape is `is_null`."""
    user = FakeUser()
    with pytest.raises(ValidationError, match="use is_null"):
        _e({"eq": [{"row": "x"}, None]})
    # The correct shape:
    assert evaluate(_e({"is_null": {"row": "x"}}), row={"x": None}, user=user) is True


# --- Custom Claims ({claims: <name>}) ---


def test_in_with_claims_rhs_membership_hit():
    from types import SimpleNamespace

    user = SimpleNamespace(
        user_id="u1", organization_id="o1",
        role_ids=[], role_names=[], is_platform_admin=False,
        email="u@x", claims={"allowed_campus_ids": ["c1", "c2"]},
    )
    expr = Expr({"in": [{"row": "campus_id"}, {"claims": "allowed_campus_ids"}]})
    assert evaluate(expr, {"campus_id": "c1"}, user) is True


def test_in_with_claims_rhs_membership_miss():
    from types import SimpleNamespace

    user = SimpleNamespace(
        user_id="u1", organization_id="o1",
        role_ids=[], role_names=[], is_platform_admin=False,
        email="u@x", claims={"allowed_campus_ids": ["c1", "c2"]},
    )
    expr = Expr({"in": [{"row": "campus_id"}, {"claims": "allowed_campus_ids"}]})
    assert evaluate(expr, {"campus_id": "c9"}, user) is False


def test_in_with_claims_rhs_empty_list_denies():
    from types import SimpleNamespace

    user = SimpleNamespace(
        user_id="u1", organization_id="o1",
        role_ids=[], role_names=[], is_platform_admin=False,
        email="u@x", claims={"allowed_campus_ids": []},
    )
    expr = Expr({"in": [{"row": "campus_id"}, {"claims": "allowed_campus_ids"}]})
    assert evaluate(expr, {"campus_id": "anything"}, user) is False


def test_in_with_claims_rhs_missing_claim_denies():
    from types import SimpleNamespace

    user = SimpleNamespace(
        user_id="u1", organization_id="o1",
        role_ids=[], role_names=[], is_platform_admin=False,
        email="u@x", claims={},
    )
    expr = Expr({"in": [{"row": "campus_id"}, {"claims": "allowed_campus_ids"}]})
    assert evaluate(expr, {"campus_id": "c1"}, user) is False


def test_in_with_claims_rhs_user_has_no_claims_attribute():
    from types import SimpleNamespace

    user = SimpleNamespace(
        user_id="u1", organization_id="o1",
        role_ids=[], role_names=[], is_platform_admin=False,
        email="u@x",
    )  # NO `claims` attribute at all
    expr = Expr({"in": [{"row": "campus_id"}, {"claims": "allowed_campus_ids"}]})
    assert evaluate(expr, {"campus_id": "c1"}, user) is False


def test_claims_in_compound_and_expression():
    """Realistic two-claim policy."""
    from types import SimpleNamespace

    user = SimpleNamespace(
        user_id="u1", organization_id="o1",
        role_ids=[], role_names=[], is_platform_admin=False,
        email="u@x",
        claims={"allowed_campus_ids": ["c1"], "allowed_doc_type_ids": ["d1"]},
    )
    expr = Expr({"and": [
        {"in": [{"row": "campus_id"}, {"claims": "allowed_campus_ids"}]},
        {"in": [{"row": "doc_type_id"}, {"claims": "allowed_doc_type_ids"}]},
    ]})
    assert evaluate(expr, {"campus_id": "c1", "doc_type_id": "d1"}, user) is True
    assert evaluate(expr, {"campus_id": "c1", "doc_type_id": "d2"}, user) is False


@pytest.mark.parametrize("op", ["eq", "neq", "lt", "lte", "gt", "gte"])
def test_null_comparisons_remain_unknown_under_negation(op):
    user = FakeUser()
    expr = _e({"not": {op: [{"row": "x"}, 5]}})
    assert evaluate(expr, {}, user) is False
    assert evaluate(expr, {"x": None}, user) is False


def test_unorderable_comparison_remains_unknown_under_negation():
    assert evaluate(_e({"not": {"lt": [{"row": "x"}, 5]}}), {"x": "a"}, FakeUser()) is False


@pytest.mark.parametrize(
    ("operator", "other", "expected"),
    [("and", True, False), ("and", False, True),
     ("or", True, False), ("or", False, False)],
)
def test_unknown_boolean_truth_tables(operator, other, expected):
    unknown = {"eq": [{"row": "x"}, 5]}
    expr = _e({"not": {operator: [unknown, {"eq": [other, True]}]}})
    assert evaluate(expr, {}, FakeUser()) is expected


@pytest.mark.parametrize(
    ("value", "items", "expected"),
    [(None, [], True), (None, ["a"], False),
     ("a", [None, "a"], False), ("b", [None, "a"], False),
     ("b", ["a"], True)],
)
def test_negated_membership_null_semantics(value, items, expected):
    from types import SimpleNamespace

    user = SimpleNamespace(claims={"scope": items})
    expr = _e({"not": {"in": [{"row": "x"}, {"claims": "scope"}]}})
    assert evaluate(expr, {"x": value}, user) is expected
