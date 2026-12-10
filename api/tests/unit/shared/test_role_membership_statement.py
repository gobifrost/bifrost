"""The role-membership statement is built once and takes the user as a parameter."""

from sqlalchemy.dialects import postgresql

from shared import role_membership


def test_the_membership_statement_is_shared_and_parameterized_by_user() -> None:
    statement = role_membership._memberships_statement()
    assert role_membership._memberships_statement() is statement

    compiled = statement.compile(dialect=postgresql.dialect(paramstyle="named"))
    # The CTE seed and the direct-role query share the one user parameter.
    assert set(compiled.params) == {"user_id"}
    assert str(compiled).count(":user_id") == 2
