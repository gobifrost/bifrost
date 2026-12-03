"""Spike: exercise the existing policy engines with scoped inherited roles."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from shared.file_policies import FilePolicyContext, evaluate_file_action
from shared.policies.probe import compile_read_filter, evaluate_action, is_subscribe_authorized
from shared.policies.subscription import decide_visibility_change
from src.core.principal import UserPrincipal
from src.models.contracts.policies import FilePolicies, TablePolicies
from src.services.file_policy_service import FilePolicyEvalCache, FilePolicyService


async def _policy_principal(
    db: AsyncSession,
    user_id: UUID,
    home_organization_id: UUID,
    target_organization_id: UUID | None,
) -> UserPrincipal:
    roles = (
        await db.execute(
            text("""
                WITH RECURSIVE held(role_id, organization_id) AS (
                    SELECT role_id, organization_id
                    FROM spike_assignments
                    WHERE user_id = :user_id
                    UNION
                    SELECT edges.included_role_id, held.organization_id
                    FROM held
                    JOIN spike_role_inclusions AS edges ON edges.role_id = held.role_id
                )
                SELECT roles.id, roles.name
                FROM held JOIN spike_roles AS roles ON roles.id = held.role_id
                WHERE held.organization_id IS NOT DISTINCT FROM CAST(:target_organization_id AS uuid)
                ORDER BY roles.id
            """),
            {"user_id": user_id, "target_organization_id": target_organization_id},
        )
    ).all()
    return UserPrincipal(
        user_id=user_id,
        email="operator@example.test",
        organization_id=home_organization_id,
        role_ids=[row.id for row in roles],
        role_names=[row.name for row in roles],
    )


@pytest.mark.asyncio
async def test_inheritance_is_target_scoped_and_follows_live_role_edges(db_session):
    db = db_session
    for statement in (
        "CREATE TEMP TABLE spike_roles (id uuid PRIMARY KEY, name text NOT NULL) ON COMMIT DROP",
        """CREATE TEMP TABLE spike_assignments (
            user_id uuid NOT NULL, role_id uuid NOT NULL REFERENCES spike_roles ON DELETE CASCADE,
            organization_id uuid, UNIQUE NULLS NOT DISTINCT (user_id, role_id, organization_id)
        ) ON COMMIT DROP""",
        """CREATE TEMP TABLE spike_role_inclusions (
            role_id uuid REFERENCES spike_roles ON DELETE CASCADE,
            included_role_id uuid REFERENCES spike_roles ON DELETE CASCADE,
            PRIMARY KEY (role_id, included_role_id),
            CHECK (role_id <> included_role_id)
        ) ON COMMIT DROP""",
    ):
        await db.execute(text(statement))

    user_id, acme, other_org, lead, triage, access, other_role = [uuid4() for _ in range(7)]
    await db.execute(
        text("INSERT INTO spike_roles (id, name) VALUES (:id, :name)"),
        [
            {"id": lead, "name": "Lead"},
            {"id": triage, "name": "Triage"},
            {"id": access, "name": "Ticket Access"},
            {"id": other_role, "name": "Other Role"},
        ],
    )
    await db.execute(
        text("INSERT INTO spike_assignments VALUES (:user_id, :role_id, :org)"),
        [
            {"user_id": user_id, "role_id": lead, "org": acme},
            {"user_id": user_id, "role_id": other_role, "org": other_org},
        ],
    )
    await db.execute(
        text("INSERT INTO spike_role_inclusions VALUES (:role_id, :included_role_id)"),
        [
            {"role_id": lead, "included_role_id": access},
            {"role_id": lead, "included_role_id": triage},
            {"role_id": triage, "included_role_id": access},
        ],
    )

    table_policy = TablePolicies.model_validate(
        {"policies": [{
            "name": "Ticket access by name",
            "actions": ["read", "create", "update", "delete"],
            "when": {"call": "has_role", "args": ["Ticket Access"]},
        }]}
    )
    file_policy = FilePolicies.model_validate(
        {"policies": [{
            "name": "Ticket access by ID",
            "actions": ["list", "read", "write", "delete"],
            "when": {"call": "has_role", "args": [str(access)]},
        }]}
    )
    file_service = FilePolicyService(db)
    cache = FilePolicyEvalCache()
    prefix = f"tickets-{uuid4()}"
    await file_service.upsert_policy(
        organization_id=None,
        location="docs",
        path=prefix,
        policies=file_policy,
        seed_admin_bypass=False,
    )

    async def assert_access(
        organization_id: UUID | None, *, table_allowed: bool, file_allowed: bool
    ) -> None:
        principal = await _policy_principal(db, user_id, acme, organization_id)
        assert principal.role_ids.count(access) == int(file_allowed)
        read_filter = compile_read_filter(table_policy, principal)
        assert read_filter is not None
        assert await db.scalar(select(read_filter)) is table_allowed
        assert is_subscribe_authorized(table_policy, principal) is table_allowed
        row = {"id": "ticket"}
        delivery = decide_visibility_change(None, row, table_policy, principal)
        assert delivery == (("insert", row) if table_allowed else None)
        for action in ("read", "create", "update", "delete"):
            assert evaluate_action(action, table_policy, {}, principal) is table_allowed
        for action in ("list", "read", "write", "delete"):
            decision = await file_service.evaluate(
                action,
                organization_id=organization_id,
                location="docs",
                path=f"{prefix}/report.txt",
                user=principal,
                cache=cache,
            )
            assert decision.allowed is file_allowed

    await assert_access(acme, table_allowed=True, file_allowed=True)
    await assert_access(other_org, table_allowed=False, file_allowed=False)
    await assert_access(None, table_allowed=False, file_allowed=False)

    await db.execute(
        text("INSERT INTO spike_assignments VALUES (:user_id, :role_id, NULL)"),
        {"user_id": user_id, "role_id": lead},
    )
    await assert_access(None, table_allowed=True, file_allowed=True)
    await assert_access(other_org, table_allowed=False, file_allowed=False)

    await db.execute(
        text("DELETE FROM spike_role_inclusions WHERE role_id = :lead AND included_role_id = :access"),
        {"lead": lead, "access": access},
    )
    await assert_access(acme, table_allowed=True, file_allowed=True)

    await db.execute(
        text("DELETE FROM spike_role_inclusions WHERE role_id = :triage"),
        {"triage": triage},
    )
    await assert_access(acme, table_allowed=False, file_allowed=False)
    await db.execute(
        text("INSERT INTO spike_role_inclusions VALUES (:triage, :access)"),
        {"triage": triage, "access": access},
    )
    await db.execute(
        text("UPDATE spike_roles SET name = 'New Ticket Access' WHERE id = :id"), {"id": access}
    )
    await assert_access(acme, table_allowed=False, file_allowed=True)

    await db.execute(text("DELETE FROM spike_roles WHERE id = :id"), {"id": access})
    assert await db.scalar(
        text("SELECT count(*) FROM spike_role_inclusions WHERE included_role_id = :id"),
        {"id": access},
    ) == 0
    await assert_access(acme, table_allowed=False, file_allowed=False)


@pytest.mark.asyncio
async def test_negated_role_predicate_can_grant_after_membership_is_removed(db_session):
    organization_id, user_id, excluded_role_id = uuid4(), uuid4(), uuid4()
    rule = {
        "name": "Exclude Ticket Access",
        "actions": ["read"],
        "when": {"not": {"call": "has_role", "args": [str(excluded_role_id)]}},
    }
    table_policy = TablePolicies.model_validate({"policies": [rule]})
    file_policy = FilePolicies.model_validate({"policies": [rule]})
    file_context = FilePolicyContext(location="files", path="tickets/report.txt")
    for held_role_ids, allowed in (([excluded_role_id], False), ([], True)):
        principal = UserPrincipal(
            user_id=user_id,
            email="operator@example.test",
            organization_id=organization_id,
            role_ids=held_role_ids,
        )
        read_filter = compile_read_filter(table_policy, principal)
        assert read_filter is not None
        assert await db_session.scalar(select(read_filter)) is allowed
        assert evaluate_file_action("read", file_policy, file_context, principal) is allowed
