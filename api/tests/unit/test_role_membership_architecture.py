"""Access consumers use the shared resolver instead of reading role facts directly."""

import ast
from pathlib import Path

import pytest

_API_ROOT = Path(__file__).resolve().parents[2]
_ROLE_FACTS = {"RoleInclusion", "RolePermission", "UserRole"}


@pytest.mark.parametrize(
    "source",
    [
        "shared/resource_access.py",
        "shared/table_documents.py",
        "shared/table_document_writes.py",
        "src/repositories/org_scoped.py",
        "src/repositories/workflows.py",
        "src/routers/agents.py",
        "src/routers/solutions.py",
        "src/routers/websocket.py",
        "src/services/access_check_policies.py",
        "src/services/authorization/context.py",
        "src/services/authorization/enforce.py",
        "src/services/authorization/tokens.py",
        "src/services/file_policy_service.py",
        "src/services/mcp_server/auth.py",
        "src/services/recommended_access.py",
    ],
)
def test_access_consumers_do_not_import_role_fact_tables(source: str) -> None:
    tree = ast.parse((_API_ROOT / source).read_text())
    imports = {
        alias.name
        for statement in ast.walk(tree)
        if isinstance(statement, ast.ImportFrom)
        for alias in statement.names
    }
    assert not imports & _ROLE_FACTS, f"{source} should use shared.role_membership"
