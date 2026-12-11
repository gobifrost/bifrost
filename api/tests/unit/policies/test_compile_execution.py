"""Postgres-execution tests for the policy SQL compiler.

The unit tests in ``test_compile.py`` only verify rendered SQL strings.
This file actually executes compiled expressions against real Postgres,
which is the only way to catch the bug class where rendered SQL parses
but fails at execution (e.g. the original ``data->>'finalized' = TRUE``
which is text-vs-bool and raises in Postgres).

Spec contract being verified: when ``{eq: [{row: bool_field}, true]}``
is compiled and run, it must:
  - not raise at execution (the original bug)
  - return rows where the JSONB value is the matching bool
  - silently exclude rows where the field is a type mismatch (string,
    missing, etc.) instead of raising
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.policies.compile import compile_to_sql
from src.models.contracts.policies import Expr
from src.models.orm.tables import Document, Table


class _User:
    def __init__(self, user_id=None):
        self.user_id = user_id or uuid4()
        self.organization_id = None
        self.is_platform_admin = False
        self.role_ids: list = []
        self.role_names: list = []


async def _seed_table_with_rows(db_session: AsyncSession, rows: list[dict]) -> Table:
    """Insert a Table and one Document per row payload; return the Table."""
    table = Table(id=uuid4(), name=f"t_{uuid4().hex[:8]}", organization_id=None)
    db_session.add(table)
    await db_session.flush()
    for row in rows:
        db_session.add(Document(id=str(uuid4()), table_id=table.id, data=row))
    await db_session.flush()
    return table


async def _run(db_session: AsyncSession, table: Table, expr_dict: dict) -> set[str]:
    """Compile expr, run against ``documents`` filtered to this table, return matched ids."""
    expr = Expr.model_validate(expr_dict)
    where = compile_to_sql(expr, _User())
    stmt = select(Document.id).where(Document.table_id == table.id).where(where)
    result = await db_session.execute(stmt)
    return {row[0] for row in result.all()}


# --- Bool field ----------------------------------------------------------

@pytest.mark.asyncio
async def test_exec_eq_bool_true_matches_only_bool_true(db_session: AsyncSession):
    """`{eq: [{row: finalized}, true]}` returns ONLY rows where finalized==true.
    Type mismatches (string "yes", missing field) are silently excluded.
    """
    rows = [
        {"finalized": True, "label": "match"},
        {"finalized": False, "label": "bool-false"},
        {"finalized": "yes", "label": "string-mismatch"},
        {"label": "missing-field"},
    ]
    table = await _seed_table_with_rows(db_session, rows)

    matched_ids = await _run(db_session, table, {"eq": [{"row": "finalized"}, True]})

    # We don't know the assigned doc ids, so re-fetch and inspect labels.
    fetched = await db_session.execute(
        select(Document.id, Document.data).where(Document.table_id == table.id)
    )
    by_id = {doc_id: data for doc_id, data in fetched.all()}
    matched_labels = {by_id[doc_id]["label"] for doc_id in matched_ids}
    assert matched_labels == {"match"}, (
        f"expected only the bool-true row; got {matched_labels}"
    )


@pytest.mark.asyncio
async def test_exec_eq_bool_false_matches_only_bool_false(db_session: AsyncSession):
    rows = [
        {"finalized": True, "label": "bool-true"},
        {"finalized": False, "label": "match"},
        {"finalized": "no", "label": "string-mismatch"},
    ]
    table = await _seed_table_with_rows(db_session, rows)

    matched_ids = await _run(db_session, table, {"eq": [{"row": "finalized"}, False]})

    fetched = await db_session.execute(
        select(Document.id, Document.data).where(Document.table_id == table.id)
    )
    by_id = {doc_id: data for doc_id, data in fetched.all()}
    matched_labels = {by_id[doc_id]["label"] for doc_id in matched_ids}
    assert matched_labels == {"match"}


# --- Numeric field --------------------------------------------------------

@pytest.mark.asyncio
async def test_exec_eq_int_matches_only_matching_number(db_session: AsyncSession):
    rows = [
        {"count": 5, "label": "match"},
        {"count": 10, "label": "different-number"},
        {"count": "5", "label": "string-mismatch"},
    ]
    table = await _seed_table_with_rows(db_session, rows)

    matched_ids = await _run(db_session, table, {"eq": [{"row": "count"}, 5]})

    fetched = await db_session.execute(
        select(Document.id, Document.data).where(Document.table_id == table.id)
    )
    by_id = {doc_id: data for doc_id, data in fetched.all()}
    matched_labels = {by_id[doc_id]["label"] for doc_id in matched_ids}
    assert matched_labels == {"match"}


@pytest.mark.asyncio
async def test_exec_lt_int_executes_and_orders_numerics(db_session: AsyncSession):
    """`{lt: [{row: count}, 10]}` must execute (no error) and order numerics.

    The critical property — and the whole point of this fix — is that the
    query EXECUTES against Postgres. The original `data->>'count' < 10`
    (text-vs-int) raised. The JSONB-compare form `data->'count' < '10'::jsonb`
    runs cleanly.

    """
    rows = [
        {"count": 5, "label": "below"},
        {"count": 15, "label": "above"},
    ]
    table = await _seed_table_with_rows(db_session, rows)

    matched_ids = await _run(db_session, table, {"lt": [{"row": "count"}, 10]})

    fetched = await db_session.execute(
        select(Document.id, Document.data).where(Document.table_id == table.id)
    )
    by_id = {doc_id: data for doc_id, data in fetched.all()}
    matched_labels = {by_id[doc_id]["label"] for doc_id in matched_ids}
    assert matched_labels == {"below"}


# --- Real-world shape: shared_read_in_org ---------------------------------

@pytest.mark.asyncio
async def test_exec_shared_read_in_org_shape(db_session: AsyncSession):
    """The exact policy shape that motivated this fix:
    `{eq: [{row: shared}, true]}` for collaborative artifact sharing.
    """
    rows = [
        {"shared": True, "title": "shared-doc"},
        {"shared": False, "title": "private-doc"},
        {"title": "missing-flag"},
    ]
    table = await _seed_table_with_rows(db_session, rows)

    matched_ids = await _run(db_session, table, {"eq": [{"row": "shared"}, True]})

    fetched = await db_session.execute(
        select(Document.id, Document.data).where(Document.table_id == table.id)
    )
    by_id = {doc_id: data for doc_id, data in fetched.all()}
    matched_titles = {by_id[doc_id]["title"] for doc_id in matched_ids}
    assert matched_titles == {"shared-doc"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("claims", "expected"),
    [({}, set()), ({"scope": []}, {"a", "b"}),
     ({"scope": ["a"]}, {"b"})],
)
async def test_negated_claim_evaluator_and_postgres_agree(db_session, claims, expected):
    from types import SimpleNamespace

    from shared.policies.evaluate import evaluate

    rows = [{"scope": "a"}, {"scope": "b"}]
    table = await _seed_table_with_rows(db_session, rows)
    user = SimpleNamespace(claims=claims)
    expr = Expr({"not": {"in": [{"row": "scope"}, {"claims": "scope"}]}})
    result = await db_session.execute(
        select(Document.data).where(Document.table_id == table.id, compile_to_sql(expr, user))
    )
    assert {row[0]["scope"] for row in result} == expected
    assert {row["scope"] for row in rows if evaluate(expr, row, user)} == expected


@pytest.mark.asyncio
async def test_independent_allow_rule_survives_unresolved_claim(db_session):
    from types import SimpleNamespace

    from shared.policies.probe import compile_read_filter, evaluate_action
    from src.models.contracts.policies import TablePolicies

    policies = TablePolicies.model_validate({"policies": [
        {"name": "unresolved", "actions": ["read"], "when":
            {"not": {"in": [{"row": "scope"}, {"claims": "scope"}]}}},
        {"name": "allow", "actions": ["read"], "when":
            {"eq": [{"row": "scope"}, "a"]}},
    ]})
    rows = [{"scope": "a"}, {"scope": "b"}]
    table = await _seed_table_with_rows(db_session, rows)
    user = SimpleNamespace(claims={})
    result = await db_session.execute(
        select(Document.data).where(Document.table_id == table.id, compile_read_filter(policies, user))
    )
    assert {row[0]["scope"] for row in result} == {"a"}
    assert {row["scope"] for row in rows if evaluate_action("read", policies, row, user)} == {"a"}


@pytest.mark.asyncio
async def test_mapped_timestamp_ordering_preserves_offset(db_session):
    from datetime import datetime, timezone

    table = await _seed_table_with_rows(db_session, [{}])
    doc = await db_session.scalar(select(Document).where(Document.table_id == table.id))
    doc.created_at = datetime(2025, 1, 1, 0, 30, tzinfo=timezone.utc)
    await db_session.flush()
    doc.updated_at = datetime.fromisoformat("2025-01-01T02:00:00+02:00")
    await db_session.flush()
    # updated_at is 00:00 UTC despite its later local clock time.
    matched = await _run(db_session, table, {
        "gt": [{"row": "created_at"}, {"row": "updated_at"}],
    })
    assert matched == {doc.id}


@pytest.mark.asyncio
@pytest.mark.parametrize("op", ["eq", "neq", "lt", "lte", "gt", "gte"])
async def test_json_null_and_missing_comparisons_agree_with_evaluator(db_session, op):
    from shared.policies.evaluate import evaluate

    rows = [{"label": "missing"}, {"label": "null", "x": None},
            {"label": "equal", "x": 5}, {"label": "other", "x": 8}]
    table = await _seed_table_with_rows(db_session, rows)
    expr = Expr({"not": {op: [{"row": "x"}, 5]}})
    user = _User()
    result = await db_session.execute(
        select(Document.data).where(Document.table_id == table.id, compile_to_sql(expr, user))
    )
    actual = {row[0]["label"] for row in result}
    assert actual == {row["label"] for row in rows if evaluate(expr, row, user)}
    assert not actual.intersection({"missing", "null"})


@pytest.mark.asyncio
@pytest.mark.parametrize("items", [[], ["a"], [None, "a"]])
async def test_negated_membership_nulls_agree_with_evaluator(db_session, items):
    from types import SimpleNamespace

    from shared.policies.evaluate import evaluate

    rows = [{"label": "missing"}, {"label": "null", "x": None},
            {"label": "match", "x": "a"}, {"label": "other", "x": "b"}]
    table = await _seed_table_with_rows(db_session, rows)
    expr = Expr({"not": {"in": [{"row": "x"}, {"claims": "scope"}]}})
    user = SimpleNamespace(claims={"scope": items})
    result = await db_session.execute(
        select(Document.data).where(Document.table_id == table.id, compile_to_sql(expr, user))
    )
    assert {row[0]["label"] for row in result} == {
        row["label"] for row in rows if evaluate(expr, row, user)
    }


@pytest.mark.asyncio
async def test_dynamic_ordering_matches_evaluator(db_session):
    from shared.policies.evaluate import evaluate

    rows = [
        {"label": "number", "x": 2, "y": 10},
        {"label": "decimal", "x": 2.5, "y": 2},
        {"label": "large number", "x": 10**23, "y": 1e23},
        {"label": "string", "x": "ä", "y": "z"},
        {"label": "boolean", "x": False, "y": True},
        {"label": "mixed", "x": True, "y": 1},
        {"label": "array", "x": [1], "y": [2]},
        {"label": "object", "x": {}, "y": {}},
        {"label": "null", "x": None, "y": 2},
        {"label": "missing", "y": 2},
        {"label": "nested object", "x": {"0": 1}, "y": 2},
        {"label": "nested array", "x": [1], "y": 2},
    ]
    table = await _seed_table_with_rows(db_session, rows)
    user = _User()
    for op in ("lt", "lte", "gt", "gte"):
        for left, right in (
            ({"row": "x"}, {"row": "y"}),
            ({"row": "x.0"}, {"row": "y"}),
            ({"row": "x"}, 2),
            (2, {"row": "x"}),
            ({"row": "x"}, "z"),
            ({"row": "x"}, True),
        ):
            for negated in (False, True):
                rule = {op: [left, right]}
                expr = Expr({"not": rule} if negated else rule)
                result = await db_session.execute(
                    select(Document.data).where(
                        Document.table_id == table.id, compile_to_sql(expr, user)
                    )
                )
                actual = {item[0]["label"] for item in result}
                expected = {row["label"] for row in rows if evaluate(expr, row, user)}
                assert actual == expected, (op, left, right, negated, actual, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("reference", [{"user": "email"}, {"authority": "platform_admin"}])
async def test_dynamic_ordering_resolved_values_matches_evaluator(db_session, reference):
    from types import SimpleNamespace

    from shared.policies.evaluate import evaluate

    rows = [
        {"label": "string", "x": "a"},
        {"label": "number", "x": 1},
        {"label": "boolean", "x": True},
        {"label": "null", "x": None},
        {"label": "missing"},
    ]
    table = await _seed_table_with_rows(db_session, rows)
    user = SimpleNamespace(email="z", role_ids=[], policy_authorities=set())
    for op in ("lt", "lte", "gt", "gte"):
        for operands in (({"row": "x"}, reference), (reference, {"row": "x"})):
            for negated in (False, True):
                rule = {op: list(operands)}
                expr = Expr({"not": rule} if negated else rule)
                result = await db_session.execute(
                    select(Document.data).where(
                        Document.table_id == table.id, compile_to_sql(expr, user)
                    )
                )
                assert {item[0]["label"] for item in result} == {
                    row["label"] for row in rows if evaluate(expr, row, user)
                }


@pytest.mark.asyncio
async def test_dynamic_equality_membership_parity(db_session):
    from types import SimpleNamespace

    from shared.policies.evaluate import evaluate

    rows = [
        {"label": "bool", "x": True, "y": 1},
        {"label": "number", "x": 1, "y": 1.0},
        {"label": "decimal", "x": 10**23, "y": 1e23},
        {"label": "text", "x": "1", "y": 1},
        {"label": "null", "x": None, "y": None},
        {"label": "missing", "y": 1},
        {"label": "object", "x": {"0": 1}, "y": 1},
        {"label": "array", "x": [1], "y": 1},
    ]
    table = await _seed_table_with_rows(db_session, rows)
    user = SimpleNamespace(email="1", role_ids=[], claims={"scope": [True, 1e23, "1", None, uuid4()], "native": [uuid4()]})
    rules = [
        {op: operands} for op in ("eq", "neq") for operands in (
            [{"row": "x"}, {"row": "y"}],
            [{"row": "x"}, "1"], [True, {"row": "x"}],
            [{"row": "x.0"}, 1], [{"row": "x"}, {"user": "email"}],
        )
    ] + [
        {"in": [{"row": "x"}, [True, "1", 1e23]]},
        {"in": [{"row": "x.0"}, [1, None]]},
        {"in": [{"row": "x"}, {"claims": "scope"}]},
        {"in": [{"row": "x"}, {"claims": "native"}]},
        {"is_null": {"row": "x.0"}},
    ]
    expected_examples = {
        0: {"number", "decimal"},
        1: {"text"},
        2: {"bool"},
        3: {"object"},
        10: {"bool", "decimal", "text"},
    }
    for index, rule in enumerate(rules):
        for negated in (False, True):
            expr = Expr({"not": rule} if negated else rule)
            result = await db_session.execute(select(Document.data).where(
                Document.table_id == table.id, compile_to_sql(expr, user)
            ))
            actual = {item[0]["label"] for item in result}
            expected = {row["label"] for row in rows if evaluate(expr, row, user)}
            assert actual == expected, (rule, negated, actual, expected)
            if not negated and index in expected_examples:
                assert actual == expected_examples[index]


@pytest.mark.asyncio
async def test_mapped_timestamp_and_identifier_policy_parity(db_session: AsyncSession):
    from datetime import datetime, timezone

    from shared.policies.evaluate import evaluate
    from shared.table_batch_writes import _row_from_doc

    table = await _seed_table_with_rows(db_session, [{"operator": {"name": "operator"}}])
    doc = (await db_session.execute(select(Document).where(Document.table_id == table.id))).scalar_one()
    doc.created_at = datetime(2026, 1, 2, 12, tzinfo=timezone.utc)
    doc.updated_at = doc.created_at
    doc.created_by = "operator"
    await db_session.flush()
    row = _row_from_doc(doc)
    cases = [
        ({"eq": [{"row": "created_at"}, "2026-01-02T07:00:00-05:00"]}, True),
        ({"eq": [{"row": "created_at"}, {"row": "updated_at"}]}, True),
        ({"gt": [{"row": "created_at"}, "2026-01-02T11:00:00Z"]}, True),
        ({"not": {"eq": [{"row": "created_at"}, "invalid"]}}, False),
        ({"in": [{"row": "created_at"}, ["invalid", "2026-01-02T12:00:00Z"]]}, True),
        ({"not": {"in": [{"row": "created_at"}, ["invalid"]]}}, False),
        ({"eq": [{"row": "table_id"}, str(table.id)]}, True),
        ({"eq": [{"row": "created_by"}, "operator"]}, True),
        ({"eq": [{"row": "created_by"}, {"row": "operator.name"}]}, True),
        ({"lte": [{"row": "operator.name"}, {"row": "created_by"}]}, True),
    ]
    for expression, expected in cases:
        expr = Expr.model_validate(expression)
        assert evaluate(expr, row, _User()) is expected
        assert bool(await _run(db_session, table, expression)) is expected
