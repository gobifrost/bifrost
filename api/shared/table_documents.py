"""Shared table document read service.

HTTP handlers in ``src.routers.tables`` and the future engine SDK local
dispatcher call the same functions here so read status, DTO, policy, and
pagination behavior stay identical across transports.

Table resolution (``shared.table_resolution.get_table_or_404``) and Solution/app
security gates stay outside this module — callers resolve the :class:`Table`
first, then call into this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
import re
from time import monotonic
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import (
    Numeric,
    String,
    bindparam,
    case,
    cast,
    false,
    func,
    insert,
    literal_column,
    select,
    text,
    true,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ColumnElement
from sqlalchemy.sql.elements import BindParameter

from shared.claims.preresolve import preresolve_for_policies
from shared.policies.probe import compile_read_filter, evaluate_action
from shared.table_batch_writes import _row_from_doc
from src.core.principal import UserPrincipal
from src.models.contracts.policies import TablePolicies
from src.models.contracts.tables import (
    DocumentCountByResponse,
    DocumentFilteredCountResponse,
    DocumentGroupCount,
    DocumentListResponse,
    DocumentPublic,
    DocumentQuery,
)
from src.models.orm.tables import Document, Table
from src.services.access_check_policies import (
    policy_principal_at_target,
    record_table_policy,
)
from src.services.audit import emit_table_policy_deny
from src.services.table_policy_loader import load_resolved_table_policies


async def check_table_action_or_403(
    action: str,
    table: Table,
    row: dict[str, Any],
    user: UserPrincipal,
    *,
    db: AsyncSession,
) -> None:
    """Run evaluate_action; raise 403 with a generic message on deny.

    On denial, emits a ``policy.deny`` audit row before raising so policy
    authors can debug "why can't user X read row Y?" via the audit log.
    The audit record carries actor + table + action metadata only — never
    the row body or policy names (no info leak via audit). The detail
    returned to the caller stays intentionally generic.

    IMPORTANT: callers MUST NOT have uncommitted mutations on ``db`` when
    calling this — the commit() below would persist them as a side effect
    of the deny. All current call sites either run this before any
    mutation or only after read-only operations.
    """
    user = await policy_principal_at_target(db, user, table.organization_id)
    policies = await load_resolved_table_policies(table, db)
    await preresolve_for_policies(
        user,
        policies,
        db,
        table.organization_id,
        table.solution_id,
    )
    if action == "read" and getattr(user, "_policy_lookups", None):
        # Apply the same correlated read predicate as list and aggregate reads.
        read_filter = compile_read_filter(policies, user)
        allowed = read_filter is not None and bool(await db.scalar(
            select(Document.id).where(Document.table_id == table.id, Document.id == row["id"],
                                      Document.updated_at == datetime.fromisoformat(row["updated_at"]), read_filter)
        ))
    else:
        allowed = evaluate_action(action, policies, row, user)
    await record_table_policy(db, table, policies, user, action=action, allowed=allowed)
    if allowed:
        return

    # Resolve the row id only when it's actually a UUID.
    # Document.id is a string primary key (often non-UUID, e.g. email or
    # user-provided id). AuditLog.resource_id is UUID | None — try to
    # coerce, else None.
    raw_id = row.get("id")
    resource_id: UUID | None = None
    if raw_id is not None:
        try:
            resource_id = raw_id if isinstance(raw_id, UUID) else UUID(str(raw_id))
        except (ValueError, TypeError):
            resource_id = None

    await emit_table_policy_deny(
        db,
        policy_action=action,
        table_id=table.id,
        table_name=table.name,
        resource_id=resource_id,
    )
    # Commit the audit row now — if we let the HTTPException propagate
    # without committing, the request-scoped session rolls back and the
    # audit trail is lost. FOOTGUN: this also commits any uncommitted
    # mutations on ``db`` from the caller. See docstring — callers must
    # have a clean session at this point.
    await db.commit()
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="Access denied",
    )


def _escape_like(value: str) -> str:
    """Escape LIKE/ILIKE wildcard characters in user input."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _document_id_prefix_like_pattern(prefix: str) -> str:
    """Build a slash-escaped LIKE pattern for literal document ID prefixes."""
    return prefix.replace("/", "//").replace("%", "/%").replace("_", "/_") + "%"


