"""ORM contracts for durable agent history and specialist state."""

from typing import cast

from sqlalchemy import Table, UniqueConstraint

from src.models.orm import AgentRunStep, ConversationToolInvocation, SpecialistThread


def test_invocation_evidence_and_specialist_authority_survive_run_pruning() -> None:
    """The durable rows separate restricted audit data from viewer projections."""
    invocation_table = cast(Table, ConversationToolInvocation.__table__)
    invocation_columns = invocation_table.c
    assert {
        "id", "run_id", "call_id", "occurrence", "message_id", "model_message_id",
        "parent_id", "audit", "viewer",
    } <= set(invocation_columns.keys())
    assert next(iter(invocation_columns.run_id.foreign_keys)).ondelete == "SET NULL"
    assert any(
        isinstance(constraint, UniqueConstraint)
        and tuple(constraint.columns.keys()) == ("run_id", "call_id", "occurrence")
        for constraint in invocation_table.constraints
    )

    step_columns = cast(Table, AgentRunStep.__table__).c
    assert "invocation_id" in step_columns
    assert next(iter(step_columns.invocation_id.foreign_keys)).ondelete == "CASCADE"

    thread_columns = cast(Table, SpecialistThread.__table__).c
    assert {
        "conversation_id", "parent_conversation_id", "parent_run_id", "author_user_id",
        "resume_user_id", "status", "authority", "checkpoint", "pending_tool_call_id",
        "pending_question", "pending_question_message_id", "finding_message_id", "receipt_message_id",
    } <= set(thread_columns.keys())
    assert next(iter(thread_columns.parent_run_id.foreign_keys)).ondelete == "SET NULL"
    assert next(iter(thread_columns.author_user_id.foreign_keys)).ondelete == "RESTRICT"


def test_invocation_step_projection_does_not_read_viewer_or_audit_result_as_a_call() -> None:
    invocation = ConversationToolInvocation(
        audit={
            "tool_name": "restricted_tool",
            "arguments": {"internal": True},
            "provenance": {"source": "run"},
            "result_step": {"result": "projected"},
        },
        call_id="native-call",
    )

    assert invocation.call_step_content() == {
        "tool_name": "restricted_tool",
        "arguments": {"internal": True},
        "tool_call_id": "native-call",
        "source": "run",
    }
    assert AgentRunStep(type="tool_call", invocation=invocation).projected_content == invocation.call_step_content()
    assert AgentRunStep(type="tool_result", invocation=invocation).projected_content == {"result": "projected"}
