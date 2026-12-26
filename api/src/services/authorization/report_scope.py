"""Authorization scope parsing shared by organization-backed reports."""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import ColumnElement, case, func

from src.models.orm.metrics import ExecutionMetricsDaily
from src.services.authorization.enforce import Caller, operation_reach, org_target, require_operation
from src.services.authorization.evaluator import GLOBAL
from src.services.authorization.reach import OrgReach


def report_scope(caller: Caller, operation: str, requested_scope: str | UUID | None) -> OrgReach:
    """Return the caller's permitted report rows for an optional scope.

    An omitted scope is a collection read and keeps the operation's original-user
    reach. A specific organization and Global are actual targets, so each gets
    an operation decision before the report queries its aggregates.
    """
    reach = operation_reach(caller, operation)
    if requested_scope is None:
        return reach
    if requested_scope == "global":
        require_operation(caller, operation, GLOBAL)
        return OrgReach(include_global=True)
    try:
        organization_id = requested_scope if isinstance(requested_scope, UUID) else UUID(requested_scope)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid scope value: {requested_scope}",
        ) from exc
    require_operation(caller, operation, org_target(organization_id))
    return OrgReach(organization_ids=frozenset({organization_id}))


def daily_metrics_filter(reach: OrgReach) -> ColumnElement[bool] | None:
    """Rows of ``ExecutionMetricsDaily`` to read for ``daily_metrics_sum``.

    A run in an organization is counted twice in that table: in its
    organization's row and in the row without an organization, which holds the
    whole platform's day.
    """
    organization_id = ExecutionMetricsDaily.organization_id
    if reach.everything:
        return organization_id.is_(None)
    if reach.include_global:
        return None
    return reach.where(organization_id)


def daily_metrics_sum(reach: OrgReach, metric: ColumnElement) -> ColumnElement:
    """Sum a daily metric over the runs ``reach`` covers, counting each once.

    Runs outside every organization have no row of their own. They are the
    platform's row less every organization's, so a reach that includes them
    takes the platform's row and subtracts the organizations it leaves out.
    """
    if reach.everything or not reach.include_global:
        return func.sum(metric)
    organization_id = ExecutionMetricsDaily.organization_id
    return func.sum(
        case(
            (organization_id.is_(None), metric),
            (reach.where(organization_id), 0),
            else_=-metric,
        )
    )
