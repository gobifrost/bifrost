"""Plan selection must never change the meaning of a document filter."""

from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import false, literal, true
from sqlalchemy.dialects import postgresql

from shared import table_documents as documents
from src.models.contracts.tables import DocumentQuery
from src.models.orm.tables import Document, Table


@pytest.mark.parametrize("value", [
    "true", "false", "null", "42", "-1.0", "1e3", '[1, "a"]', '{"a": 1}',
    42, True, None, {"contains": "event"}, {"eq": "event", "ne": "other"},
])
def test_skip_ambiguous_strings_and_non_equality_filters(value):
    assert documents._string_lookup(uuid4(), {"field": value}, None) is None


def test_hint_is_specific_to_the_whole_filter_and_unrestricted_table():
    table_id = uuid4()
    where = {"org": {"eq": "1234-abcd"}, "kind": "event", "rank": 7}
    lookup = documents._string_lookup(table_id, where, literal(True))
    assert lookup is not None
    assert lookup.strings == {"org": "1234-abcd", "kind": "event"}
    same = documents._string_lookup(table_id, dict(reversed(where.items())), true())
    assert same is not None and same.hint is lookup.hint
    for other_id, other_where in [
        (uuid4(), where), (table_id, {**where, "rank": 8}), (table_id, {"kind": "event"}),
    ]:
        other = documents._string_lookup(other_id, other_where, None)
        assert other is not None and other.hint is not lookup.hint
    for policy in [literal(False), false(), Document.data["visibility"].astext == "public"]:
        assert documents._string_lookup(table_id, where, policy) is None


@pytest.mark.parametrize("total,elapsed", [(90_000, 0.01), (30, 2.0)])
def test_expensive_or_newly_common_indexed_count_disables_hint(monkeypatch, total, elapsed):
    clock = Mock(return_value=1.0)
    monkeypatch.setattr(documents, "monotonic", clock)
    hint = documents._CountHint()
    hint.observe(30, 0.0, indexed=False)
    assert hint.active()
    clock.return_value += elapsed
    hint.observe(total, 1.0, indexed=True)
    assert not hint.active()
    hint.observe(30, 1.0, indexed=False)
    assert not hint.active()  # Cool down until the original expiry.


def test_only_slow_selective_counts_train_and_hits_do_not_extend_expiry(monkeypatch):
    clock = Mock(return_value=1.0)
    monkeypatch.setattr(documents, "monotonic", clock)
    hint = documents._CountHint()
    hint.observe(1, 0.999, indexed=False)
    hint.observe(90_000, 0.0, indexed=False)
    assert not hint.active()
    hint.observe(0, 0.0, indexed=False)
    assert hint.active()
    clock.return_value = documents._HINT_SECONDS
    hint.observe(0, clock.return_value - 0.01, indexed=True)
    clock.return_value += 2
    assert not hint.active()


@pytest.mark.asyncio
@pytest.mark.parametrize("restriction", [
    {"document_ids": ["a"]}, {"after_document_id": "a"}, {"document_id_prefix": "a"},
    {"skip_count": True},
])
async def test_partial_reads_cannot_train_a_hint(monkeypatch, restriction):
    monkeypatch.setattr(documents, "_SLOW_COUNT_SECONDS", 0)
    db = AsyncMock()
    result = Mock()
    result.scalar.return_value = 2
    result.scalars.return_value.all.return_value = []
    db.execute.return_value = result
    repo = documents.DocumentRepository(db, Table(id=uuid4(), name="example"))
    where = {"kind": "event"}
    await repo.query(DocumentQuery(where=where, **restriction))
    await repo.count(where)
    stmt = db.execute.await_args.args[0]
    assert "@>" not in str(stmt.compile(dialect=postgresql.dialect()))


@pytest.mark.asyncio
@pytest.mark.parametrize("params,observed,total,walks", [
    ({"document_id_prefix": "a"}, None, None, False),
    ({"document_id_prefix": "a"}, 30, None, False),
    ({"document_id_prefix": "a"}, 90_000, None, True),
    ({"after_document_id": "a"}, 90_000, None, True),
    ({"document_id_prefix": "a"}, 90_000, 51, True),
    ({"document_id_prefix": "a"}, 90_000, 50, False),
    ({"document_id_prefix": "a", "document_ids": ["a1"]}, 90_000, None, False),
    ({"document_id_prefix": "a", "where": {"kind": "event", "rank": 7}}, 90_000, None, False),
    ({}, 90_000, None, False),
])
async def test_only_observed_common_string_pages_walk_the_index(params, observed, total, walks):
    db = AsyncMock()
    db.scalar.return_value = "on"
    result = Mock()
    result.scalars.return_value.all.return_value = []
    db.execute.return_value = result
    repo = documents.DocumentRepository(db, Table(id=uuid4(), name="example"))
    where = params.get("where", {"kind": "event"})
    if observed is not None:
        result.scalar.return_value = observed
        await repo.count(where)
    result.scalar.return_value = total
    query = DocumentQuery(limit=50, skip_count=total is None, **{"where": where, **params})
    await repo.query(query)
    statements = [str(call.args[0]) for call in db.execute.await_args_list]
    settings = [s for s in statements if s.startswith("SET LOCAL")]
    if walks:
        assert settings == ["SET LOCAL enable_sort = off", "SET LOCAL enable_sort = on"]
        assert statements.index(settings[0]) == len(statements) - 3
    else:
        db.scalar.assert_not_awaited()
        assert settings == []


def test_common_observation_expires_and_is_retired_by_a_selective_count(monkeypatch):
    clock = Mock(return_value=1.0)
    monkeypatch.setattr(documents, "monotonic", clock)
    hint = documents._CountHint()
    hint.observe(90_000, 0.0, indexed=False)
    assert hint.common_until > clock()
    clock.return_value += documents._HINT_SECONDS
    assert hint.common_until <= clock()
    hint.observe(90_000, clock() - 1, indexed=False)
    hint.observe(30, clock() - 1, indexed=False)
    assert hint.common_until == 0
    assert hint.active()
