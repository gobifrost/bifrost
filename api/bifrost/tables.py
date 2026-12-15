"""
Tables SDK for Bifrost.

Provides Python API for table and document management (CRUD operations).

Every call rides the shared ``BifrostClient``: over the worker's private
Unix socket when the engine injected one, and over the network API
otherwise. Same path, body, bearer token, timeout, and error handling on
both transports; a local failure raises and never falls back to the
network API.

As of Gate C3b every table method — definitions (``create``/``list``/
``delete``), document reads (``get``/``query``/``count``), document
mutations (``insert``/``upsert``/``update``/``delete_document``), and the
batch writes (``insert_batch``/``upsert_batch``/``bulk_upsert``/
``delete_batch``) plus the auto-create-on-insert helper — uses those
ordinary HTTP routes.

All methods are async and must be awaited.
"""

from __future__ import annotations

import logging
from typing import Any, overload
from urllib.parse import urlencode

from .client import BifrostAPIError, get_client, raise_for_status_with_detail
from .models import (
    TableInfo,
    DocumentData,
    DocumentList,
    DocumentCountResult,
    BatchResult,
    BatchDeleteResult,
    BulkUpsertResult,
)
from ._context import resolve_scope, _execution_context, get_effective_solution

logger = logging.getLogger(__name__)

# Unresolved tables already reported, per execution, so a read repeated in a
# loop warns once in each run's log. Pooled worker processes outlive many
# runs, so only the most recent executions are remembered.
_REPORTED_EXECUTIONS_LIMIT = 256
_reported_unresolved_tables: dict[
    str | None, set[tuple[str, str | None, str | None]]
] = {}


def _current_context():
    """Return the active ExecutionContext, or None if not in a workflow execution."""
    return _execution_context.get()


def _raise_unresolved_dev_table(response, client) -> None:
    """Do not turn an unresolved local data-plane request into an empty table.

    The server deliberately uses the same 404 for missing and inaccessible
    tables. Keep that distinction private, and retain document-not-found
    behavior for individual row operations.
    """
    from bifrost.solution_dev.session import SolutionDevSession

    if isinstance(getattr(client, "_solution_dev_session", None), SolutionDevSession):
        raise BifrostAPIError(
            "404: Local Solution table request could not be resolved or authorized. "
            "Check the selected install, deployed table definition, and table policies; "
            "this response is not an empty table.",
            request=response.request,
            response=response,
        )


def _names_unresolved_table(response) -> bool:
    """Whether a 404 says the table, rather than a document, was not found.

    Table resolution answers ``Table '<ref>' not found`` for a table that does
    not exist or is outside the caller's reach; a missing row answers
    ``Document not found``.
    """
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        return False
    return (
        isinstance(detail, str)
        and detail.startswith("Table '")
        and detail.endswith("' not found")
    )


def _report_unresolved_table(
    operation: str,
    table: str,
    scope: str | None,
    solution: str | None,
    result: str,
) -> None:
    """Warn, once per table per execution, that a read found no such table.

    The read still returns its documented empty result; this only makes the
    miss visible. Like the server, it does not say whether the table is
    missing or inaccessible.
    """
    context = _current_context()
    execution = context.execution_id if context is not None else None
    reported = _reported_unresolved_tables.get(execution)
    if reported is None:
        if len(_reported_unresolved_tables) >= _REPORTED_EXECUTIONS_LIMIT:
            del _reported_unresolved_tables[next(iter(_reported_unresolved_tables))]
        reported = _reported_unresolved_tables[execution] = set()
    key = (table, scope, solution)
    if key in reported:
        return
    reported.add(key)
    logger.warning(
        "tables.%s: table %r was not found or is not accessible in %s%s; "
        "returning %s",
        operation,
        table,
        f"scope {scope!r}" if scope else "the default scope",
        f" (solution {solution!r})" if solution else "",
        result,
        # Attribute the record to the line that called tables.<operation>:
        # the engine keeps records from workflow code in the run's log.
        stacklevel=3,
    )


