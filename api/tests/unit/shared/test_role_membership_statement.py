"""The role statements are built once and take their users and roles as parameters."""

from functools import partial
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.dialects import postgresql

from shared import role_membership
from src.models.orm.organizations import Organization
from src.models.orm.users import Role, RoleInclusion, RolePermission, User, UserRole


def test_the_membership_statement_is_shared_and_parameterized_by_user() -> None:
    statement = role_membership.memberships_statement()
    assert role_membership.memberships_statement() is statement

    compiled = statement.compile(dialect=postgresql.dialect(paramstyle="named"))
    # The CTE seed and the direct-role query share the one user parameter.
    assert set(compiled.params) == {"user_id"}
    assert str(compiled).count(":user_id") == 2


@pytest.mark.parametrize(
    ("build", "parameter"),
    [
        (partial(role_membership._role_closure_statement, reverse=False), "role_ids"),
        (partial(role_membership._role_closure_statement, reverse=True), "role_ids"),
        (role_membership._role_holders_statement, "role_ids"),
        (role_membership._role_permissions_statement, "role_ids"),
        (role_membership._direct_roles_statement, "user_ids"),
    ],
)
def test_role_statements_are_built_once_and_carry_no_ids(build, parameter: str) -> None:
    statement = build()
    assert build() is statement
    assert statement.compile(dialect=postgresql.dialect()).params == {parameter: None}


async def test_a_shared_statement_answers_each_call_from_its_own_ids_and_current_rows(db_session) -> None:
    outer, inner, other = (Role(name=f"statement-{uuid4().hex}", created_by="statement-test") for _ in range(3))
    organization = Organization(name=f"statement-{uuid4().hex}", created_by="statement-test")
    db_session.add_all([outer, inner, other, organization])
    await db_session.flush()
    holder, nobody = (
        User(email=f"{uuid4().hex}@statement.example", name="Statement", organization_id=organization.id)
        for _ in range(2)
    )
    db_session.add_all([holder, nobody])
    await db_session.flush()
    db_session.add_all([
        RoleInclusion(role_id=outer.id, included_role_id=inner.id),
        RolePermission(role_id=inner.id, permission="apps.readbasic"),
        RolePermission(role_id=other.id, permission="forms.readbasic"),
        UserRole(user_id=holder.id, role_id=outer.id, assigned_by="statement-test"),
    ])
    await db_session.flush()

    permissions = role_membership.effective_permissions_by_role
    assert await permissions(db_session, [outer.id]) == {outer.id: frozenset({"apps.readbasic"})}
    assert await permissions(db_session, [other.id, outer.id]) == {
        other.id: frozenset({"forms.readbasic"}), outer.id: frozenset({"apps.readbasic"}),
    }
    assert await role_membership.role_closure(db_session, [outer.id]) == {outer.id: {outer.id, inner.id}}
    assert await role_membership.role_closure(db_session, [inner.id], reverse=True) == {inner.id: {inner.id, outer.id}}
    assert await role_membership.effective_role_holders(db_session, [inner.id, other.id]) == {
        inner.id: {holder.id}, other.id: set(),
    }
    assert await role_membership.direct_roles_by_user(db_session, [holder.id, nobody.id]) == {
        holder.id: [(outer.id, outer.name)], nobody.id: [],
    }

    await db_session.execute(delete(UserRole).where(UserRole.user_id == holder.id))
    await db_session.execute(delete(RoleInclusion).where(RoleInclusion.role_id == outer.id))
    assert await permissions(db_session, [outer.id]) == {outer.id: frozenset()}
    assert await role_membership.direct_roles_by_user(db_session, [holder.id]) == {holder.id: []}
