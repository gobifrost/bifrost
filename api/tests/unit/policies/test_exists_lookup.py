"""Contract tests for opt-in policy existence lookups."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from shared.policies.evaluate import evaluate
from src.core.principal import UserPrincipal
from src.models.contracts.policies import Expr, FileExpr
from src.models.orm.tables import Document, Table


def test_exists_lookup_accepts_exact_subject_conjunction_for_file_and_table() -> None:
    """The one lookup grammar works for a file subject and a table-row subject."""
    file_expr = FileExpr.model_validate({"and": [
        {"exists": {
            "table": "file-grants",
            "where": {"and": [
                {"eq": [{"row": "path"}, {"subject": "path"}]},
                {"eq": [{"row": "location"}, {"subject": "location"}]},
            ]},
        }},
        {"eq": [True, True]},
    ]})
    table_expr = Expr.model_validate({"or": [
        {"exists": {
            "table": "parents",
            "where": {"and": [
                {"eq": [{"row": "id"}, {"subject": "parent_id"}]},
                {"eq": [{"row": "kind"}, {"subject": "parent_kind"}]},
            ]},
        }},
        {"eq": [False, True]},
    ]})

    assert file_expr.root["and"][0]["exists"]["table"] == "file-grants"
    assert table_expr.root["or"][0]["exists"]["table"] == "parents"


@pytest.mark.parametrize("where", [
    {"or": [{"eq": [{"row": "id"}, {"subject": "parent_id"}]}, {"eq": [{"row": "id"}, "other"]}]},
    {"gt": [{"row": "id"}, {"subject": "parent_id"}]},
    {"eq": [{"row": "id"}, {"user": "user_id"}]},
])
def test_exists_lookup_rejects_non_exact_subject_conditions(where: dict) -> None:
    with pytest.raises(ValidationError, match="exists"):
        Expr.model_validate({"and": [
            {"exists": {"table": "parents", "where": where}},
            {"eq": [True, True]},
        ]})


def test_exists_lookup_without_the_opt_in_resolver_fails_closed() -> None:
    expr = Expr.model_validate({"and": [{
        "exists": {
            "table": "parents",
            "where": {"and": [
                {"eq": [{"row": "id"}, {"subject": "parent_id"}]},
            ]},
        }
    }, {"eq": [True, True]}]})

    assert evaluate(expr, row={"parent_id": "p-1"}, user=object()) is False


def test_exists_is_allowed_at_root_but_cannot_be_inverted() -> None:
    lookup = {"exists": {"table": "parents", "active_organization_field": "organization_id",
                         "where": {"and": [{"eq": [{"row": "id"}, {"subject": "parent_id"}]}]}}}
    assert Expr.model_validate(lookup).root == lookup
    for expression in ({"not": lookup}, {"eq": [False, lookup]},
                       {"not": {"or": [lookup, False]}}, {"is_null": lookup}):
        with pytest.raises(ValidationError, match="positive and/or"):
            Expr.model_validate(expression)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 1, 2])
async def test_unique_visible_file_match(db_session, count):
    from shared.policies.lookup import readable_paths

    target = Table(name="file-grants", access={"policies": [
        {"name": "visible", "actions": ["read"], "when": {"eq": [{"row": "visible"}, True]}},
    ]})
    db_session.add(target)
    await db_session.flush()
    for i in range(count):
        db_session.add(Document(id=str(i), table_id=target.id,
                                data={"path": "x", "location": "uploads", "visible": i == 0}))
    await db_session.flush()
    spec = {"table": "file-grants", "where": {"and": [
        {"eq": [{"row": "path"}, {"subject": "path"}]},
        {"eq": [{"row": "location"}, {"subject": "location"}]},
    ]}}
    user = UserPrincipal(user_id=uuid4(), email="policy@example.com", organization_id=None)
    visible = await readable_paths(spec, ["x", "y"], "uploads", user, db_session, None, None)
    assert visible == ({"x"} if count == 1 else set())


@pytest.mark.asyncio
async def test_global_grant_checks_owner_activity_and_exact_namespace(db_session):
    from shared.policies.lookup import readable_paths
    from src.models.orm.organizations import Organization

    owner = Organization(name="Grant owner", created_by="test")
    target = Table(name="shared-files", access={"policies": [{"name": "read", "actions": ["read"]}]})
    db_session.add_all([owner, target])
    await db_session.flush()
    db_session.add(Document(table_id=target.id, id="grant", data={
        "path": "x", "location": "uploads", "owner": str(owner.id),
    }))
    await db_session.flush()
    user = UserPrincipal(user_id=uuid4(), email="provider@example.com", organization_id=uuid4())
    spec = {"table": target.name, "active_organization_field": "owner", "where": {"and": [
        {"eq": [{"row": "path"}, {"subject": "path"}]},
        {"eq": [{"row": "location"}, {"subject": "location"}]},
    ]}}
    assert await readable_paths(spec, ["x"], "uploads", user, db_session, None, None) == {"x"}
    assert not await readable_paths(spec, ["x"], "uploads", user, db_session, None, uuid4())
    assert not await readable_paths(spec, ["x"], "uploads", user, db_session, owner.id, None)
    assert not await readable_paths(spec, ["x"], "other", user, db_session, None, None)
    owner.is_active = False
    await db_session.flush()
    assert not await readable_paths(spec, ["x"], "uploads", user, db_session, None, None)
