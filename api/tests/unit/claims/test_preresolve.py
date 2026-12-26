"""Pre-resolving claim references from table policies."""

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from src.models.contracts.claims import ClaimQuery, CustomClaim
from src.models.contracts.policies import TablePolicies


def _claim(name: str, *, organization_id=None, solution_id=None, table="memberships") -> CustomClaim:
    return CustomClaim(
        id=uuid4(),
        organization_id=organization_id or uuid4(),
        solution_id=solution_id,
        name=name,
        type="list",
        query=ClaimQuery(table=table, select="campus_id"),
    )


@pytest.mark.asyncio
async def test_preresolve_resolves_each_referenced_claim_once(monkeypatch):
    from shared.claims import preresolve

    org_id = uuid4()
    claims = {
        "allowed_campus_ids": _claim("allowed_campus_ids"),
        "allowed_doc_type_ids": _claim("allowed_doc_type_ids"),
    }
    resolved: list[str] = []

    async def fake_load(db, loaded_org_id, loaded_solution_id=None):
        assert loaded_org_id == org_id
        assert loaded_solution_id is None
        return claims

    async def fake_resolve(claim, all_claims, user, db, resolving):
        resolved.append(claim.name)

    monkeypatch.setattr(preresolve, "_load_claims", fake_load)
    monkeypatch.setattr(preresolve, "_resolve_claim", fake_resolve)

    policies = TablePolicies.model_validate({
        "policies": [
            {
                "name": "scoped_read",
                "actions": ["read"],
                "when": {
                    "and": [
                        {
                            "in": [
                                {"row": "campus_id"},
                                {"claims": "allowed_campus_ids"},
                            ]
                        },
                        {
                            "in": [
                                {"row": "doc_type_id"},
                                {"claims": "allowed_doc_type_ids"},
                            ]
                        },
                        {
                            "in": [
                                {"row": "campus_id"},
                                {"claims": "allowed_campus_ids"},
                            ]
                        },
                    ]
                },
            }
        ]
    })

    await preresolve.preresolve_for_policies(
        SimpleNamespace(),
        policies,
        db=None,  # type: ignore[arg-type]
        org_id=org_id,
    )

    assert set(resolved) == {"allowed_campus_ids", "allowed_doc_type_ids"}
    assert len(resolved) == 2


@pytest.mark.asyncio
async def test_preresolve_noops_when_no_claim_refs(monkeypatch):
    from shared.claims import preresolve

    async def fail_load(db, org_id, solution_id=None):
        raise AssertionError("claims should not be loaded")

    monkeypatch.setattr(preresolve, "_load_claims", fail_load)
    policies = TablePolicies.model_validate({
        "policies": [
            {
                "name": "own_row",
                "actions": ["read"],
                "when": {"eq": [{"row": "created_by"}, {"user": "user_id"}]},
            }
        ]
    })

    await preresolve.preresolve_for_policies(
        SimpleNamespace(),
        policies,
        db=None,  # type: ignore[arg-type]
        org_id=uuid4(),
    )


@pytest.mark.e2e
async def test_load_claims_prefers_solution_claim_over_repo_claim(db_session):
    from shared.claims import preresolve
    from src.models.orm.custom_claims import CustomClaim as CustomClaimORM
    from src.models.orm.organizations import Organization
    from src.models.orm.solutions import Solution

    org = Organization(id=uuid4(), name=f"ClaimsOrg-{uuid4().hex[:8]}", created_by="test")
    db_session.add(org)
    await db_session.flush()
    sol = Solution(
        id=uuid4(),
        slug=f"claims-{uuid4().hex[:8]}",
        name="Claims",
        organization_id=org.id,
    )
    db_session.add(sol)
    await db_session.flush()
    db_session.add_all([
        CustomClaimORM(
            id=uuid4(),
            organization_id=org.id,
            solution_id=None,
            name="allowed_campus_ids",
            type="list",
            query={"table": "repo_memberships", "select": "campus_id"},
        ),
        CustomClaimORM(
            id=uuid4(),
            organization_id=org.id,
            solution_id=sol.id,
            name="allowed_campus_ids",
            type="list",
            query={"table": "solution_memberships", "select": "campus_id"},
        ),
    ])
    await db_session.flush()

    claims = await preresolve._load_claims(db_session, org.id, sol.id)

    assert claims["allowed_campus_ids"].solution_id == sol.id
    assert claims["allowed_campus_ids"].query.table == "solution_memberships"


