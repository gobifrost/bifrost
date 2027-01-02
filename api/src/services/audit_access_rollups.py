"""Exact, rebuildable hourly summaries of the audit evidence used by Recommended Access."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.orm.audit import AuditAccessRollupHour

# Read the published hours and the gaps in one MVCC snapshot. Coalescing the
# gaps also lets an empty projection use one bounded scan of the workflow index.
# OFFSET 0 keeps the lateral scan parameterized by both bounds of each gap.
_RECORDED_ACCESS = text("""
    WITH cached_hours AS MATERIALIZED (
        SELECT hour_start
        FROM audit_access_rollup_hours
        WHERE hour_start >= :since
    ), summaries AS MATERIALIZED (
        SELECT actions, execution_ids
        FROM cached_hours JOIN audit_access_rollups USING (hour_start)
        WHERE workflow_id = :workflow_id
    ), gaps AS (
        SELECT CAST(:since AS timestamptz) AS start_at,
               coalesce(min(hour_start), 'infinity') AS end_at
        FROM cached_hours
        UNION ALL
        SELECT hour_start + interval '1 hour',
               lead(hour_start, 1, 'infinity') OVER (ORDER BY hour_start)
        FROM cached_hours
    ), raw AS MATERIALIZED (
        SELECT event.execution_id, event.decision
        FROM (SELECT * FROM gaps WHERE start_at < end_at) gap
        CROSS JOIN LATERAL (
            SELECT execution_id, jsonb_build_array(
                resource_type, details['inputs']->>'target',
                details['inputs']['missing'], details['inputs']['missing'] IS NULL
            ) AS decision
            FROM audit_logs
            WHERE action = 'access.check' AND details->>'workflow_id' = :workflow_id
              -- Implied by the equality; lets ix_audit_logs_workflow_timeline serve the scan.
              AND length(details->>'workflow_id') = 36
              AND created_at >= gap.start_at
              -- The upper bound is inclusive so the final gap also includes infinity.
              AND created_at <= gap.end_at - interval '1 microsecond'
            OFFSET 0
        ) event
    ), decisions AS (
        SELECT decision FROM raw
        UNION
        SELECT decision FROM summaries CROSS JOIN LATERAL jsonb_array_elements(actions) expanded(decision)
    ), runs AS (
        SELECT execution_id FROM raw WHERE execution_id IS NOT NULL
        UNION
        SELECT execution_id FROM summaries CROSS JOIN LATERAL unnest(execution_ids) expanded(execution_id)
    )
    SELECT (SELECT jsonb_agg(decision) FROM decisions), (SELECT count(*) FROM runs)
""")

_FIND_HOURS = text("""
    SELECT hour_start
    FROM generate_series(
        (
            SELECT date_bin('1 hour', min(created_at), TIMESTAMPTZ '1970-01-01 00:00Z')
            FROM audit_logs
            WHERE action = 'access.check'
              AND created_at >= CAST(:first_hour AS timestamptz)
              AND created_at < CAST(:last_hour AS timestamptz) + interval '1 hour'
        ),
        CAST(:last_hour AS timestamptz),
        interval '1 hour'
    ) hours(hour_start)
    WHERE NOT EXISTS (
        SELECT 1 FROM audit_access_rollup_hours covered WHERE covered.hour_start = hours.hour_start
    )
    ORDER BY hour_start DESC
    LIMIT :limit
""")

# Read the hour by time before filtering on the workflow. Stating the length
# predicate beside the scan lets the planner pick ix_audit_logs_workflow_timeline,
# which leads with the workflow and so is read from end to end for one hour.
# OFFSET 0 keeps the two apart.
_BUILD_HOUR = text("""
    INSERT INTO audit_access_rollups (hour_start, workflow_id, actions, execution_ids)
    SELECT CAST(:hour_start AS timestamptz), details->>'workflow_id',
           jsonb_agg(DISTINCT jsonb_build_array(
               resource_type, details['inputs']->>'target',
               details['inputs']['missing'], details['inputs']['missing'] IS NULL
           )),
           coalesce(array_agg(DISTINCT execution_id) FILTER (WHERE execution_id IS NOT NULL), '{}')
    FROM (
        SELECT resource_type, execution_id, details
        FROM audit_logs
        WHERE action = 'access.check'
          AND created_at >= CAST(:hour_start AS timestamptz)
          AND created_at < CAST(:hour_start AS timestamptz) + interval '1 hour'
        OFFSET 0
    ) hour
    WHERE length(details->>'workflow_id') = 36
    GROUP BY details->>'workflow_id'
""")


async def recorded_access(
    db: AsyncSession, workflow_id: UUID, since: datetime
) -> tuple[list[tuple[str | None, str | None, list[str] | None, bool]], int]:
    """Read the exact distinct decisions and runs from the current hot rows."""
    actions, runs = (
        await db.execute(_RECORDED_ACCESS, {"workflow_id": str(workflow_id), "since": since})
    ).one()
    return actions or [], runs


async def prune_expired_hours(db: AsyncSession, first_hour: datetime, *, limit: int) -> None:
    # Empty hours do not receive archival deletes, so retire their coverage
    # alongside any summaries that are no longer useful to the reader.
    await db.execute(
        text("""
            DELETE FROM audit_access_rollup_hours WHERE hour_start IN (
                SELECT hour_start FROM audit_access_rollup_hours
                WHERE hour_start < :first_hour ORDER BY hour_start LIMIT :limit
                FOR UPDATE SKIP LOCKED
            )
        """),
        {"first_hour": first_hour, "limit": limit},
    )


async def missing_hours(
    db: AsyncSession, first_hour: datetime, last_hour: datetime, *, limit: int
) -> list[datetime]:
    result = await db.scalars(
        _FIND_HOURS,
        {"first_hour": first_hour, "last_hour": last_hour, "limit": limit},
    )
    return list(result)


async def build_hour(db: AsyncSession, hour_start: datetime) -> bool:
    """Publish one whole hour in the caller's READ COMMITTED transaction."""
    params = {"hour_start": hour_start}
    locked = await db.scalar(
        text("SELECT pg_try_advisory_xact_lock(audit_access_rollup_lock_key(:hour_start))"),
        params,
    )
    if not locked:
        return False

    # Start reading in a new statement after acquiring the exclusive lock.
    # A writer that committed before the lock is granted must be in this snapshot.
    published = await db.scalar(
        insert(AuditAccessRollupHour)
        .values(hour_start=hour_start)
        .on_conflict_do_nothing()
        .returning(AuditAccessRollupHour.hour_start)
    )
    if published is None:
        return False
    await db.execute(_BUILD_HOUR, params)
    return True
