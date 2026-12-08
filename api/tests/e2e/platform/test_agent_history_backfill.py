"""Legacy run evidence remains readable when native call IDs cannot be reconstructed."""

from datetime import datetime, timezone
from pathlib import Path
from runpy import run_path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from src.models.orm import AgentRun, AgentRunStep
from src.models.orm.agents import ConversationToolInvocation

pytestmark = pytest.mark.e2e


async def test_reconciliation_pairs_only_unambiguous_legacy_steps(db_session):
    run_id = uuid4()
    db_session.add(AgentRun(
        id=run_id, trigger_type="event", status="completed", completed_at=datetime.now(timezone.utc),
    ))
    await db_session.flush()
    evidence = [
        ("llm_response", {}),
        ("tool_call", {"tool_name": "parallel", "arguments": {"index": 1}}),
        ("tool_call", {"tool_name": "parallel", "arguments": {"index": 2}}),
        ("tool_result", {"tool_name": "parallel", "result": "finished second"}),
        ("tool_result", {"tool_name": "parallel", "result": "finished first"}),
        ("tool_call", {"tool_name": "unique", "arguments": {}}),
        ("tool_error", {"tool_name": "unique", "error": "failed"}),
    ]
    ids = [uuid4() for _ in evidence]
    db_session.add_all([
        AgentRunStep(id=anchor, run_id=run_id, step_number=index, type=kind, content=content)
        for index, (anchor, (kind, content)) in enumerate(zip(ids, evidence, strict=True), 1)
    ])
    await db_session.flush()
    migration = Path(__file__).parents[3] / "alembic/versions/20261211_agent_history_cutover.py"
    backfill = run_path(str(migration))["_backfill_invocation_history"]

    def reconcile(session):
        with Operations.context(MigrationContext.configure(session.connection())):
            backfill()

    for _ in range(2):
        await db_session.run_sync(reconcile)

    steps = (await db_session.scalars(select(AgentRunStep).where(
        AgentRunStep.run_id == run_id,
    ).order_by(AgentRunStep.step_number))).all()
    assert [step.id for step in steps] == ids
    assert [step.invocation_id for step in steps] == [
        None, ids[1], ids[2], None, None, ids[5], ids[5],
    ]
    assert [step.projected_content for step in steps] == [content for _, content in evidence]
    invocations = (await db_session.scalars(select(ConversationToolInvocation).where(
        ConversationToolInvocation.run_id == run_id,
    ))).all()
    assert len(invocations) == 3 and all(row.call_id is None for row in invocations)
