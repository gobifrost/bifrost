"""Solution entity access details use the entity's persisted target scope."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from src.models.orm.workflow_roles import WorkflowRole
from src.routers import solutions


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def scalars(self):
        return SimpleNamespace(all=lambda: self._rows)


class _Db:
    def __init__(self, results):
        self.results = list(results)

    async def execute(self, statement):
        assert self.results, statement
        return self.results.pop(0)


async def test_access_details_include_target_scoped_inherited_holders(monkeypatch) -> None:
    entity_a, entity_b = uuid4(), uuid4()
    org_a, org_b = uuid4(), uuid4()
    admin_role, reader_role = uuid4(), uuid4()
    direct_holder, inherited_holder, other_holder = uuid4(), uuid4(), uuid4()
    users = [
        SimpleNamespace(id=direct_holder, name="Direct", email="zara@example.test"),
        SimpleNamespace(id=inherited_holder, name="Inherited", email="alice@example.test"),
        SimpleNamespace(id=other_holder, name="Other", email="bob@example.test"),
    ]
    db = _Db([
        _Result([
            (entity_a, admin_role, "Admin"),
            (entity_b, reader_role, "Reader"),
        ]),
        _Result(users),
    ])
    ctx = SimpleNamespace(db=db)
    calls: list[tuple[set, object]] = []

    async def holders(_db, role_ids, organization_id):
        calls.append((set(role_ids), organization_id))
        if organization_id == org_a:
            return {admin_role: {direct_holder, inherited_holder}}
        return {reader_role: {other_holder}}

    monkeypatch.setattr(solutions, "effective_role_holders", holders)

    details = await solutions._access_details_by_entity(
        ctx,
        WorkflowRole,
        "workflow_id",
        [entity_a, entity_b],
        {entity_a: org_a, entity_b: org_b},
    )

    assert calls == [({admin_role}, org_a), ({reader_role}, org_b)]
    assert details[entity_a][0:2] == ([admin_role], ["Admin"])
    assert [user.id for user in details[entity_a][2]] == [inherited_holder, direct_holder]
    assert details[entity_b][0:2] == ([reader_role], ["Reader"])
    assert [user.id for user in details[entity_b][2]] == [other_holder]
