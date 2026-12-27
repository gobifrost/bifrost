"""Nested role management and live authorization use the same role graph."""

import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import delete

from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID
from shared.policies.probe import evaluate_action
from shared.role_membership import effective_role_holders, load_role_memberships, lock_role_graph
from src.core.principal import UserPrincipal
from src.models.contracts.policies import FilePolicies, TablePolicies
from src.models.orm.organizations import Organization
from src.models.orm.users import Role, RoleInclusion, RolePermission, User, UserRole, UserRoleBoundary
from src.services.access_check_policies import policy_principal_at_target
from src.services.authorization.context import Boundary, BoundaryKind, build_authorization_context
from src.services.file_policy_service import FilePolicyEvalCache, FilePolicyService
from src.services import role_inclusions
from tests.helpers.authorization import admin_caller


@pytest.mark.e2e
def test_inclusions_are_idempotent_and_prevent_cycles(e2e_client, platform_admin, org1_user):
    admin = platform_admin.headers
    roles = []
    try:
        for name in ("Lead", "Triage", "Viewer"):
            response = e2e_client.post(
                "/api/roles", headers=admin, json={"name": f"{name}-{uuid4().hex[:8]}"}
            )
            assert response.status_code == 201, response.text
            roles.append(response.json()["id"])
        lead, triage, viewer = roles
        refused = e2e_client.put(f"/api/roles/{lead}/inclusions/{triage}", headers=org1_user.headers)
        assert refused.status_code == 403
        for parent, child in ((lead, triage), (triage, viewer), (lead, triage)):
            response = e2e_client.put(f"/api/roles/{parent}/inclusions/{child}", headers=admin)
            assert response.status_code == 204, response.text
        cycle = e2e_client.put(f"/api/roles/{viewer}/inclusions/{lead}", headers=admin)
        assert cycle.status_code == 409
        builtin = e2e_client.put(f"/api/roles/{lead}/inclusions/{PLATFORM_ADMIN_ROLE_ID}", headers=admin)
        assert builtin.status_code == 409
        delete_included = e2e_client.delete(f"/api/roles/{triage}", headers=admin)
        assert delete_included.status_code == 409

        response = e2e_client.get(f"/api/roles/{lead}/inclusions", headers=admin)
        assert response.status_code == 200, response.text
        assert [role["id"] for role in response.json()["includes"]] == [triage]
        assert {role["id"] for role in response.json()["effective_roles"]} == {triage, viewer}
        redundant_edge = f"/api/roles/{lead}/inclusions/{viewer}"
        added = e2e_client.put(redundant_edge, headers=admin)
        assert added.status_code == 204
        response = e2e_client.get("/api/roles", headers=admin)
        assert response.status_code == 200, response.text
        counts = {role["id"]: role["included_role_count"] for role in response.json()}
        assert {role_id: counts[role_id] for role_id in roles} == {lead: 2, triage: 1, viewer: 0}
        removed = e2e_client.delete(redundant_edge, headers=admin)
        assert removed.status_code == 204
        response = e2e_client.get(f"/api/roles/{viewer}/inclusions", headers=admin)
        assert response.status_code == 200, response.text
        assert [role["id"] for role in response.json()["included_by"]] == [triage]
        viewer_name = e2e_client.get(f"/api/roles/{viewer}", headers=admin).json()["name"]
        assigned = e2e_client.post(
            f"/api/roles/{lead}/users", headers=admin, json={"user_ids": [str(org1_user.user_id)]}
        )
        assert assigned.status_code == 204
        profile = e2e_client.get("/auth/me", headers=org1_user.headers)
        assert profile.status_code == 200, profile.text
        assert viewer_name in profile.json()["roles"]

        for _ in range(2):
            removed = e2e_client.delete(f"/api/roles/{lead}/inclusions/{triage}", headers=admin)
            assert removed.status_code == 204
        response = e2e_client.get(f"/api/roles/{lead}/inclusions", headers=admin)
        assert response.json()["effective_roles"] == []
        profile = e2e_client.get("/auth/me", headers=org1_user.headers)
        assert profile.status_code == 200, profile.text
        assert viewer_name not in profile.json()["roles"]
    finally:
        if len(roles) == 3:
            for parent, child in ((roles[0], roles[1]), (roles[1], roles[2]), (roles[0], roles[2])):
                e2e_client.delete(f"/api/roles/{parent}/inclusions/{child}", headers=admin)
        for role_id in roles:
            e2e_client.delete(f"/api/roles/{role_id}", headers=admin)


