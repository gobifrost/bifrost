"""Authorized, read-only reports shared by the web client, CLI and workflow SDK."""
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import String, case, cast, func, literal, select, and_, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from src.models.contracts.reporting import ReportName, ReportPoint, ReportQuery, ReportRow, UsageBreakdown
from src.models.enums import ExecutionStatus
from src.models.orm import AIUsage, Conversation, Execution, KnowledgeStorageDaily, Organization, Workflow
from src.models.orm.agent_runs import AgentRun
from src.models.orm.agents import Agent
from src.models.orm.applications import Application
from src.models.orm.audit_archive import AuditArchiveSegment
from src.models.orm.payload_archive import PayloadArchiveSegment
from src.models.orm.tables import Table
from src.models.orm.file_metadata import FileMetadata
from src.models.orm.forms import Form
from src.models.orm.solutions import Solution
from src.models.orm.usage_metering import FileStorageDaily, ResourceActivityActorDaily, ResourceActivityDaily, TableStorageDaily
from src.models.orm.users import User
from src.services.authorization.reach import OrgReach
from src.services.run_retention.source import workflow_run_source


def _scope(statement, reach: OrgReach, column):
    predicate = reach.where(column)
    return statement if predicate is None else statement.where(predicate)


def _points(values) -> list[ReportPoint]:
    return [ReportPoint(day=day, value=float(value)) for day, value in values if value is not None]


def _page(items: list[ReportRow], report: UsageBreakdown) -> None:
    report.total_rows = len(items)
    offset = (report.page - 1) * report.page_size
    report.rows = items[offset:offset + report.page_size]


def _window(report: UsageBreakdown) -> tuple[datetime, datetime]:
    return datetime.combine(report.start_date, time.min, UTC), datetime.combine(report.end_date, time.max, UTC)