def _scope_query(scope: str | None, solution: str | None = None) -> str:
    """Build the ``?scope=...&solution=...`` querystring for REST table URLs.

    ``scope`` is the org scope (as before). ``solution`` is a per-call install
    ref (UUID or slug/name) that wins over the inherited ExecutionContext for
    this call only; unset → today's behavior (own install or _repo/).

    SPIKE: whenever the execution inherits an install, ``caller_solution=``
    attests it alongside, so a sealed target can tell own-calls
    (caller == target) from cross-install calls.
    """
    from ._context import get_caller_solution

    params: dict[str, str] = {}
    if scope:
        params["scope"] = scope
    solution_id = get_effective_solution(solution)
    if solution_id:
        params["solution"] = str(solution_id)
    caller = get_caller_solution()
    if caller:
        params["caller_solution"] = str(caller)
    return f"?{urlencode(params)}" if params else ""


def _has_solution_context() -> bool:
    ctx = _current_context()
    return bool(getattr(ctx, "solution_id", None)) if ctx is not None else False


def _resolve_batch_scope(scope: str | None) -> str | None:
    """Preserve caller-requested batch scopes, but leave inherited Solution scope implicit.

    Solution-owned global tables have no organization ID. Sending a workflow's
    inherited caller organization as an explicit scope makes the API correctly
    require an organization-owned table instead. An explicit caller scope keeps
    the normal SDK validation and server authorization checks.
    """
    if scope is None and _has_solution_context():
        return None
    return resolve_scope(scope)


def _validate_batch_document_limit(documents: list[dict[str, Any]]) -> None:
    if len(documents) > 1000:
        raise ValueError("table batch writes accept at most 1000 documents")


def _auto_create_allowed(explicit_solution: str | None) -> bool:
    """Whether a 404 may trigger loose auto-create-on-insert.

    Explicit per-call ``solution=`` targeting must never conjure a loose
    shared table when the target is missing/inaccessible (Codex review P2) —
    surface the 404 instead, same as inherited solution context does.
    """
    return not _has_solution_context() and explicit_solution is None


async def _ensure_table_exists(table: str, scope: str | None) -> None:
    """Create the table if it doesn't already exist (auto-create-on-insert).

    This used to live in the CLI handler (``_find_or_create_table_for_sdk``);
    moved here so the SDK and web UI share one document-write code path.
    Idempotent: a 409 from a concurrent creator is treated as success.

    Rides the shared ``BifrostClient`` exactly like the write that triggered
    it: over the worker's private Unix socket inside an engine child, and
    over the network API otherwise. A local attempt never falls back to
    HTTP.
    """
    client = get_client()
    response = await client.engine_request(
        "POST",
        f"/api/tables{_scope_query(scope)}",
        json={"name": table},
    )
    if response.status_code == 409:
        return
    raise_for_status_with_detail(response)