def _build_document_filters(base_query: Any, where: dict[str, Any]) -> Any:
    """Build SQLAlchemy filters from where clause with JSON-native operators.

    Supports:
    - Simple equality: {"status": "active"}
    - Comparison operators: {"amount": {"gt": 100, "lte": 1000}}
    - Contains: {"name": {"contains": "acme"}} (case-insensitive substring)
    - Starts/ends with: {"name": {"starts_with": "a"}}
    - IN lists: {"category": {"in": ["a", "b"]}}
    - Null or missing fields: {"deleted_at": {"is_null": true}}
    - Has key: {"field": {"has_key": true}}
    """
    for field, value in where.items():
        json_field = Document.data[field]

        if isinstance(value, dict):
            # Operator-based filter
            for op, op_value in value.items():
                if op == "eq":
                    if isinstance(op_value, (bool, int, float)):
                        base_query = base_query.where(
                            Document.data.contains({field: op_value})
                        )
                    else:
                        base_query = base_query.where(
                            json_field.astext == str(op_value)
                        )
                elif op == "ne":
                    if isinstance(op_value, (bool, int, float)):
                        base_query = base_query.where(
                            ~Document.data.contains({field: op_value})
                        )
                    else:
                        base_query = base_query.where(
                            json_field.astext != str(op_value)
                        )
                elif op == "contains":
                    # Case-insensitive substring search
                    escaped = _escape_like(str(op_value))
                    base_query = base_query.where(
                        json_field.astext.ilike(f"%{escaped}%")
                    )
                elif op == "starts_with":
                    escaped = _escape_like(str(op_value))
                    base_query = base_query.where(
                        json_field.astext.ilike(f"{escaped}%")
                    )
                elif op == "ends_with":
                    escaped = _escape_like(str(op_value))
                    base_query = base_query.where(
                        json_field.astext.ilike(f"%{escaped}")
                    )
                elif op in ("gt", "gte", "lt", "lte"):
                    if isinstance(op_value, (int, float)) and not isinstance(
                        op_value, bool
                    ):
                        # CASE protects the cast regardless of planner predicate ordering.
                        lhs = case(
                            (
                                func.jsonb_typeof(json_field) == "number",
                                cast(json_field.astext, Numeric),
                            ),
                            else_=None,
                        )
                        rhs = op_value
                    else:
                        lhs = json_field.astext
                        rhs = str(op_value)
                    comparison = {
                        "gt": lhs.__gt__,
                        "gte": lhs.__ge__,
                        "lt": lhs.__lt__,
                        "lte": lhs.__le__,
                    }[op]
                    base_query = base_query.where(comparison(rhs))
                elif op in ("in", "in_"):
                    if isinstance(op_value, list):

                        def _jsonb_text(v: Any) -> str:
                            if isinstance(v, bool):
                                return str(
                                    v
                                ).lower()  # True -> "true", False -> "false"
                            return str(v)

                        base_query = base_query.where(
                            json_field.astext.in_([_jsonb_text(v) for v in op_value])
                        )
                elif op == "is_null":
                    # PostgreSQL text extraction maps JSON null and missing keys to SQL NULL.
                    null_or_missing = json_field.astext.is_(None)
                    base_query = base_query.where(null_or_missing if op_value else ~null_or_missing)
                elif op == "has_key":
                    if op_value:
                        base_query = base_query.where(Document.data.has_key(field))
                    else:
                        base_query = base_query.where(~Document.data.has_key(field))
        else:
            # String equality also matches the text representation of non-strings.
            if isinstance(value, (bool, int, float)):
                base_query = base_query.where(Document.data.contains({field: value}))
            else:
                base_query = base_query.where(json_field.astext == str(value))

    return base_query


# Only try the extra GIN predicate for a costly count with few matches.
# A common value can turn an ordered LIMIT into a bitmap scan of all matches.
_SLOW_COUNT_SECONDS = 0.010
_MAX_SELECTIVE_ROWS = 500
_HINT_SECONDS = 300