async def _ai(db: AsyncSession, q: ReportQuery, reach: OrgReach, out: UsageBreakdown, *, unrestricted: bool) -> None:
    start, end = _window(out)
    u = AIUsage
    agent = func.coalesce(u.agent_id, AgentRun.agent_id)
    workflow = func.coalesce(u.workflow_id, Execution.workflow_id)
    origin = case((u.agent_run_id.is_not(None), "agent"), (u.execution_id.is_not(None), "workflow"), else_="conversation")
    identity = case((u.agent_run_id.is_not(None), agent), (u.execution_id.is_not(None), workflow), else_=u.conversation_id)
    name = case(
        (u.agent_run_id.is_not(None), func.coalesce(Agent.name, "Deleted agent")),
        (u.execution_id.is_not(None), func.coalesce(Workflow.name, Execution.workflow_name, "Retired workflow")),
        else_=func.coalesce(Conversation.title, "Untitled conversation"),
    )
    actor = func.coalesce(Execution.started_by_user_id, u.user_id)
    actor_key = func.coalesce(cast(actor, String), AgentRun.caller_user_id, AgentRun.trigger_type, "unknown")
    started = aliased(User)
    executed = aliased(User)
    actor_name = func.coalesce(started.name, AgentRun.caller_name, AgentRun.trigger_type, "Unknown")
    run_as = func.coalesce(Execution.executed_by_name, executed.name, "Unknown")
    if not unrestricted:
        # Organization report readers cannot infer another principal's private chat titles.
        name = case((origin == "conversation", "Private conversation"), else_=name)
        actor_name = case((started.organization_id == u.organization_id, started.name), else_=func.coalesce(AgentRun.trigger_type, "Restricted"))
        run_as = case((executed.organization_id == u.organization_id, executed.name), else_="Restricted")
        actor_key = case((started.organization_id == u.organization_id, cast(actor, String)), else_="restricted")
    base = (select(u.id).select_from(u)
            .outerjoin(AgentRun, u.agent_run_id == AgentRun.id)
            .outerjoin(Execution, u.execution_id == Execution.id)
            .outerjoin(Conversation, u.conversation_id == Conversation.id)
            .outerjoin(Agent, agent == Agent.id)
            .outerjoin(Workflow, workflow == Workflow.id)
            .outerjoin(started, started.id == actor)
            .outerjoin(executed, executed.id == AgentRun.run_as_user_id)
            .where(u.timestamp.between(start, end)))
    base = _scope(base, reach, u.organization_id)
    groups = set(q.group_by.split(","))
    sources = groups & {"agent", "workflow", "conversation"}
    if sources:
        base = base.where(origin.in_(sources))
    if q.source != "all":
        base = base.where(origin == {"agents": "agent", "executions": "workflow", "chat": "conversation"}[q.source])
    for field, value in ((agent, q.agent_id), (workflow, q.workflow_id), (u.provider, q.provider),
                         (u.model, q.model), (actor_key, q.initiator_id), (cast(identity, String), q.resource_id)):
        if value is not None:
            base = base.where(field == value)
    daily = func.date(func.timezone("UTC", u.timestamp))
    trends = (await db.execute(base.with_only_columns(daily, func.sum(u.cost)).group_by(daily).order_by(daily))).all()
    out.trends = _points(trends)
    out.ai_cost = sum((cost for _, cost in trends if cost is not None), Decimal(0)) if not trends or out.trends else None
    if not groups <= {"organization", "agent", "workflow", "conversation", "model", "provider", "resource", "initiator", "source"}:
        raise HTTPException(422, "Unsupported AI grouping.")
    if (await db.scalar(base.with_only_columns(func.count()).where(u.cost.is_(None)))):
        out.coverage.append("Some calls lack a price and are excluded from spend.")
    fields: dict[str, Any] = {"organization_id": u.organization_id}
    if groups & {"resource", "agent", "workflow", "conversation"}:
        fields.update(resource_type=origin, resource_id=cast(identity, String), name=name)
    elif "source" in groups:
        fields.update(resource_type=origin, name=origin)
    if "model" in groups:
        fields.update(provider=u.provider, model=u.model)
    elif "provider" in groups:
        fields.update(provider=u.provider)
    if "initiator" in groups or q.resource_id:
        fields.update(initiator=actor_name, initiator_id=actor_key, execution_identity=run_as)
    costs = func.sum(u.cost)
    aggregate = base.with_only_columns(
        *(expr.label(key) for key, expr in fields.items()),
        costs.label("ai_cost"), func.sum(u.provider_cost).label("provider_cost"),
        func.sum(u.cost).filter(u.provider_cost.is_(None)).label("calculated_cost"),
        func.count().filter(u.cost.is_(None)).label("unpriced_calls"),
        func.count().label("calls"), func.count(func.distinct(u.message_id)).label("messages"),
        func.count(func.distinct(func.coalesce(u.execution_id, u.agent_run_id, u.conversation_id))).label("uses"),
        func.max(u.timestamp).label("last_used"),
        *(func.sum(getattr(u, key)).label(key) for key in (
            "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "reasoning_tokens"
        )),
    ).group_by(*fields.values())
    grouped = aggregate.subquery()
    sort = grouped.c.input_tokens + grouped.c.output_tokens if q.sort == "tokens" else grouped.c.ai_cost
    query = select(grouped, func.count().over().label("total")).order_by(
        sort.desc().nulls_last(), *(grouped.c[key] for key in fields)
    ).offset((q.page-1)*q.page_size).limit(q.page_size)
    if q.page > 1:
        out.total_rows = int(await db.scalar(select(func.count()).select_from(grouped)) or 0)
    for row in (await db.execute(query)).mappings():
        item = dict(row)
        out.total_rows = item.pop("total")
        item.setdefault("resource_type", "organization" if groups == {"organization"} else "ai")
        item.setdefault("name", item.get("initiator") or item.get("model") or item.get("provider") or ("Global" if groups == {"organization"} else "AI usage"))
        out.rows.append(ReportRow.model_validate(item))