@pytest.mark.asyncio
async def test_runtime_authority_and_policy_membership_follow_the_same_graph(db_session):
    db = db_session
    acme = Organization(name=f"Acme-{uuid4().hex}", created_by="test")
    other = Organization(name=f"Other-{uuid4().hex}", created_by="test")
    lead, triage, viewer, base, base_include = [
        Role(name=f"{name}-{uuid4().hex}", created_by="test")
        for name in ("Lead", "Triage", "Viewer", "Base", "Base Include")
    ]
    db.add_all([acme, other, lead, triage, viewer, base, base_include])
    await db.flush()
    user = User(email=f"{uuid4()}@example.test", organization_id=other.id, base_role_id=base.id)
    db.add(user)
    await db.flush()
    db.add_all([
        RoleInclusion(role_id=lead.id, included_role_id=triage.id),
        RoleInclusion(role_id=triage.id, included_role_id=viewer.id),
        RoleInclusion(role_id=base.id, included_role_id=base_include.id),
        RolePermission(role_id=viewer.id, permission="workflows.read"),
        RolePermission(role_id=base_include.id, permission="apps.read"),
        UserRole(user_id=user.id, role_id=lead.id, assigned_by="test"),
    ])
    await db.flush()
    assert viewer.id in (await load_role_memberships(db, user.id)).identities
    assert (await effective_role_holders(db, [viewer.id]))[viewer.id] == {user.id}
    db.add(UserRoleBoundary(
        user_id=user.id, role_id=lead.id, kind="organization", organization_id=acme.id,
    ))
    await db.flush()

    context = await build_authorization_context(db, user.id)
    assert ("apps.read", Boundary(BoundaryKind.ORGANIZATION, other.id)) in context.effective_grants
    assert ("workflows.read", Boundary(BoundaryKind.ORGANIZATION, acme.id)) in context.effective_grants
    assert ("workflows.read", Boundary(BoundaryKind.ORGANIZATION, other.id)) not in context.effective_grants
    assert ("workflows.read", Boundary(BoundaryKind.PLATFORM)) not in context.effective_grants
    memberships = await load_role_memberships(db, user.id)
    assert set(memberships.identities) == {lead.id, triage.id, viewer.id}

    assert (await effective_role_holders(db, [viewer.id]))[viewer.id] == {user.id}

    principal = UserPrincipal(user_id=user.id, email=user.email, organization_id=other.id)
    rule = {"name": "Viewer", "actions": ["read"], "when": {"call": "has_role", "args": [str(viewer.id)]}}
    table_policies = TablePolicies.model_validate({"policies": [rule]})
    negative_rule = {**rule, "when": {"not": rule["when"]}}
    negative_table_policies = TablePolicies.model_validate({"policies": [negative_rule]})
    file_service = FilePolicyService(db)
    prefix = f"tickets-{uuid4().hex}"
    await file_service.upsert_policy(
        organization_id=None, location="docs", path=prefix,
        policies=FilePolicies.model_validate({"policies": [rule]}), seed_admin_bypass=False,
    )
    file_cache = FilePolicyEvalCache()
    for organization_id, allowed in ((acme.id, True), (other.id, True), (None, True)):
        table_user = await policy_principal_at_target(db, principal, organization_id)
        assert evaluate_action("read", table_policies, {}, table_user) is allowed
        assert evaluate_action("read", negative_table_policies, {}, table_user) is not allowed
        decision = await file_service.evaluate(
            "read", organization_id=organization_id, location="docs",
            path=f"{prefix}/report.txt", user=principal, cache=file_cache,
        )
        assert decision.allowed is allowed

    db.add_all([
        UserRoleBoundary(user_id=user.id, role_id=lead.id, kind="managed_organizations"),
        UserRoleBoundary(user_id=user.id, role_id=lead.id, kind="platform"),
    ])
    await db.flush()
    memberships = await load_role_memberships(db, user.id)
    assert viewer.id in memberships.identities

    edge = await db.get(RoleInclusion, (triage.id, viewer.id))
    assert edge is not None
    await db.delete(edge)
    await db.flush()
    assert "workflows.read" not in (await build_authorization_context(db, user.id)).held_permissions
    assert viewer.id not in (await load_role_memberships(db, user.id)).identities
    assert (await effective_role_holders(db, [viewer.id]))[viewer.id] == set()
    table_user = await policy_principal_at_target(db, principal, acme.id)
    assert not evaluate_action("read", table_policies, {}, table_user)
    assert evaluate_action("read", negative_table_policies, {}, table_user)
    assert not await file_service.is_allowed(
        "read", organization_id=acme.id, location="docs", path=f"{prefix}/report.txt", user=principal,
    )


@pytest.mark.asyncio
async def test_concurrent_inclusions_check_for_cycles_after_the_graph_lock(async_session_factory, monkeypatch):
    first_id, second_id = uuid4(), uuid4()
    async with async_session_factory() as setup:
        setup.add_all([
            Role(id=first_id, name=f"First-{first_id}", created_by="test"),
            Role(id=second_id, name=f"Second-{second_id}", created_by="test"),
        ])
        await setup.commit()

    caller = admin_caller()
    try:
        async with async_session_factory() as first, async_session_factory() as second:
            await role_inclusions.change_role_inclusion(
                first, caller, role_id=first_id, included_role_id=second_id, include=True,
            )
            lock_attempted = asyncio.Event()

            async def observe_lock(db, *, exclusive=False):
                if db is second:
                    lock_attempted.set()
                await lock_role_graph(db, exclusive=exclusive)

            monkeypatch.setattr(role_inclusions, "lock_role_graph", observe_lock)
            adding_reverse_edge = asyncio.create_task(role_inclusions.change_role_inclusion(
                second, caller, role_id=second_id, included_role_id=first_id, include=True,
            ))
            await lock_attempted.wait()
            assert not adding_reverse_edge.done()
            await first.commit()
            with pytest.raises(role_inclusions.RoleInclusionError, match="role cycle"):
                await adding_reverse_edge
    finally:
        async with async_session_factory() as cleanup:
            await cleanup.execute(delete(RoleInclusion).where(RoleInclusion.role_id.in_([first_id, second_id])))
            await cleanup.execute(delete(Role).where(Role.id.in_([first_id, second_id])))
            await cleanup.commit()