@dataclass
class _CountHint:
    baseline: float = 0
    expires: float = 0
    common_until: float = 0

    def active(self) -> bool:
        return self.baseline > 0 and monotonic() < self.expires

    def observe(self, total: int, started: float, indexed: bool) -> None:
        now = monotonic()
        self.common_until = now + _HINT_SECONDS if total > _MAX_SELECTIVE_ROWS else 0
        elapsed = now - started
        if indexed:
            # Recheck after changes in distribution or a losing plan. Do not
            # extend the lifetime on hits, even for frequently queried values.
            if total > _MAX_SELECTIVE_ROWS or elapsed >= self.baseline:
                self.baseline = 0
        elif (
            started >= self.expires
            and total <= _MAX_SELECTIVE_ROWS
            and elapsed >= _SLOW_COUNT_SECONDS
        ):
            self.baseline = elapsed
            self.expires = now + _HINT_SECONDS


@lru_cache(maxsize=4096)
def _count_hint(table_id: UUID, digest: bytes) -> _CountHint:
    """Bound per-process observations. Never retain rows, counts or filter values."""
    return _CountHint()


@dataclass
class _StringLookup:
    strings: dict[str, str]
    hint: _CountHint

    def apply(self, stmt: Any) -> Any:
        return stmt.where(Document.data.contains(self.strings))


def _string_lookup(
    table_id: UUID, where: dict[str, Any] | None, extra_where: ColumnElement | None,
) -> _StringLookup | None:
    # A row policy can make a very common value look rare. Only use counts
    # from an unrestricted read (including a resolved admin grant).
    if not where or not (
        extra_where is None or extra_where is true()
        or (isinstance(extra_where, BindParameter) and extra_where.value is True)
    ):
        return None

    strings: dict[str, str] = {}
    for field, value in where.items():
        if isinstance(value, dict) and value.keys() == {"eq"}:
            value = value["eq"]
        if isinstance(value, (bool, int, float)):
            continue  # Already compiled to containment.
        if not isinstance(value, str):
            return None
        # ->> renders non-string JSON as text. Adding @> for any such
        # representation would silently exclude rows (e.g. 42 versus "42").
        if value in ("true", "false", "null") or value.startswith(("[", "{")):
            return None
        if re.fullmatch(r"-?[0-9]+(?:[.][0-9]+)?(?:[eE][+-]?[0-9]+)?", value):
            return None
        strings[field] = value

    if not strings:
        return None
    digest = sha256(json.dumps(where, sort_keys=True).encode()).digest()
    return _StringLookup(strings, _count_hint(table_id, digest))


_INSERT_DOCUMENT = insert(Document).returning(Document)