async def _workflows(db: AsyncSession, q: ReportQuery, reach: OrgReach, out: UsageBreakdown) -> None:
    start, end = _window(out)
    try:
        status = ExecutionStatus(q.status) if q.status else None
    except ValueError as exc:
        raise HTTPException(422, "Unknown execution status.") from exc
    r = workflow_run_source(start=start, end=end, workflow_id=q.workflow_id, workflow_name_like=q.workflow, status=status).c
    base = _scope(select(r.workflow_id).where(r.last_started_at.is_not(None)), reach, r.organization_id)
    base = base.where(r.status.not_in([ExecutionStatus.SCHEDULED, ExecutionStatus.PENDING,
                                      ExecutionStatus.RUNNING, ExecutionStatus.CANCELLING]))
    if q.resource_id:
        base = base.where(cast(r.workflow_id, String) == q.resource_id)
    day = func.date(func.timezone("UTC", r.last_started_at))
    query = base.with_only_columns(
        day.label("day"), r.organization_id, r.workflow_id, r.workflow_name, func.sum(r.run_count).label("uses"),
        func.sum(r.run_count).filter(r.status == ExecutionStatus.FAILED).label("failures"),
        func.sum(r.total_cpu_seconds).label("cpu_seconds"), func.sum(r.ai_cost).label("ai_cost"),
        func.sum(r.ai_calls).label("calls"), func.max(r.last_started_at).label("last_used"),
        *(func.min(r[k]).label(k) for k in ("min_cpu_seconds", "min_duration_ms", "min_peak_memory_bytes")),
        *(func.max(r[k]).label(k) for k in ("max_cpu_seconds", "max_duration_ms", "max_peak_memory_bytes",
                                           "max_peak_cpu_cores", "max_peak_process_rss_bytes")),
        *(func.sum(r[k]).label(k) for k in ("measured_cpu", "measured_duration", "measured_memory")),
    ).group_by(func.grouping_sets(tuple_(day), tuple_(r.organization_id, r.workflow_id, r.workflow_name)))
    items = []
    daily_cpu = []
    for row in (await db.execute(query)).mappings():
        # The workflow grouping omits day. The daily grouping always has a
        # day because the query excludes runs without a start or completion.
        if row.day is not None:
            daily_cpu.append((row.day, row.cpu_seconds))
            continue
        entry = dict(row)
        entry.pop("day")
        resource = entry.pop("workflow_id")
        items.append(ReportRow(resource_type="workflow", name=entry.pop("workflow_name"),
                               resource_id=str(resource) if resource else None, **entry))
    out.trends = _points(sorted(daily_cpu))
    out.cpu_seconds = sum(x.cpu_seconds or 0 for x in items)
    out.ai_cost = sum((x.ai_cost or Decimal(0) for x in items), Decimal(0))
    order = {"max_memory": "max_peak_memory_bytes", "max_duration": "max_duration_ms",
             "max_cpu_seconds": "max_cpu_seconds", "ai": "ai_cost", "uses_desc": "uses"}.get(q.sort, "cpu_seconds")
    items.sort(key=lambda x: (-(getattr(x, order) or 0), x.name, str(x.organization_id), x.resource_id or ""))
    if any(x.measured_cpu != x.uses or x.measured_duration != x.uses or x.measured_memory != x.uses for x in items):
        out.coverage.append("Ranges cover measured executions only. Older rollups may lack minimums.")
    _page(items, out)


def _rank(rows: list[ReportRow], q: ReportQuery, default: str) -> list[ReportRow]:
    order = q.sort or default
    column = {"growth_desc": "growth_bytes", "growth": "growth_bytes", "last_read_asc": "last_read",
              "last_used_asc": "last_used", "last_used_desc": "last_used", "oldest": "last_used",
              "uses_asc": "uses", "uses_desc": "uses", "searches": "searches", "bytes_desc": "size_bytes",
              "bytes": "size_bytes", "users": "users"}.get(order, "size_bytes")
    rows.sort(key=lambda row: (row.name, str(row.organization_id), str(row.solution_id), row.resource_id or ""))
    observed = [row for row in rows if getattr(row, column) is not None]
    observed.sort(key=lambda row: getattr(row, column), reverse=not (order.endswith("_asc") or order == "oldest"))
    return observed + [row for row in rows if getattr(row, column) is None]


async def _facts(db: AsyncSession, q: ReportQuery, reach: OrgReach, out: UsageBreakdown):
    a = ResourceActivityDaily
    # The historical maximum answers "last used as of the end date" even for quiet periods.
    in_window = a.day >= out.start_date
    stmt = select(
        a.resource_type, a.resource_id, a.organization_id, a.solution_id,
        func.max(a.last_read_at).label("last_read"), func.max(a.last_write_at).label("last_write"),
        func.max(a.last_open_at).label("last_open"),
        *(func.sum(getattr(a, field)).filter(in_window).label(label)
          for field, label in (("read_count", "reads"), ("write_count", "writes"), ("query_count", "searches"),
                               ("matched_count", "matched"), ("open_count", "opens"))),
    ).where(a.day <= out.end_date).group_by(a.resource_type, a.resource_id, a.organization_id, a.solution_id)
    if q.resource_id:
        stmt = stmt.where(a.resource_id == q.resource_id)
    if q.resource_type:
        stmt = stmt.where(a.resource_type == q.resource_type)
    if q.solution_id:
        stmt = stmt.where(a.solution_id == q.solution_id)
    facts = {}
    for row in (await db.execute(_scope(stmt, reach, a.organization_id))).all():
        last = max((v for v in (row.last_open, row.last_read, row.last_write) if v), default=None)
        uses = row.opens if row.resource_type == "app" else sum(v or 0 for v in (row.reads, row.writes, row.searches))
        facts[row.resource_type, row.resource_id, row.organization_id, row.solution_id] = dict(
            last_read=row.last_read, last_write=row.last_write, last_used=last, uses=uses,
            reads=row.reads, writes=row.writes, searches=row.searches, matched=row.matched,
        )
    return facts


