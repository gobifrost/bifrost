"""The consolidation builds its replacement before dropping, and both
directions use concurrent DDL with lock and statement timeouts."""

from __future__ import annotations

import importlib.util
from pathlib import Path

MIGRATION = Path(__file__).resolve().parents[2] / "alembic" / "versions" / "20270105_audit_workflow_index.py"


class _Op:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def get_context(self):
        return self

    def autocommit_block(self):
        return self

    def __enter__(self):
        self.statements.append("<autocommit>")

    def __exit__(self, *_):
        self.statements.append("</autocommit>")
        return False

    def execute(self, sql: str) -> None:
        self.statements.append(sql)


def _run(direction: str) -> list[str]:
    spec = importlib.util.spec_from_file_location("audit_workflow_index", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    recording = _Op()
    module.op = recording
    getattr(module, direction)()
    return recording.statements


def _ddl(statements: list[str]) -> list[str]:
    blocks = [statements[:8], statements[8:]]
    ddl = []
    for block in blocks:
        assert block[0] == "<autocommit>" and block[-1] == "</autocommit>"
        assert block[1:3] == ["SET lock_timeout = '5s'", "SET statement_timeout = '30min'"]
        assert block[-3:-1] == ["RESET statement_timeout", "RESET lock_timeout"]
        ddl.extend(block[3:-3])
    return ddl


def test_upgrade_builds_the_unnamed_index_before_dropping_the_access_check_index() -> None:
    create, validate, drop = _ddl(_run("upgrade"))
    assert create.startswith(
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_audit_logs_access_check_unnamed ON audit_logs (created_at, id)"
    )
    assert create.endswith("WHERE action = 'access.check' AND (details ->> 'workflow_id') IS NULL")
    assert "to_regclass('ix_audit_logs_access_check_unnamed')" in validate and "AND indisvalid" in validate
    assert drop == "DROP INDEX CONCURRENTLY IF EXISTS ix_audit_logs_access_check_workflow"


def test_downgrade_restores_the_access_check_index_before_dropping_the_unnamed_index() -> None:
    create, validate, drop = _ddl(_run("downgrade"))
    assert create == (
        "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_audit_logs_access_check_workflow "
        "ON audit_logs ((details ->> 'workflow_id'), created_at) WHERE action = 'access.check'"
    )
    assert "to_regclass('ix_audit_logs_access_check_workflow')" in validate and "AND indisvalid" in validate
    assert drop == "DROP INDEX CONCURRENTLY IF EXISTS ix_audit_logs_access_check_unnamed"