class DocumentRepository:
    """Repository for document operations within a table."""

    def __init__(self, session: AsyncSession, table: Table):
        self.session = session
        self.table = table

    async def insert(
        self,
        data: dict[str, Any],
        created_by: str | None,
        doc_id: str | None = None,
        updated_by: str | None = None,
        *,
        write_time: datetime | None = None,
    ) -> Document:
        """Insert a new document.

        ``updated_by`` defaults to ``created_by`` so a freshly-inserted row
        carries a non-null updater (matches the row's ``updated_at`` semantics).
        Pass an explicit value to attribute the insert to a different actor
        than the creator (used by the engine when a workflow inserts on
        behalf of a triggering user).
        """
        values: dict[str, Any] = {
            "table_id": self.table.id,
            "data": data,
            "created_by": created_by,
            "updated_by": updated_by if updated_by is not None else created_by,
        }
        if doc_id is not None:
            values["id"] = doc_id
        if write_time is not None:
            values["created_at"] = write_time
            values["updated_at"] = write_time
        # The stored row comes back with the INSERT, so ``data`` is what
        # PostgreSQL normalized it to.
        return (await self.session.execute(_INSERT_DOCUMENT, values)).scalar_one()

    async def get(self, doc_id: str) -> Document | None:
        """Get document by ID."""
        query = select(Document).where(
            Document.id == doc_id,
            Document.table_id == self.table.id,
        )
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def get_for_update(self, doc_id: str) -> Document | None:
        """Read current state under a row lock held until transaction end."""
        query = (
            select(Document)
            .where(Document.id == doc_id, Document.table_id == self.table.id)
            .with_for_update()
            # A prior read can retain a stale ORM identity even after lock wait.
            .execution_options(populate_existing=True)
        )
        result = await self.session.execute(query)
        return result.scalar_one_or_none()

    async def update(
        self,
        doc_id: str,
        data: dict[str, Any],
        updated_by: str | None,
        *,
        write_time: datetime | None = None,
    ) -> Document | None:
        """Update a document (partial update, merges with existing)."""
        doc = await self.get_for_update(doc_id)
        if not doc:
            return None

        # Merge new data with existing
        merged_data = {**doc.data, **data}
        doc.data = merged_data
        doc.updated_by = updated_by
        if write_time is not None:
            doc.updated_at = write_time

        await self.session.flush()
        await self.session.refresh(doc)
        return doc

    async def upsert(
        self,
        doc_id: str,
        data: dict[str, Any],
        *,
        created_by: str | None,
        updated_by: str | None,
        write_time: datetime | None = None,
    ) -> tuple[Document, bool]:
        """Atomic upsert by ``(table_id, id)`` — single round trip.

        Returns ``(doc, inserted)`` where ``inserted`` is True if a new row
        was created and False if an existing row was updated.

        Replace semantics on conflict (the JSONB ``data`` column is
        overwritten, not merged). This matches the CLI's prior upsert
        endpoint and lets workflow callers do an idempotent put without a
        round trip to fetch + merge first.
        """
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        now = write_time if write_time is not None else datetime.now(timezone.utc)
        effective_updated_by = updated_by if updated_by is not None else created_by
        stmt = (
            pg_insert(Document)
            .values(
                id=doc_id,
                table_id=self.table.id,
                data=data,
                created_by=created_by,
                updated_by=effective_updated_by,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=["table_id", "id"],
                set_={
                    "data": data,
                    "updated_by": effective_updated_by,
                    "updated_at": now,
                },
            )
            .returning(Document.id, (Document.created_at == now).label("inserted"))
        )
        result = await self.session.execute(stmt)
        row = result.one()
        inserted = bool(row.inserted)

        # The upsert ran as raw SQL (bypassing the ORM); any identity-mapped
        # instance for this row from a prior ``get`` carries pre-write attrs.
        # Wipe the identity map so the next ``get`` re-reads from the DB.
        self.session.expunge_all()
        doc = await self.get(doc_id)
        assert doc is not None  # we just upserted it
        return doc, inserted

    async def delete(self, doc_id: str) -> bool:
        """Delete a document."""
        doc = await self.get(doc_id)
        if not doc:
            return False

        await self.session.delete(doc)
        await self.session.flush()
        return True

    async def _filtered_count(
        self, base_query: Any, lookup: _StringLookup | None, *, complete: bool = True,
    ) -> int:
        stmt = base_query.with_only_columns(func.count()).order_by(None)
        indexed = lookup is not None and lookup.hint.active()
        if lookup is not None and indexed:
            stmt = lookup.apply(stmt)
        started = monotonic()
        result = await self.session.execute(stmt)
        total = result.scalar() or 0
        if complete and lookup is not None:
            lookup.hint.observe(total, started, indexed)
        return total

    async def query(
        self,
        query_params: DocumentQuery,
        *,
        extra_where: ColumnElement | None = None,
    ) -> tuple[list[Document], int]:
        """Query documents with filtering and pagination.

        ``extra_where`` is ANDed into the WHERE clause before pagination —
        used by the REST handlers to push a compiled policy read-filter
        down into the SQL query.
        """
        base_query = select(Document).where(Document.table_id == self.table.id)

        if query_params.document_ids is not None:
            unique_document_ids = list(dict.fromkeys(query_params.document_ids))
            base_query = base_query.where(
                Document.id.in_(unique_document_ids) if unique_document_ids else false()
            )

        document_id_pagination = (
            query_params.after_document_id is not None
            or query_params.document_id_prefix is not None
        )
        document_id_order_expr = Document.id
        if query_params.document_id_prefix is not None:
            prefix = query_params.document_id_prefix
            document_id_order_expr = literal_column(
                'documents.id COLLATE "C"',
                type_=String(),
            )
            base_query = base_query.where(document_id_order_expr >= prefix)
            base_query = base_query.where(
                document_id_order_expr.like(
                    bindparam(
                        "document_id_prefix_pattern",
                        value=_document_id_prefix_like_pattern(prefix),
                        type_=String(),
                        literal_execute=True,
                    ),
                    escape="/",
                )
            )
        if query_params.after_document_id is not None:
            base_query = base_query.where(
                document_id_order_expr > query_params.after_document_id
            )

        # Apply where filters using JSON-native operators
        if query_params.where:
            base_query = _build_document_filters(base_query, query_params.where)

        if extra_where is not None:
            base_query = base_query.where(extra_where)

        # Explicit IDs already have a bounded primary-key lookup. A prefix or
        # cursor may use a known hint, but cannot establish table-wide rarity.
        lookup = None
        if query_params.document_ids is None:
            lookup = _string_lookup(self.table.id, query_params.where, extra_where)
        total = -1
        if not query_params.skip_count:
            total = await self._filtered_count(
                base_query, lookup, complete=not document_id_pagination,
            )
        if lookup is not None and lookup.hint.active() and total <= _MAX_SELECTIVE_ROWS:
            base_query = lookup.apply(base_query)

        # Apply ordering. Always append `Document.id` as a secondary sort key
        # so OFFSET/LIMIT pagination is stable when the primary key has ties
        # (e.g. rows inserted in the same transaction share `created_at`).
        # Without a tiebreaker, Postgres returns tied rows in arbitrary order
        # and the same id can appear on adjacent pages — or be skipped entirely.
        if document_id_pagination:
            base_query = base_query.order_by(document_id_order_expr)
        elif query_params.order_by:
            # Numbers precede other non-null values ascending; other values
            # retain text collation. Null/missing remain last ascending.
            field = Document.data[query_params.order_by]
            numeric = func.jsonb_typeof(field) == "number"
            rank = case((numeric, 0), else_=1)
            number = case((numeric, cast(field.astext, Numeric)), else_=None)
            string = case((numeric, None), else_=field.astext)
            keys = [rank, number, string]
            if query_params.order_dir == "desc":
                keys = [key.desc() for key in keys]
            base_query = base_query.order_by(*keys, Document.id)
        else:
            # Default ordering by created_at
            if query_params.order_dir == "desc":
                base_query = base_query.order_by(
                    Document.created_at.desc(), Document.id
                )
            else:
                base_query = base_query.order_by(Document.created_at.asc(), Document.id)

        # Apply pagination
        base_query = base_query.offset(query_params.offset).limit(query_params.limit)

        # PostgreSQL can underestimate correlated table and ID ranges and
        # sort every match before LIMIT. Prefer an ordered walk only for a
        # recently observed common string filter. Unknown or restricted reads
        # and filters with native containment keep their normal planner choices.
        walk = (
            document_id_pagination
            and lookup is not None
            and len(lookup.strings) == len(query_params.where or {})
            and monotonic() < lookup.hint.common_until
            and (total < 0 or total > query_params.offset + query_params.limit)
        )
        restore_sort = walk and await self.session.scalar(text("SHOW enable_sort")) == "on"
        if restore_sort:
            await self.session.execute(text("SET LOCAL enable_sort = off"))
        result = await self.session.execute(base_query)
        if restore_sort:
            await self.session.execute(text("SET LOCAL enable_sort = on"))
        documents = list(result.scalars().all())

        return documents, total

    async def count(
        self,
        where: dict[str, Any] | None = None,
        *,
        extra_where: ColumnElement | None = None,
    ) -> int:
        """Count documents matching filter.

        ``extra_where`` is ANDed in alongside the user-provided filters.
        """
        base_query = select(Document).where(Document.table_id == self.table.id)

        if where:
            base_query = _build_document_filters(base_query, where)

        if extra_where is not None:
            base_query = base_query.where(extra_where)

        return await self._filtered_count(base_query, _string_lookup(self.table.id, where, extra_where))

    async def count_by(
        self, group_by: str, where: dict[str, Any] | None, *, extra_where: ColumnElement,
    ) -> list[DocumentGroupCount]:
        """Group readable scalars using the text representation used by IN."""
        field = Document.data[group_by]
        key = field.astext
        # Bound the response even for a field containing large free-text values.
        # A NULL sentinel rejects the entire result instead of truncating keys.
        stmt = (
            select(case((func.octet_length(key) <= 1024, key)), func.count())
            .select_from(Document)
            .where(
                Document.table_id == self.table.id,
                extra_where,
                func.jsonb_typeof(field).in_(["string", "number", "boolean"]),
            )
            .group_by(key)
            .limit(1001)
        )
        if where:
            stmt = _build_document_filters(stmt, where)
            lookup = _string_lookup(self.table.id, where, extra_where)
            if lookup is not None and lookup.hint.active():
                stmt = lookup.apply(stmt)
        rows = (await self.session.execute(stmt)).all()
        if len(rows) > 1000:
            raise HTTPException(422, "More than 1000 groups. Narrow the filter.")
        if any(value is None for value, _ in rows):
            raise HTTPException(422, "Group values cannot exceed 1024 bytes.")
        return [DocumentGroupCount(value=value, count=count) for value, count in rows]


