"""Which workflow executions a caller reads as their own.

A caller's own executions are the ones they acted in (``executed_by``) and the
root runs they started (``started_by_user_id`` with the row as its own root).
A root started with Run As acts as someone else, so its initiator reaches it
through the second clause; its children keep the root's
``root_execution_id`` and are not the initiator's. Reading anything else takes
the ``executions.read.all`` power, decided by each caller. Cancelling a
scheduled execution follows the same rule.

One rule in two shapes: a SQL filter and a row check.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import ColumnElement, and_, or_

from src.models.orm.executions import Execution


def own_executions(user_id: UUID) -> ColumnElement[bool]:
    """Filter a query on ``Execution`` to the caller's own executions."""
    return or_(
        Execution.executed_by == user_id,
        and_(
            Execution.started_by_user_id == user_id,
            Execution.root_execution_id == Execution.id,
        ),
    )


def is_own_execution(
    user_id: UUID | str,
    *,
    execution_id: UUID | str,
    executed_by: UUID | str | None,
    started_by_user_id: UUID | str | None,
    root_execution_id: UUID | str | None,
) -> bool:
    """One execution, judged as ``own_executions`` filters a query."""
    me = str(user_id)
    if executed_by is not None and str(executed_by) == me:
        return True
    return (
        started_by_user_id is not None
        and str(started_by_user_id) == me
        and root_execution_id is not None
        and str(root_execution_id) == str(execution_id)
    )