@pytest.mark.asyncio
async def test_run_claim_query_unresolved_when_source_table_denies_read(monkeypatch):
    """Regression: claims must NOT bypass the source table's read filter.

    If `compile_read_filter` returns None for the source table (no rule grants
    read to the caller), the claim remains unresolved without touching Document.
    """
    from shared.claims import preresolve
    from src.models.contracts.policies import TablePolicies

    source = SimpleNamespace(id=uuid4(), access=None)

    class _FakeResult:
        def scalar_one_or_none(self):
            return source

        def scalars(self):
            raise AssertionError(
                "Document scan must not happen when source table denies read"
            )

    class _FakeDB:
        async def execute(self, _stmt):
            return _FakeResult()

    # Source table has no read-granting policies → compile_read_filter is None.
    async def _fake_load_source_policies(_s, _db):
        return TablePolicies()

    monkeypatch.setattr(preresolve, "_load_source_policies", _fake_load_source_policies)

    claim = _claim("locked")
    rows = await preresolve._run_claim_query(
        claim,
        claims={},
        user=SimpleNamespace(claims={}),
        db=_FakeDB(),  # type: ignore[arg-type]
        resolving=set(),
    )
    assert rows is None


@pytest.mark.asyncio
async def test_missing_source_and_failed_dependency_remain_unresolved(monkeypatch):
    from shared.claims import preresolve
    from src.models.contracts.policies import Expr

    async def missing_source(*args):
        return None

    monkeypatch.setattr(preresolve, "_resolve_claim_source_table", missing_source)
    user = SimpleNamespace(claims={})
    claim = _claim("missing_source")
    await preresolve._resolve_claim(claim, {claim.name: claim}, user, None, set())
    assert claim.name not in user.claims

    dependent = _claim("dependent")
    dependent.query.where = Expr({"not": {"in": [{"row": "campus_id"}, {"claims": "missing_source"}]}})
    await preresolve._resolve_claim(dependent, {claim.name: claim, dependent.name: dependent}, user, None, set())
    assert dependent.name not in user.claims


@pytest.mark.asyncio
async def test_successful_empty_query_is_cached(monkeypatch):
    from shared.claims import preresolve

    async def empty_query(*args):
        return []

    monkeypatch.setattr(preresolve, "_run_claim_query", empty_query)
    user = SimpleNamespace(claims={})
    claim = _claim("empty")
    await preresolve._resolve_claim(claim, {claim.name: claim}, user, None, set())
    assert user.claims == {"empty": []}


@pytest.mark.asyncio
async def test_preresolve_loads_home_organization_facts_only_when_referenced():
    """The policy facts come from the durable caller home organization once."""
    from shared.claims import preresolve

    created_at = datetime(2026, 12, 24, 15, 4, 5, tzinfo=timezone.utc)
    organization = SimpleNamespace(created_at=created_at, is_active=False)

    class _Result:
        def scalar_one_or_none(self):
            return organization

    class _DB:
        calls = 0

        async def execute(self, _statement):
            self.calls += 1
            return _Result()

    db = _DB()
    user = SimpleNamespace(organization_id=uuid4())
    policies = TablePolicies.model_validate({"policies": [{
        "name": "home_org_facts",
        "actions": ["read"],
        "when": {"and": [
            {"user": "organization_created_at"},
            {"user": "organization_is_active"},
        ]},
    }]})

    await preresolve.preresolve_for_policies(user, policies, db, uuid4())
    await preresolve.preresolve_for_policies(user, policies, db, uuid4())

    assert user.organization_created_at == "2026-12-24T15:04:05+00:00"
    assert user.organization_is_active is False
    assert db.calls == 1