async def get_table_document(
    db: AsyncSession,
    table: Table,
    doc_id: str,
    user: UserPrincipal,
) -> DocumentPublic:
    """Fetch a single document, enforcing the ``read`` policy.

    Returns 404 for a missing row; denies with 403 (plus the shared deny
    audit + commit) when the read policy rejects the row.
    """
    repo = DocumentRepository(db, table)
    doc = await repo.get(doc_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found")
    await check_table_action_or_403("read", table, _row_from_doc(doc), user, db=db)
    from src.services.usage_metering import record_table_read

    await record_table_read(
        table.id, table.organization_id, table.solution_id, user.user_id, db=db
    )
    return DocumentPublic.model_validate(doc)


async def _prepare_table_read(
    db: AsyncSession, table: Table, user: UserPrincipal,
) -> tuple[UserPrincipal, TablePolicies, ColumnElement | None]:
    user = await policy_principal_at_target(db, user, table.organization_id)
    policies = await load_resolved_table_policies(table, db)
    await preresolve_for_policies(
        user,
        policies,
        db,
        table.organization_id,
        table.solution_id,
    )
    read_filter = compile_read_filter(policies, user)
    return user, policies, read_filter


async def query_table_documents(
    db: AsyncSession,
    table: Table,
    query_params: DocumentQuery,
    user: UserPrincipal,
) -> DocumentListResponse:
    """Query documents with policy-scoped read filtering.

    Returns an empty result when no read policy grants access (avoids
    leaking the table's existence to unauthorized callers).
    """
    user, policies, read_filter = await _prepare_table_read(db, table, user)
    if read_filter is None:
        # No rule grants read → empty result. Don't 403 to avoid leaking
        # the table's existence to unauthorized callers.
        await record_table_policy(
            db,
            table,
            policies,
            user,
            action="read",
            allowed=False,
            hidden=0,
            returned=0,
        )
        return DocumentListResponse(
            table_id=table.id,
            documents=[],
            total=0,
            limit=query_params.limit,
            offset=query_params.offset,
        )

    repo = DocumentRepository(db, table)
    documents, total = await repo.query(query_params, extra_where=read_filter)
    await record_table_policy(
        db,
        table,
        policies,
        user,
        action="read",
        allowed=True,
        hidden=0,
        returned=len(documents),
    )
    from src.services.usage_metering import record_table_read

    await record_table_read(
        table.id, table.organization_id, table.solution_id, user.user_id, db=db
    )
    return DocumentListResponse(
        table_id=table.id,
        documents=[DocumentPublic.model_validate(d) for d in documents],
        total=total,
        limit=query_params.limit,
        offset=query_params.offset,
    )


async def count_table_documents(
    db: AsyncSession,
    table: Table,
    user: UserPrincipal,
    where: dict[str, Any] | None = None,
    *,
    group_by: str | None = None,
) -> DocumentFilteredCountResponse | DocumentCountByResponse:
    """Apply the same read policy before either scalar or grouped aggregation."""
    user, policies, read_filter = await _prepare_table_read(db, table, user)
    allowed = read_filter is not None
    result: DocumentFilteredCountResponse | DocumentCountByResponse
    if group_by is None:
        count = 0 if read_filter is None else await DocumentRepository(db, table).count(
            where, extra_where=read_filter
        )
        result = DocumentFilteredCountResponse(table_id=table.id, count=count)
        returned = count
    else:
        groups = [] if read_filter is None else await DocumentRepository(db, table).count_by(
            group_by, where, extra_where=read_filter
        )
        result = DocumentCountByResponse(table_id=table.id, groups=groups)
        returned = len(groups)

    await record_table_policy(
        db, table, policies, user, action="read", allowed=allowed, hidden=0, returned=returned,
    )
    if allowed:
        from src.services.usage_metering import record_table_read

        await record_table_read(
            table.id, table.organization_id, table.solution_id, user.user_id, db=db
        )
    return result