async def _storage_rows(db: AsyncSession, q: ReportQuery, reach: OrgReach, out: UsageBreakdown) -> list[ReportRow]:
    t, f, k = TableStorageDaily, FileStorageDaily, KnowledgeStorageDaily
    facts = await _facts(db, q, reach, out) if out.report == "storage" else {}
    rows = []
    daily: dict[date, int] = defaultdict(int)
    for kind, resource, model, identity, count, size, solution in (
        ("tables", "table", t, cast(t.table_id, String), t.document_count, t.logical_bytes, t.solution_id),
        ("files", "file", f, f.location, f.file_count, f.logical_bytes, f.solution_id),
        ("knowledge", "knowledge_namespace", k, k.namespace, k.document_count, k.size_bytes, literal(None)),
    ):
        if (q.kind and q.kind != kind) or (q.solution_id and model == k) or (q.resource_type and q.resource_type != resource):
            continue
        day = model.snapshot_date
        org = model.organization_id
        base = _scope(select(day).where(day.between(out.start_date, out.end_date)), reach, org)
        if q.solution_id:
            base = base.where(solution == q.solution_id)
        latest = await db.scalar(base.with_only_columns(func.max(day)))
        if latest is None:
            out.coverage.append(f"No {kind} snapshot in this period.")
            continue
        if q.resource_id:
            base = base.where(identity == q.resource_id)
        name = identity
        if model == t:
            base = base.outerjoin(Table, and_(Table.id == t.table_id, Table.solution_id.is_not_distinct_from(solution)))
            base = base.outerjoin(Solution, Table.solution_id == Solution.id)
            owner = case((Table.solution_id.is_not(None), Solution.organization_id), else_=Table.organization_id)
            name = case((owner.is_not_distinct_from(org), func.coalesce(Table.name, identity)), else_=identity)
        for dt, value in (await db.execute(base.with_only_columns(day, func.sum(size)).group_by(day))):
            daily[dt] += int(value)
        # One row per resource, with no resurrection of resources absent on the closing day.
        keys = [org, identity, name]
        if model != k:
            keys.append(solution)
        documents = func.max(k.logical_document_count).filter(day == latest) if model == k else literal(None)
        stmt = base.with_only_columns(
            documents.label("documents"), org, identity.label("identifier"), name.label("display"), solution.label("solution"),
            func.max(size).filter(day == latest).label("closing"),
            func.max(count).filter(day == latest).label("items"),
            func.max(size).filter(day == out.start_date).label("opening"),
            func.avg(size).label("average"), func.count(func.distinct(day)).label("observed"),
        ).group_by(*keys).having(func.max(day) == latest)
        for entry in (await db.execute(stmt)):
            activity = facts.get((resource, entry.identifier, entry.organization_id, entry.solution), {})
            rows.append(ReportRow(organization_id=entry.organization_id, solution_id=entry.solution,
                                  resource_type=resource, resource_id=entry.identifier, name=entry.display,
                                  size_bytes=entry.closing, items=entry.items, documents=entry.documents, as_of=latest, average_bytes=entry.average,
                                  growth_bytes=entry.closing-entry.opening if entry.opening is not None else None,
                                  observed_days=entry.observed, **activity))
    if q.kind in (None, "archives") and not q.solution_id and not q.resource_type:
        # Only catalog metadata contributes to capacity. Never retrieve payloads or object keys.
        for archive, identifier, label in (
            (AuditArchiveSegment, "audit", "Audit Archive"),
            (PayloadArchiveSegment, "workflow_payloads", "Workflow Payload Archive"),
        ):
            if q.resource_id is not None and q.resource_id != identifier:
                continue
            stmt = select(archive.organization_id, func.sum(archive.byte_size), func.sum(archive.row_count)).where(
                archive.archived_at <= _window(out)[1]).group_by(archive.organization_id)
            for org_id, size_bytes, items in (await db.execute(_scope(stmt, reach, archive.organization_id))):
                rows.append(ReportRow(organization_id=org_id, resource_type="archive", resource_id=identifier,
                                      name=label, size_bytes=size_bytes, items=items, as_of=out.end_date))
        if any(r.resource_type == "archive" for r in rows):
            out.coverage.append("Only retained archive segments are included in closing bytes. Expired segments cannot be reconstructed.")
    if q.coverage:
        rows = [r for r in rows if (r.last_used is not None) == (q.coverage == "observed")]
    if out.report == "storage":
        out.trends = _points(sorted(daily.items())) if not q.coverage else []
    if any(r.observed_days and r.observed_days < (out.end_date - out.start_date).days + 1 for r in rows):
        out.coverage.append("Averages cover observed days only. Missing snapshots are unknown.")
    return rows