class tables:
    """
    Table and document management operations.

    Allows workflows to create tables and store/query documents.
    Every operation goes through the ordinary HTTP API endpoints, carried
    by the shared ``BifrostClient`` over the worker's private Unix socket
    inside an engine child and over the network otherwise; a local attempt
    never falls back to HTTP.

    All methods are async - await is required.

    Example:
        >>> from bifrost import tables
        >>> # Create a table
        >>> table = await tables.create("customers", table_schema={"type": "object"})
        >>> # Insert a document
        >>> doc = await tables.insert("customers", {"name": "Acme", "email": "info@acme.com"})
        >>> # Query with comparison operators
        >>> results = await tables.query(
        ...     "customers",
        ...     where={
        ...         "status": "active",
        ...         "revenue": {"gte": 10000},
        ...         "name": {"ilike": "%acme%"}
        ...     }
        ... )
        >>> for doc in results.documents:
        ...     print(doc.data)
    """

    # =========================================================================
    # Table Operations
    # =========================================================================

    @staticmethod
    async def create(
        name: str,
        description: str | None = None,
        table_schema: dict[str, Any] | None = None,
        scope: str | None = None,
        app: str | None = None,
    ) -> TableInfo:
        """
        Create a new table.

        Args:
            name: Table name (unique within scope)
            description: Optional table description
            table_schema: Optional JSON Schema for document validation
            scope: Organization scope override. Omit to use the execution
                context org. Pass an org UUID to target a specific org
                (provider orgs only). Pass None explicitly for global scope.
            app: Application UUID to scope table to a specific app

        Returns:
            TableInfo: Created table metadata

        Raises:
            RuntimeError: If not authenticated
            HTTPError: If table already exists (409) or other API error

        Example:
            >>> from bifrost import tables
            >>> table = await tables.create("customers")
            >>> app_table = await tables.create("app_data", app="app-uuid")
        """
        if _has_solution_context():
            raise RuntimeError(
                "Solution executions cannot create tables at runtime; declare tables in the solution manifest"
            )
        effective_scope = resolve_scope(scope)
        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise. A local attempt never falls back to HTTP.
        client = get_client()
        response = await client.engine_request(
            "POST",
            "/api/sdk/tables/create",
            json={
                "name": name,
                "description": description,
                "table_schema": table_schema,
                "scope": effective_scope,
                "app": app,
            },
        )
        raise_for_status_with_detail(response)
        return TableInfo.model_validate(response.json())

    @staticmethod
    async def list(
        scope: str | None = None,
        app: str | None = None,
    ) -> list[TableInfo]:
        """
        List all tables in the current scope.

        Args:
            scope: Organization scope override. Omit to use the execution
                context org (includes global tables via cascade).
                Pass an org UUID to target a specific org (provider orgs only).
                Pass None explicitly for global scope only.
            app: Filter by application UUID

        Returns:
            list[TableInfo]: List of table metadata

        Raises:
            RuntimeError: If not authenticated

        Example:
            >>> from bifrost import tables
            >>> all_tables = await tables.list()
            >>> app_tables = await tables.list(app="app-uuid")
        """
        effective_scope = resolve_scope(scope)
        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise. A local attempt never falls back to HTTP.
        client = get_client()
        response = await client.engine_request(
            "POST",
            "/api/sdk/tables/list",
            json={
                "scope": effective_scope,
                "app": app,
            },
        )
        raise_for_status_with_detail(response)
        return [TableInfo.model_validate(t) for t in response.json()]

    @staticmethod
    async def delete(
        table_id: str,
    ) -> bool:
        """
        Delete a table and all its documents.

        Args:
            table_id: Table UUID

        Returns:
            bool: True if deleted successfully

        Raises:
            RuntimeError: If not authenticated
            HTTPError: If table not found (404)

        Example:
            >>> from bifrost import tables
            >>> await tables.delete("table-uuid-here")
        """
        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise (a missing table raises, like before). A local attempt
        # never falls back to HTTP.
        client = get_client()
        response = await client.engine_request(
            "DELETE",
            f"/api/tables/{table_id}",
        )
        raise_for_status_with_detail(response)
        return True

    # =========================================================================
    # Document Operations
    # =========================================================================

    @staticmethod
    async def insert(
        table: str,
        data: dict[str, Any],
        id: str | None = None,
        scope: str | None = None,
        created_by: str | None = None,
        solution: str | None = None,
    ) -> DocumentData:
        """
        Insert a document into a table.

        Auto-creates the table on the first write (404 → POST /api/tables → retry).

        Args:
            table: Table name or UUID.
            data: Document data (JSON-serializable dict).
            id: Document ID (user-provided key). If not provided, a UUID is
                auto-generated server-side.
            scope: Organization scope. Defaults to the execution context org.
            created_by: Override attribution. Engine and platform-admin
                callers only. Defaults to the workflow's calling user.

        Returns:
            DocumentData: Created document with ID and timestamps.

        Example:
            >>> from bifrost import tables
            >>> doc = await tables.insert("customers", {"name": "Acme Corp"})
            >>> doc = await tables.insert("customers", id="acme-001", data={...})
        """
        if created_by is None:
            ctx = _current_context()
            if ctx is not None and getattr(ctx, "user_id", None) is not None:
                created_by = str(ctx.user_id)
        effective_scope = resolve_scope(scope)
        body: dict[str, Any] = {"data": data, "id": id}
        if created_by is not None:
            body["created_by"] = created_by

        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise. A local attempt never falls back to HTTP.
        client = get_client()
        url = f"/api/tables/{table}/documents{_scope_query(effective_scope, solution)}"
        response = await client.engine_request("POST", url, json=body)
        if response.status_code == 404 and _auto_create_allowed(solution):
            # Table doesn't exist — auto-create then retry.
            await _ensure_table_exists(table, effective_scope)
            response = await client.engine_request("POST", url, json=body)
        raise_for_status_with_detail(response)
        return DocumentData.model_validate(response.json())

    @staticmethod
    async def upsert(
        table: str,
        id: str,
        data: dict[str, Any],
        scope: str | None = None,
        created_by: str | None = None,
        updated_by: str | None = None,
    ) -> DocumentData:
        """
        Upsert (create or replace) a document atomically by id.

        Auto-creates the table on the first write. On conflict the JSONB
        ``data`` column is **replaced**, not merged — use ``update`` for
        partial updates with merge semantics.

        Args:
            table: Table name or UUID.
            id: Document ID (the upsert conflict key — required).
            data: Document data (JSON-serializable dict).
            scope: Organization scope.
            created_by: Override attribution on insert. Engine/admin only.
            updated_by: Override attribution on insert and update. Engine/admin only.

        Returns:
            DocumentData: Created or updated document.

        Example:
            >>> doc = await tables.upsert("employees", id="john@example.com",
            ...                            data={"name": "John Doe"})
        """
        ctx = _current_context()
        if created_by is None and ctx is not None and getattr(ctx, "user_id", None) is not None:
            created_by = str(ctx.user_id)
        if updated_by is None and ctx is not None and getattr(ctx, "user_id", None) is not None:
            updated_by = str(ctx.user_id)
        effective_scope = resolve_scope(scope)
        body: dict[str, Any] = {"id": id, "data": data}
        if created_by is not None:
            body["created_by"] = created_by
        if updated_by is not None:
            body["updated_by"] = updated_by

        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise, with the same auto-create-once retry outside a
        # Solution. A local attempt never falls back to HTTP.
        client = get_client()
        url = f"/api/tables/{table}/documents/upsert{_scope_query(effective_scope)}"
        response = await client.engine_request(
            "POST", url, json=body, retry_transient=True
        )
        if response.status_code == 404 and not _has_solution_context():
            await _ensure_table_exists(table, effective_scope)
            response = await client.engine_request(
                "POST", url, json=body, retry_transient=True
            )
        raise_for_status_with_detail(response)
        return DocumentData.model_validate(response.json())

    @staticmethod
    async def get(
        table: str,
        doc_id: str,
        scope: str | None = None,
        solution: str | None = None,
    ) -> DocumentData | None:
        """
        Get a document by ID.

        Rides the shared client's engine-local transport inside an engine
        child and the network API elsewhere; the endpoint applies the same
        resolution and read policy either way.

        Args:
            table: Table name or UUID.
            doc_id: Document ID.
            scope: Organization scope.
            solution: Target solution install (UUID or slug/name) in the
                resolved scope. Unset → own install or _repo/. Per-call only.

        Returns:
            DocumentData if found, None if not found. A table that does not
            exist or is outside the caller's reach also returns None and
            logs a warning, once per table per execution.

        Example:
            >>> doc = await tables.get("customers", "acme-001")
        """
        effective_scope = resolve_scope(scope)
        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise; the endpoint applies the same read policy either way.
        # A local attempt never falls back to HTTP.
        client = get_client()
        response = await client.engine_request(
            "GET",
            f"/api/tables/{table}/documents/{doc_id}{_scope_query(effective_scope, solution)}",
        )
        if response.status_code == 404:
            if _names_unresolved_table(response):
                _report_unresolved_table("get", table, effective_scope, solution, "None")
            return None
        raise_for_status_with_detail(response)
        data = response.json()
        if data is None:
            return None
        return DocumentData.model_validate(data)

    @staticmethod
    async def update(
        table: str,
        doc_id: str,
        data: dict[str, Any],
        scope: str | None = None,
        updated_by: str | None = None,
    ) -> DocumentData | None:
        """
        Update a document (partial update, merges with existing data).

        Args:
            table: Table name or UUID.
            doc_id: Document ID.
            data: Fields to update (merged with the existing JSONB data).
            scope: Organization scope.
            updated_by: Override attribution. Engine and platform-admin only.

        Returns:
            DocumentData if updated, None if not found.

        Example:
            >>> doc = await tables.update("customers", "acme-001", {"status": "inactive"})
        """
        if updated_by is None:
            ctx = _current_context()
            if ctx is not None and getattr(ctx, "user_id", None) is not None:
                updated_by = str(ctx.user_id)
        effective_scope = resolve_scope(scope)
        body: dict[str, Any] = {"data": data}
        if updated_by is not None:
            body["updated_by"] = updated_by
        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise (a missing table or row maps to None). A local attempt
        # never falls back to HTTP.
        client = get_client()
        response = await client.engine_request(
            "PATCH",
            f"/api/tables/{table}/documents/{doc_id}{_scope_query(effective_scope)}",
            json=body,
            retry_transient=True,
        )
        if response.status_code == 404:
            return None
        raise_for_status_with_detail(response)
        result = response.json()
        if result is None:
            return None
        return DocumentData.model_validate(result)

    @staticmethod
    async def delete_document(
        table: str,
        doc_id: str,
        scope: str | None = None,
    ) -> bool:
        """
        Delete a document.

        Args:
            table: Table name or UUID.
            doc_id: Document ID.
            scope: Organization scope.

        Returns:
            bool: True if deleted, False if not found.

        Example:
            >>> deleted = await tables.delete_document("customers", "acme-001")
        """
        effective_scope = resolve_scope(scope)
        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise (a missing table or row maps to False). A local attempt
        # never falls back to HTTP.
        client = get_client()
        response = await client.engine_request(
            "DELETE",
            f"/api/tables/{table}/documents/{doc_id}{_scope_query(effective_scope)}",
        )
        if response.status_code == 404:
            return False
        raise_for_status_with_detail(response)
        return True

    # =========================================================================
    # Batch Document Operations
    # =========================================================================

    @staticmethod
    async def insert_batch(
        table: str,
        documents: list[dict[str, Any]],
        scope: str | None = None,
        created_by: str | None = None,
    ) -> BatchResult:
        """
        Batch insert multiple documents into a table.

        Auto-creates the table on the first write. All-or-nothing on policy
        denials: a single denied row fails the whole batch with 403.

        Args:
            table: Table name or UUID.
            documents: List of documents to insert. Each dict can be:
                - A raw data dict (ID will be auto-generated)
                - A dict with "id" and "data" keys for explicit ID control
            scope: Organization scope.
            created_by: Override attribution applied to every item.
                Engine and platform-admin only.

        Returns:
            BatchResult: Inserted documents and count.

        Example:
            >>> result = await tables.insert_batch("customers", [
            ...     {"name": "Acme Corp", "status": "active"},
            ...     {"id": "beta-001", "data": {"name": "Beta Inc"}},
            ... ])
        """
        return await tables._batch_write(
            table=table,
            documents=documents,
            scope=scope,
            upsert=False,
            created_by=created_by,
            updated_by=None,
        )

    @staticmethod
    async def upsert_batch(
        table: str,
        documents: list[dict[str, Any]],
        scope: str | None = None,
        created_by: str | None = None,
        updated_by: str | None = None,
    ) -> BatchResult:
        """
        Batch upsert (create or update on conflict) multiple documents.

        Auto-creates the table on the first write. Each document must have
        an "id" and "data" key. All-or-nothing on policy denials.

        Args:
            table: Table name or UUID.
            documents: List of dicts, each with "id" (str) and "data" (dict).
            scope: Organization scope.
            created_by: Override attribution on insert paths. Engine/admin only.
            updated_by: Override attribution on insert and update paths.
                Engine/admin only.

        Returns:
            BatchResult: Inserted/updated documents and count.

        Example:
            >>> result = await tables.upsert_batch("employees", [
            ...     {"id": "john@co.com", "data": {"name": "John"}},
            ...     {"id": "jane@co.com", "data": {"name": "Jane"}},
            ... ])
        """
        return await tables._batch_write(
            table=table,
            documents=documents,
            scope=scope,
            upsert=True,
            created_by=created_by,
            updated_by=updated_by,
        )

    @staticmethod
    async def bulk_upsert(
        table: str,
        documents: list[dict[str, Any]],
        scope: str | None = None,
        created_by: str | None = None,
        updated_by: str | None = None,
        conflict_retries: int = 2,
    ) -> BulkUpsertResult:
        """
        Bulk upsert explicit-id documents with full replacement semantics.

        This privileged ingestion method uses the canonical count-only
        ``POST /documents/batch`` route with replacement upsert semantics. Each
        document must have ``id`` and ``data`` keys. The server rejects
        duplicate IDs.

        Args:
            table: Table name or UUID.
            documents: List of dicts, each with "id" (str) and "data" (dict).
            scope: Organization scope.
            created_by: Override attribution on inserted rows.
            updated_by: Override attribution on inserted and updated rows.
            conflict_retries: Number of bounded retries when the server detects
                a concurrent insert between policy preflight and the guarded
                upsert statement.

        Returns:
            BulkUpsertResult: Count of rows inserted or updated.
        """
        _validate_batch_document_limit(documents)
        ctx = _current_context()
        if created_by is None and ctx is not None and getattr(ctx, "user_id", None) is not None:
            created_by = str(ctx.user_id)
        if updated_by is None and ctx is not None and getattr(ctx, "user_id", None) is not None:
            updated_by = str(ctx.user_id)
        effective_scope = _resolve_batch_scope(scope)

        items: list[dict[str, Any]] = []
        for doc in documents:
            item: dict[str, Any] = {"id": doc["id"], "data": doc["data"]}
            if created_by is not None:
                item["created_by"] = created_by
            if updated_by is not None:
                item["updated_by"] = updated_by
            items.append(item)

        # The shared BifrostClient carries each attempt over the worker's
        # private Unix socket when the engine injected one, and over the
        # network otherwise, with the same bounded 409-retry and
        # auto-create-once behavior. A local attempt never falls back to
        # HTTP.
        client = get_client()
        url = f"/api/tables/{table}/documents/batch{_scope_query(effective_scope)}"
        body = {
            "documents": items,
            "write_mode": "replace_upsert",
            "return_documents": False,
        }
        attempts = max(0, conflict_retries) + 1
        ensured_table = False
        response = None
        for attempt in range(attempts):
            response = await client.engine_request("POST", url, json=body)
            if response.status_code == 404 and not _has_solution_context() and not ensured_table:
                await _ensure_table_exists(table, effective_scope)
                ensured_table = True
                response = await client.engine_request("POST", url, json=body)
            if response.status_code != 409 or attempt == attempts - 1:
                break
        assert response is not None
        raise_for_status_with_detail(response)
        body = response.json()
        return BulkUpsertResult(count=body["inserted"])

    @staticmethod
    async def _batch_write(
        table: str,
        documents: list[dict[str, Any]],
        scope: str | None,
        upsert: bool,
        created_by: str | None,
        updated_by: str | None,
    ) -> BatchResult:
        """Shared insert+upsert batch path against ``POST /documents/batch``.

        404 → auto-create table → retry once. The created_by/updated_by
        override is applied per-item so the engine can attribute writes to
        the workflow's calling user.
        """
        _validate_batch_document_limit(documents)
        ctx = _current_context()
        if created_by is None and ctx is not None and getattr(ctx, "user_id", None) is not None:
            created_by = str(ctx.user_id)
        if upsert and updated_by is None and ctx is not None and getattr(ctx, "user_id", None) is not None:
            updated_by = str(ctx.user_id)
        effective_scope = _resolve_batch_scope(scope)

        items: list[dict[str, Any]] = []
        for doc in documents:
            if "data" in doc and isinstance(doc["data"], dict):
                item: dict[str, Any] = {"id": doc.get("id"), "data": doc["data"]}
            else:
                item = {"id": None, "data": doc}
            if created_by is not None:
                item["created_by"] = created_by
            if upsert and updated_by is not None:
                item["updated_by"] = updated_by
            items.append(item)

        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise, with the same auto-create-once retry outside a
        # Solution. A local attempt never falls back to HTTP.
        req_body: dict[str, Any] = {"documents": items, "upsert": upsert}
        client = get_client()
        url = f"/api/tables/{table}/documents/batch{_scope_query(effective_scope)}"
        retry_transient = upsert and all(item["id"] for item in items)
        response = await client.engine_request(
            "POST", url, json=req_body, retry_transient=retry_transient
        )
        if response.status_code == 404 and not _has_solution_context():
            await _ensure_table_exists(table, effective_scope)
            response = await client.engine_request(
                "POST", url, json=req_body, retry_transient=retry_transient
            )
        raise_for_status_with_detail(response)
        body = response.json()
        return BatchResult(
            documents=[DocumentData.model_validate(d) for d in body.get("documents", [])],
            count=body["inserted"],
        )

    @staticmethod
    async def delete_batch(
        table: str,
        doc_ids: list[str],
        scope: str | None = None,
    ) -> BatchDeleteResult:
        """
        Batch delete multiple documents by ID.

        Non-existent IDs are silently skipped. All-or-nothing on policy
        denials: a single denied id fails the whole batch with 403.

        Args:
            table: Table name or UUID.
            doc_ids: List of document IDs to delete.
            scope: Organization scope.

        Returns:
            BatchDeleteResult: Deleted IDs and count.

        Example:
            >>> result = await tables.delete_batch("customers", ["acme-001", "beta-001"])
        """
        effective_scope = _resolve_batch_scope(scope)
        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise (a missing table maps to an empty result). A local
        # attempt never falls back to HTTP.
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/tables/{table}/documents/batch-delete{_scope_query(effective_scope)}",
            json={"ids": doc_ids},
        )
        if response.status_code == 404:
            return BatchDeleteResult(deleted_ids=[], count=0)
        raise_for_status_with_detail(response)
        body = response.json()
        return BatchDeleteResult(
            deleted_ids=body.get("deleted_ids", []),
            count=body["deleted"],
        )

    @staticmethod
    async def query(
        table: str,
        where: dict[str, Any] | None = None,
        order_by: str | None = None,
        order_dir: str = "asc",
        limit: int = 100,
        offset: int = 0,
        scope: str | None = None,
        after_document_id: str | None = None,
        document_id_prefix: str | None = None,
        skip_count: bool = False,
        document_ids: list[str] | None = None,
        solution: str | None = None,
    ) -> DocumentList:
        """
        Query documents with filtering and pagination.

        Supports advanced filter operators:
        - Simple equality: {"status": "active"}
        - Comparison: {"amount": {"gt": 100, "lte": 1000}}
        - LIKE patterns: {"name": {"contains": "acme"}}
        - IN lists: {"category": {"in_": ["a", "b"]}}
        - NULL checks: {"deleted_at": {"is_null": True}}

        Numeric range operands match only JSON numbers; string range operands
        retain text comparison (including ISO timestamp strings). Field filters
        and ordering may scan/sort the table's documents without a matching
        index; document_id_prefix can bound candidate IDs, but a small limit
        alone does not bound scan cost. Prefix reads use document-ID ordering
        and cannot combine with order_by. Authorization still scopes visible rows.

        Args:
            table: Table name or UUID.
            where: Filter conditions with optional operators.
            order_by: JSONB field to order by. Numbers sort numerically before
                other values ascending; other values use text ordering.
                Null/missing values sort last ascending, first descending.
            order_dir: "asc" or "desc".
            limit: Maximum documents to return (default 100).
            offset: Number of documents to skip.
            scope: Organization scope.
            after_document_id: Exclusive cursor over the actual document ID.
                Activates ascending document-ID ordering. Pass an empty string
                to begin an unbounded document-ID scan.
            document_id_prefix: Restrict results to actual document IDs with
                this prefix. Activates ascending document-ID ordering.
            skip_count: Skip the matching count query and return ``total=-1``.
            document_ids: Up to 1000 actual document IDs to match. Duplicates
                have set semantics; an empty list returns no documents. ANDed
                with other filters. Results follow normal query ordering and
                pagination rather than input order.
            solution: Target solution install (UUID or slug/name) in the
                resolved scope. Unset → own install or _repo/. Per-call only.

        Returns:
            DocumentList: Query results with documents, total count, and
            pagination info. Returns an empty list, and logs a warning once per
            table per execution, if the table doesn't exist or is outside the
            caller's reach,
            except in Solution development where an unresolved table raises.

        Example:
            >>> results = await tables.query("customers", where={"status": "active"})
        """
        effective_scope = resolve_scope(scope)
        # The shared BifrostClient carries this over the worker's private
        # Unix socket when the engine injected one, and over the network
        # otherwise. The endpoint validates the same ``DocumentQuery`` DTO
        # and runs the same read service. A local attempt never falls back
        # to HTTP.
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/tables/{table}/documents/query{_scope_query(effective_scope, solution)}",
            json={
                "where": where,
                "order_by": order_by,
                "order_dir": order_dir,
                "limit": limit,
                "offset": offset,
                "after_document_id": after_document_id,
                "document_id_prefix": document_id_prefix,
                "skip_count": skip_count,
                "document_ids": document_ids,
            },
            retry_transient=True,
        )
        if response.status_code == 404:
            # This route answers 404 only when the table does not resolve.
            _raise_unresolved_dev_table(response, client)
            _report_unresolved_table(
                "query", table, effective_scope, solution, "no documents"
            )
            return DocumentList(documents=[], total=0, limit=limit, offset=offset)
        raise_for_status_with_detail(response)
        return DocumentList.model_validate(response.json())

    @staticmethod
    @overload
    async def count(
        table: str,
        where: dict[str, Any] | None = None,
        scope: str | None = None,
        *,
        group_by: None = None,
    ) -> int:
        """Return the exact number of matching documents the caller can read."""

    @staticmethod
    @overload
    async def count(
        table: str,
        where: dict[str, Any] | None = None,
        scope: str | None = None,
        *,
        group_by: str,
    ) -> DocumentCountResult:
        """Return matching counts grouped by the requested field."""

    @staticmethod
    async def count(
        table: str,
        where: dict[str, Any] | None = None,
        scope: str | None = None,
        *,
        group_by: str | None = None,
    ) -> int | DocumentCountResult:
        """
        Count documents in a table, optionally with filtering or grouping.

        Args:
            table: Table name or UUID.
            where: Filter conditions (same operators as ``query``).
            scope: Organization scope.
            group_by: Field name to group matching documents by. When given,
                returns a ``DocumentCountResult`` instead of an integer.

        Returns:
            int: Number of matching documents. Returns 0 if the table
                doesn't exist, unless ``group_by`` is set.
            DocumentCountResult: Per-value counts when ``group_by`` is set.

        Example:
            >>> total = await tables.count("customers")
            >>> active = await tables.count("customers", where={"status": "active"})
            >>> statuses = await tables.count("customers", group_by="status")
        """
        effective_scope = resolve_scope(scope)
        if where is None and group_by is None:
            # Unfiltered count: GET /count returns only the total.
            # The shared BifrostClient carries this over the worker's
            # private Unix socket when the engine injected one, and over
            # the network otherwise. A local attempt never falls back to
            # HTTP.
            client = get_client()
            response = await client.engine_request(
                "GET",
                f"/api/tables/{table}/documents/count{_scope_query(effective_scope)}",
            )
            if response.status_code == 404:
                _raise_unresolved_dev_table(response, client)
                return 0
            raise_for_status_with_detail(response)
            return response.json()["count"]

        body: dict[str, Any] = {}
        if where is not None:
            body["where"] = where
        if group_by is not None:
            body["group_by"] = group_by
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/tables/{table}/documents/count{_scope_query(effective_scope)}",
            json=body,
        )
        if response.status_code == 404 and group_by is None:
            _raise_unresolved_dev_table(response, client)
            return 0
        raise_for_status_with_detail(response)
        if group_by is None:
            return response.json()["count"]
        return DocumentCountResult.model_validate(response.json())