@pytest.mark.asyncio
async def test_preresolve_does_not_query_home_organization_without_fact_reference():
    """Existing policy checks retain their query count when facts are unused."""
    from shared.claims import preresolve

    class _DB:
        async def execute(self, _statement):
            raise AssertionError("home organization must not be queried")

    user = SimpleNamespace(organization_id=uuid4())
    policies = TablePolicies.model_validate({"policies": [{
        "name": "ordinary_user_fact",
        "actions": ["read"],
        "when": {"user": "email"},
    }]})

    await preresolve.preresolve_for_policies(user, policies, _DB(), uuid4())


@pytest.mark.asyncio
async def test_preresolve_loads_home_organization_facts_for_claim_filters(monkeypatch):
    """Claim WHERE filters receive the same trusted facts as table policies."""
    from shared.claims import preresolve

    class _Result:
        def scalar_one_or_none(self):
            return SimpleNamespace(
                created_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
                is_active=True,
            )

    class _DB:
        async def execute(self, _statement):
            return _Result()

    claim = SimpleNamespace(
        name="active_home_org",
        type="list",
        query=SimpleNamespace(select="id", where={"user": "organization_is_active"}),
    )

    async def fake_load(_db, _org_id, _solution_id=None):
        return {claim.name: claim}

    async def fake_query(_claim, _claims, claim_user, _db, _resolving):
        assert claim_user.organization_is_active is True
        assert claim_user.organization_created_at == "2026-01-02T03:04:05+00:00"
        return []

    monkeypatch.setattr(preresolve, "_load_claims", fake_load)
    monkeypatch.setattr(preresolve, "_run_claim_query", fake_query)
    user = SimpleNamespace(organization_id=uuid4())
    policies = TablePolicies.model_validate({"policies": [{
        "name": "claim_filter",
        "actions": ["read"],
        "when": {"in": [{"row": "id"}, {"claims": claim.name}]},
    }]})

    await preresolve.preresolve_for_policies(user, policies, _DB(), uuid4())

    assert user.claims == {claim.name: []}


@pytest.mark.asyncio
async def test_preresolve_missing_home_organization_facts_fail_closed():
    """A deleted caller home exposes null facts rather than raising."""
    from shared.claims import preresolve

    class _Result:
        def scalar_one_or_none(self):
            return None

    class _DB:
        calls = 0

        async def execute(self, _statement):
            self.calls += 1
            return _Result()

    db = _DB()
    user = SimpleNamespace(organization_id=uuid4())
    policies = TablePolicies.model_validate({"policies": [{
        "name": "missing_home_org_facts",
        "actions": ["read"],
        "when": {"and": [
            {"user": "organization_created_at"},
            {"user": "organization_is_active"},
        ]},
    }]})

    await preresolve.preresolve_for_policies(user, policies, db, uuid4())

    assert user.organization_created_at is None
    assert user.organization_is_active is None
    assert db.calls == 1


@pytest.mark.asyncio
async def test_preresolve_without_home_organization_exposes_null_facts_without_query():
    """A system caller has no durable home to fetch, so policy facts are null."""
    from shared.claims import preresolve

    class _DB:
        async def execute(self, _statement):
            raise AssertionError("a caller without a home organization has no lookup")

    user = SimpleNamespace(organization_id=None)
    policies = TablePolicies.model_validate({"policies": [{
        "name": "system_home_org_facts",
        "actions": ["read"],
        "when": {"user": "organization_is_active"},
    }]})

    await preresolve.preresolve_for_policies(user, policies, _DB(), uuid4())

    assert user.organization_created_at is None
    assert user.organization_is_active is None