async def _storage(db: AsyncSession, q: ReportQuery, reach: OrgReach, out: UsageBreakdown) -> None:
    if q.kind == "database":
        # pg_stat_user_tables refers to physical relations. A scan timestamp
        # includes internal queries and cannot indicate use of a Bifrost Table.
        physical = await db.execute(text("""
            SELECT schemaname, relname, pg_total_relation_size(relid) AS bytes,
                   pg_indexes_size(relid) AS indexes
              FROM pg_stat_user_tables
             WHERE schemaname = 'public'
             ORDER BY bytes DESC, relname
        """))
        rows = [ReportRow(resource_type="database", resource_id=row.relname, name=row.relname,
                          size_bytes=row.bytes, index_bytes=row.indexes, as_of=out.as_of.date())
                for row in physical if not q.resource_id or row.relname == q.resource_id]
        out.size_bytes = sum(row.size_bytes or 0 for row in rows)
        out.coverage = ["Current physical PostgreSQL footprint including indexes and TOAST. Excluded from customer totals."]
        _page(rows, out)
        return
    rows = await _storage_rows(db, q, reach, out)
    out.size_bytes = sum(row.size_bytes or 0 for row in rows) if rows else None
    _page(_rank(rows, q, "bytes_desc"), out)


async def _activity(db: AsyncSession, q: ReportQuery, reach: OrgReach, out: UsageBreakdown) -> None:
    a, actor = ResourceActivityDaily, ResourceActivityActorDaily
    facts = await _facts(db, q, reach, out)
    names = {}
    for kind, catalog in (("app", Application), ("table", Table)):
        if q.resource_type and kind != q.resource_type:
            continue
        owner = case((catalog.solution_id.is_not(None), Solution.organization_id), else_=catalog.organization_id)
        stmt = select(catalog.id, catalog.name, owner, catalog.solution_id).outerjoin(
            Solution, Solution.id == catalog.solution_id
        ).where(
            catalog.created_at <= _window(out)[1],
            catalog.solution_id.is_(None) | and_(
                Solution.id.is_not(None),
                catalog.organization_id.is_(None) | (catalog.organization_id == Solution.organization_id),
            ),
        )
        if q.solution_id:
            stmt = stmt.where(catalog.solution_id == q.solution_id)
        if q.resource_id:
            stmt = stmt.where(cast(catalog.id, String) == q.resource_id)
        for ident, name, org, solution in (await db.execute(_scope(stmt, reach, owner))):
            key = (kind, str(ident), org, solution)
            names[key] = name
            facts.setdefault(key, {})
    counts = {}
    daily = select(a.day, func.sum(a.open_count)).where(a.resource_type == "app", a.day.between(out.start_date, out.end_date))
    if q.resource_id:
        daily = daily.where(a.resource_id == q.resource_id)
    if q.solution_id:
        daily = daily.where(a.solution_id == q.solution_id)
    if q.resource_type in (None, "app"):
        scoped = _scope(daily, reach, a.organization_id)
        out.trends = _points((await db.execute(scoped.group_by(a.day).order_by(a.day))).all())
        out.sessions = sum(int(p.value) for p in out.trends) if out.trends else None
        stmt = scoped.with_only_columns(
            a.resource_id, a.organization_id, a.solution_id, func.count(func.distinct(actor.actor_fingerprint))
        ).join(actor, and_(actor.resource_type == a.resource_type, actor.resource_id == a.resource_id,
                           actor.scope_key == a.scope_key, actor.day == a.day)).group_by(
            a.resource_id, a.organization_id, a.solution_id)
        counts = {(key, org, solution): n for key, org, solution, n in (await db.execute(stmt))}
    rows = []
    for key, activity in facts.items():
        kind, ident, org, solution = key
        rows.append(ReportRow(organization_id=org, solution_id=solution, resource_type=kind, resource_id=ident,
                              name=names.get(key, ident), users=counts.get((ident, org, solution)) if kind == "app" else None,
                              **activity))
    start, end = _window(out)
    for kind, catalog, source, resource_id, organization_id, timestamp in (
        ("agent", Agent, AgentRun, AgentRun.agent_id, AgentRun.org_id, AgentRun.started_at),
        ("form", Form, Execution, Execution.form_id, Execution.organization_id, Execution.started_at),
        ("workflow", Workflow, Execution, Execution.workflow_id, Execution.organization_id, Execution.started_at),
    ):
        if q.solution_id or (q.resource_type and q.resource_type != kind):
            continue
        stmt = select(organization_id, resource_id, catalog.name, func.max(timestamp),
                      func.count().filter(timestamp >= start)).select_from(source).join(
            catalog, catalog.id == resource_id).where(timestamp <= end).group_by(organization_id, resource_id, catalog.name)
        if q.resource_id:
            stmt = stmt.where(cast(resource_id, String) == q.resource_id)
        for org, ident, name, last, n in (await db.execute(_scope(stmt, reach, organization_id))):
            rows.append(ReportRow(organization_id=org, resource_type=kind, resource_id=str(ident), name=name,
                                  last_used=last, uses=n))
    if q.inactive_days:
        rows = [row for row in rows if (row.last_used < start if row.last_used else q.include_unknown)]
        for row in rows:
            row.finding = "Last observed before window" if row.last_used else "Unknown"
    if q.coverage:
        rows = [row for row in rows if (row.last_used is not None) == (q.coverage == "observed")]
    out.coverage.append("Activity reflects recorded events and retained runs. Missing observations do not establish inactivity.")
    _page(_rank(rows, q, "uses_desc"), out)


