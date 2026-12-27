"""Every read of the entries a workflow names spells the indexed expression
(``details ->> 'workflow_id'`` with a literal key) and the length predicate of
ix_audit_logs_workflow_timeline, which a partial index needs the query to state."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects import postgresql

NAMED = "(audit_logs.details ->> 'workflow_id') = "
CANONICAL = "length((audit_logs.details ->> 'workflow_id')) = 36"
_FILTERS = dict.fromkeys(
    ("action_prefix", "action_exact", "resource_type", "outcome", "user_id", "execution_id", "organization_id",
     "start_date", "end_date", "search", "organizations"),
)


def _sql(clause) -> str:
    return str(clause.compile(dialect=postgresql.dialect()))


def _index(name: str):
    from src.models.orm.audit import AuditLog

    [index] = [index for index in AuditLog.__table__.indexes if index.name == name]
    return [_sql(expression) for expression in index.expressions], _sql(index.dialect_options["postgresql"]["where"])


def test_audit_workflow_indexes() -> None:
    from src.models.orm.audit import AuditLog

    assert _index("ix_audit_logs_workflow_timeline") == (
        ["(details ->> 'workflow_id')", "audit_logs.created_at", "audit_logs.id"],
        "length(details ->> 'workflow_id') = 36",
    )
    assert _index("ix_audit_logs_access_check_unnamed") == (
        ["audit_logs.created_at", "audit_logs.id"],
        "action = 'access.check' AND (details ->> 'workflow_id') IS NULL",
    )
    assert "ix_audit_logs_access_check_workflow" not in {index.name for index in AuditLog.__table__.indexes}


def test_a_canonical_workflow_id_states_the_index_predicate() -> None:
    from src.models.orm.audit import named_workflow_id, names_workflow

    assert _sql(named_workflow_id()) == "audit_logs.details ->> 'workflow_id'"
    canonical = _sql(names_workflow(str(uuid4())))
    assert NAMED in canonical and CANONICAL in canonical
    # Any other value cannot be in the index, so it is matched as written.
    assert CANONICAL not in _sql(names_workflow("not-a-uuid"))


def test_the_event_log_and_aggregate_drill_down_use_the_index_predicate() -> None:
    from shared.audit_aggregation import AggregateSelector
    from src.models.orm.audit import AuditLog
    from src.repositories.audit_logs import _filtered

    filtered = _sql(_filtered(select(AuditLog.id), **_FILTERS, workflow_id=uuid4()))
    assert NAMED in filtered and CANONICAL in filtered

    def drill_down(workflow_id: str | None) -> str:
        selector = AggregateSelector(
            interval="1h", window_start=datetime(2026, 12, 18, tzinfo=UTC), workflow_id=workflow_id,
            resource_type=None, organization_id=None, operation_id=None, user_id=None, outcome="success",
        )
        filters = {**_FILTERS, "action_exact": "access.check"}
        return _sql(_filtered(select(AuditLog.id), **filters, workflow_id=None, aggregate_selector=selector))

    named = drill_down(str(uuid4()))
    assert NAMED in named and CANONICAL in named
    assert "(audit_logs.details ->> 'workflow_id') IS NULL" in drill_down(None)


async def test_access_check_readers_use_the_index_predicate() -> None:
    from shared.workflow_conversion_access import recorded_permission_requirements
    from src.services.audit_access_rollups import _RECORDED_ACCESS

    assert "AND length(details->>'workflow_id') = 36" in _RECORDED_ACCESS.text

    class Rows:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

        async def close(self) -> None:
            pass

    class Session:
        statement = None

        async def stream_scalars(self, statement, **_):
            Session.statement = statement
            return Rows()

    assert await recorded_permission_requirements(Session(), uuid4(), window_days=30) == []  # type: ignore[arg-type]
    conversion = _sql(Session.statement)
    assert NAMED in conversion and CANONICAL in conversion