async def _overview(db: AsyncSession, q: ReportQuery, reach: OrgReach, out: UsageBreakdown) -> None:
    start, end = _window(out)
    by_org: dict[UUID | None, ReportRow] = {}

    def customer(org: UUID | None) -> ReportRow:
        return by_org.setdefault(org, ReportRow(organization_id=org, resource_id=str(org) if org else "global",
                                                 name="Global", resource_type="organization"))

    u = AIUsage
    usage = _scope(select(u.organization_id).where(u.timestamp.between(start, end)), reach, u.organization_id)
    day = func.date(func.timezone("UTC", u.timestamp))
    out.trends = _points((await db.execute(usage.with_only_columns(day, func.sum(u.cost)).group_by(day).order_by(day))).all())
    for org, total, priced, calculated, missing, calls, inputs, outputs in (await db.execute(usage.with_only_columns(
        u.organization_id, func.sum(u.cost), func.sum(u.provider_cost), func.sum(u.cost).filter(u.provider_cost.is_(None)),
        func.count().filter(u.cost.is_(None)), func.count(), func.sum(u.input_tokens), func.sum(u.output_tokens)
    ).group_by(u.organization_id))):
        row = customer(org)
        row.ai_cost, row.provider_cost, row.calculated_cost = total, priced, calculated
        row.unpriced_calls, row.calls, row.input_tokens, row.output_tokens = missing, calls, inputs, outputs
    priced_totals = [row.ai_cost for row in by_org.values() if row.ai_cost is not None]
    out.ai_cost = sum(priced_totals, Decimal(0)) if priced_totals or not by_org else None
    if any(row.unpriced_calls for row in by_org.values()):
        out.coverage.append("Some calls lack a price and are excluded from spend.")
    r = workflow_run_source(start=start, end=end).c
    cpu = select(r.organization_id, func.sum(r.total_cpu_seconds)).where(
        r.status.not_in([ExecutionStatus.SCHEDULED, ExecutionStatus.PENDING, ExecutionStatus.RUNNING,
                         ExecutionStatus.CANCELLING])).group_by(r.organization_id)
    for org, seconds in (await db.execute(_scope(cpu, reach, r.organization_id))):
        customer(org).cpu_seconds = seconds
    out.cpu_seconds = sum(row.cpu_seconds or 0 for row in by_org.values())
    a = ResourceActivityDaily
    sessions = select(a.organization_id, func.sum(a.open_count)).where(
        a.resource_type == "app", a.day.between(out.start_date, out.end_date)).group_by(a.organization_id)
    for org, count in (await db.execute(_scope(sessions, reach, a.organization_id))):
        customer(org).uses = int(count)
        out.sessions = (out.sessions or 0) + int(count)
    for snapshot in await _storage_rows(db, q, reach, out):
        row = customer(snapshot.organization_id)
        row.size_bytes = (row.size_bytes or 0) + (snapshot.size_bytes or 0)
        out.size_bytes = (out.size_bytes or 0) + (snapshot.size_bytes or 0)
        if snapshot.as_of:
            row.as_of = min(row.as_of or snapshot.as_of, snapshot.as_of)
    _page(sorted(by_org.values(), key=lambda row: (-(row.ai_cost or 0), str(row.organization_id))), out)


async def _reconciliation(db: AsyncSession, q: ReportQuery, reach: OrgReach, out: UsageBreakdown) -> None:
    # These are review signals, never a claim that a provider object is safe to remove.
    f, s, o = FileMetadata, Solution, Organization
    owner = func.coalesce(f.organization_id, s.organization_id)
    finding = case((and_(owner.is_not(None), o.id.is_(None)), "Missing organization"),
                   (o.is_active.is_(False), "Inactive organization"),
                   (and_(f.solution_id.is_not(None), s.id.is_(None)), "Missing solution"),
                   (and_(s.id.is_not(None), f.organization_id.is_not(None), s.organization_id.is_distinct_from(f.organization_id)), "Scope mismatch"),
                   (f.size_bytes.is_(None), "Unknown size"))
    stmt = (select(owner, f.solution_id, f.location, finding, func.count(), func.sum(f.size_bytes))
            .outerjoin(s, f.solution_id == s.id).outerjoin(o, owner == o.id)
            .where(finding.is_not(None)).group_by(owner, f.solution_id, f.location, finding))
    if q.solution_id:
        stmt = stmt.where(f.solution_id == q.solution_id)
    rows = [ReportRow(organization_id=org, solution_id=solution, resource_type="file", resource_id=location,
                      name=location, finding=reason, items=count, size_bytes=size)
            for org, solution, location, reason, count, size in (await db.execute(_scope(stmt, reach, owner)))]
    out.coverage.append("Current file metadata only. Provider objects have not been verified. Review ownership before cleanup.")
    _page(_rank(rows, q, "bytes_desc"), out)


async def explore(db: AsyncSession, report: ReportName, q: ReportQuery, reach: OrgReach, *, unrestricted: bool) -> UsageBreakdown:
    now = datetime.now(UTC)
    end = q.end_date or now.date()
    start = q.start_date or end - timedelta(days=(q.inactive_days or 30)-1)
    out = UsageBreakdown(report=report, start_date=start, end_date=end, as_of=now, rows=[],
                         page=q.page, page_size=q.page_size, total_rows=0)
    if q.inactive_days and report != "activity":
        raise HTTPException(422, "Use the inactivity window with the activity report.")
    if q.kind == "database" and report != "storage":
        raise HTTPException(422, "Physical relations are available through storage only.")
    if end == now.date() and report != "reconciliation":
        out.coverage.append("Today is partial (UTC).")
    if report == "ai":
        await _ai(db, q, reach, out, unrestricted=unrestricted)
    else:
        await {"overview": _overview, "workflows": _workflows, "storage": _storage,
               "activity": _activity, "reconciliation": _reconciliation}[report](db, q, reach, out)
    ids = {row.organization_id for row in out.rows if row.organization_id}
    if ids:
        names = dict((await db.execute(select(Organization.id, Organization.name).where(Organization.id.in_(ids)))).all())
        for row in out.rows:
            if row.organization_id:
                row.organization = names.get(row.organization_id, "Deleted organization")
                if row.resource_type == "organization":
                    row.name = row.organization
    return out
