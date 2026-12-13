"""Shared business service for SDK knowledge operations.

Single implementation used by the HTTP handlers serving SDK callers
(``POST/GET /api/sdk/knowledge/*`` in ``api/src/routers/cli.py``), reached
both by external SDK/CLI callers and by workflow children over the
worker-local engine socket (``api/src/services/execution/worker_sdk_http.py``).

The HTTP edge resolves direct callers from current authorization facts,
rejects direct external credentials, and validates child scopes against the
original run user's reach. Explicitly powered runtime calls are evaluated as
runtime authority. ``created_by`` remains the authenticated acting user,
never a child-provided claim. The child holds no DB connection; it reaches
the parent over the engine socket, with no fallback to the network API on
local failure.

Transaction note (explicit): the single-session calls below
(``store_*``/``search_*``) acquire an embedder and repository on the
caller's session and hold that session across embedding network I/O. The
store calls commit exactly once; the reads do not commit; a pre-commit
embedding failure rolls back and leaves no rows.

All failures raise :class:`SDKKnowledgeError` (transport-neutral); the
HTTP adapter maps them to ``HTTPException`` preserving the exact
historical status and detail, and worker-local calls read the same HTTP
status/detail over the engine socket (the Python facade maps that 404 to
``None``).
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from shared.knowledge_images import (
    InvalidKnowledgeImage,
    KnowledgeVisionUnavailable,
    resolve_knowledge_vision,
)
from shared.models import KnowledgeImageInputs
from shared.scope_resolver import RequestedScope, ScopeNotAllowed, UNSET, resolve_effective_scope
from src.core.log_safety import log_safe, log_safe_exception
from src.services.authorization.enforce import (
    Caller,
    external_credential_restrictions,
)

import src.repositories.knowledge as knowledge_repo_module
import src.services.embeddings.factory as embeddings_factory_module
from src.services.embeddings.base import BaseEmbeddingClient

logger = logging.getLogger(__name__)


class SDKKnowledgeError(Exception):
    """SDK knowledge failure with an HTTP-style status.

    Raised by the shared service so the HTTP handler (``HTTPException``)
    and callers reached over the worker-local engine socket read the same status/detail.
    """

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class KnowledgeAuthorizationError(Exception):
    """Authorization or scope failure shared by knowledge HTTP adapters."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def require_direct_knowledge_access(caller: Caller) -> None:
    """Reject direct external callers while admitting explicitly powered runs."""
    if external_credential_restrictions(caller):
        raise KnowledgeAuthorizationError(
            403,
            "External users cannot access the knowledge store directly",
        )


def resolve_knowledge_scope(scope: str | None, *, caller: Caller) -> UUID | None:
    """Parse a knowledge scope and constrain it to the original user's reach."""
    if scope is None or scope == "":
        requested: RequestedScope = UNSET
    elif scope == "global":
        requested = None
    else:
        try:
            requested = UUID(scope)
        except ValueError:
            raise KnowledgeAuthorizationError(
                422,
                f"scope must be 'global', a UUID, or null; got {scope!r}",
            ) from None
    try:
        return resolve_effective_scope(caller=caller, requested_scope=requested)
    except ScopeNotAllowed as exc:
        raise KnowledgeAuthorizationError(403, str(exc)) from None


def _search_result_dict(doc: Any) -> dict[str, Any]:
    """JSON-serializable ``CLIKnowledgeDocumentResponse`` shape for search."""
    return {
        "id": doc.id,
        "namespace": doc.namespace,
        "content": doc.content,
        "metadata": doc.metadata,
        "score": doc.score,
        "organization_id": doc.organization_id,
        "key": doc.key,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
    }


def _stored_result_dict(doc: Any) -> dict[str, Any]:
    """JSON-serializable ``CLIKnowledgeDocumentResponse`` shape for get."""
    return {
        "id": doc.id,
        "namespace": doc.namespace,
        "content": doc.content,
        "metadata": doc.metadata,
        "score": None,
        "organization_id": doc.organization_id,
        "key": doc.key,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
    }


async def get_knowledge_write_embedder(
    session: AsyncSession, images: KnowledgeImageInputs | None
) -> BaseEmbeddingClient:
    """Resolve the embedder while prioritizing the image configuration error."""
    try:
        return await embeddings_factory_module.get_embedding_client(session)
    except ValueError:
        if images:
            # Keep the documented missing-vision error even when both model
            # assignments are absent. No provider is called in this branch.
            await resolve_knowledge_vision(session)
        raise


async def store_knowledge_document(
    session: AsyncSession,
    *,
    content: str,
    namespace: str = "default",
    key: str | None = None,
    metadata: dict[str, Any] | None = None,
    org_id: UUID | None,
    created_by: UUID | None,
    images: KnowledgeImageInputs | None = None,
) -> dict[str, Any]:
    """Store one document: chunk, embed, upsert, commit.

    Args:
        session: Short-lived parent/HTTP database session.
        content: Text content to store and embed.
        namespace: Namespace for organization.
        key: Optional user-provided key for upserts.
        metadata: Optional metadata dict.
        org_id: Already-resolved effective scope (None for global).
        created_by: Parent-derived actor identity for audit.

    Returns:
        ``{"id": ...}`` carrying the first physical chunk ID.

    Raises:
        SDKKnowledgeError: 503 when embedding is unconfigured, 500
            otherwise. Details match the historical handler.
    """
    try:
        # NOTE: attribute access at call time (not a top-level
        # from-import) keeps both seams patchable for every entry point.
        embedder = await get_knowledge_write_embedder(session, images)
        repo = knowledge_repo_module.KnowledgeRepository(session, org_id=org_id)
        doc_ids = await repo.store_chunked(
            content=content,
            namespace=namespace,
            key=key,
            metadata=metadata,
            created_by=created_by,
            embedder=embedder,
            **({"images": images} if images else {}),
        )
        doc_id = doc_ids[0]

        await session.commit()
        from src.services.usage_metering import record_resource_activity

        await record_resource_activity(
            resource_type="knowledge_namespace", resource_id=namespace,
            organization_id=org_id, kind="write", actor_id=created_by,
        )

        logger.info(
            f"CLI knowledge store: namespace={log_safe(namespace)}, "
            f"key={log_safe(key)}, doc_id={doc_id}"
        )

        return {"id": doc_id}
    except InvalidKnowledgeImage as e:
        await session.rollback()
        raise SDKKnowledgeError(422, str(e)) from None
    except (KnowledgeVisionUnavailable, ValueError) as e:
        await session.rollback()
        raise SDKKnowledgeError(503, str(e)) from None
    except Exception as e:
        await session.rollback()
        log_safe_exception(logger, f"CLI knowledge store failed: {log_safe(e)}")
        raise SDKKnowledgeError(500, f"Knowledge store failed: {str(e)}") from None


async def store_many_knowledge_documents(
    session: AsyncSession,
    *,
    documents: list[dict[str, Any]],
    namespace: str = "default",
    org_id: UUID | None,
    created_by: UUID | None,
) -> dict[str, Any]:
    """Store many documents with one embedder, one repository, one commit.

    Documents are processed sequentially; the single commit lands after
    every document is flushed, so a failure before that commit rolls back
    all prior flushed rows. A document missing ``content`` fails with the
    historical generic 500 (no new DTO validation in this stage).

    Args:
        session: Short-lived parent/HTTP database session.
        documents: Document dicts with ``content`` plus optional ``key``
            and ``metadata``.
        namespace: Namespace shared by all documents.
        org_id: Already-resolved effective scope (None for global).
        created_by: Parent-derived actor identity for audit.

    Returns:
        ``{"ids": [...]}`` with one first-chunk ID per document.

    Raises:
        SDKKnowledgeError: 503 when embedding is unconfigured, 500
            otherwise. Details match the historical handler.
    """
    try:
        # One embedder and one repository for all documents — matches the
        # historical handler exactly.
        embedder = await embeddings_factory_module.get_embedding_client(session)
        repo = knowledge_repo_module.KnowledgeRepository(session, org_id=org_id)
        doc_ids = []
        for doc in documents:
            inserted_ids = await repo.store_chunked(
                content=doc["content"],
                namespace=namespace,
                key=doc.get("key"),
                metadata=doc.get("metadata"),
                created_by=created_by,
                embedder=embedder,
            )
            doc_ids.append(inserted_ids[0])

        await session.commit()
        from src.services.usage_metering import record_resource_activity

        await record_resource_activity(
            resource_type="knowledge_namespace", resource_id=namespace,
            organization_id=org_id, kind="write", actor_id=created_by,
        )

        logger.info(
            f"CLI knowledge store-many: namespace={log_safe(namespace)}, "
            f"count={len(doc_ids)}"
        )

        return {"ids": doc_ids}
    except ValueError as e:
        await session.rollback()
        raise SDKKnowledgeError(503, str(e)) from None
    except Exception as e:
        await session.rollback()
        log_safe_exception(logger, f"CLI knowledge store-many failed: {log_safe(e)}")
        raise SDKKnowledgeError(500, f"Knowledge store failed: {str(e)}") from None


async def search_knowledge_documents(
    session: AsyncSession,
    *,
    query: str,
    namespace: list[str],
    limit: int = 5,
    min_score: float | None = None,
    metadata_filter: dict[str, Any] | None = None,
    fallback: bool = True,
    org_id: UUID | None,
) -> list[dict[str, Any]]:
    """Hybrid-search knowledge documents (no commit).

    The query is embedded exactly once; the repository fuses lexical and
    vector rankings.

    Args:
        session: Short-lived parent/HTTP database session.
        query: Search query text (embedded once here).
        namespace: Namespace(s) to search.
        limit: Maximum results.
        min_score: Minimum similarity score (0-1).
        metadata_filter: Filter by metadata fields.
        fallback: If True, also search global scope.
        org_id: Already-resolved effective scope (None for global).

    Returns:
        ``CLIKnowledgeDocumentResponse`` shapes as plain dicts (the
        caller builds the DTOs).

    Raises:
        SDKKnowledgeError: 503 when embedding is unconfigured, 500
            otherwise. Details match the historical handler.
    """
    try:
        embedder = await embeddings_factory_module.get_embedding_client(session)
        query_embedding = await embedder.embed_single(query, purpose="query")

        repo = knowledge_repo_module.KnowledgeRepository(session, org_id=org_id)
        results = await repo.search(
            query_embedding=query_embedding,
            namespace=namespace,
            query_text=query,
            limit=limit,
            min_score=min_score,
            metadata_filter=metadata_filter,
            fallback=fallback,
        )
        from src.services.usage_metering import record_knowledge_search

        for namespace_name in namespace:
            await record_knowledge_search(
                namespace_name, org_id, None,
                matched=any(result.namespace == namespace_name for result in results),
            )

        logger.info(
            f"CLI knowledge search: query={log_safe(query[:50])}..., "
            f"results={len(results)}"
        )

        return [_search_result_dict(doc) for doc in results]
    except ValueError as e:
        raise SDKKnowledgeError(503, str(e)) from None
    except SDKKnowledgeError:
        raise
    except Exception as e:
        log_safe_exception(logger, f"CLI knowledge search failed: {log_safe(e)}")
        raise SDKKnowledgeError(500, f"Knowledge search failed: {str(e)}") from None


async def delete_knowledge_document(
    session: AsyncSession,
    *,
    key: str,
    namespace: str = "default",
    org_id: UUID | None,
) -> dict[str, Any]:
    """Delete one document by key in the exact resolved scope.

    Args:
        session: Short-lived parent/HTTP database session.
        key: Document key.
        namespace: Namespace.
        org_id: Already-resolved effective scope (None for global).

    Returns:
        ``{"deleted": bool}``.

    Raises:
        SDKKnowledgeError: 500 on failure. Details match the historical
            handler.
    """
    try:
        repo = knowledge_repo_module.KnowledgeRepository(session, org_id=org_id)
        deleted = await repo.delete_by_key(key=key, namespace=namespace)

        await session.commit()
        if deleted:
            from src.services.usage_metering import record_resource_activity

            await record_resource_activity(
                resource_type="knowledge_namespace", resource_id=namespace,
                organization_id=org_id, kind="write",
            )

        logger.info(
            f"CLI knowledge delete: namespace={log_safe(namespace)}, "
            f"key={log_safe(key)}, deleted={deleted}"
        )

        return {"deleted": deleted}
    except Exception as e:
        await session.rollback()
        log_safe_exception(logger, f"CLI knowledge delete failed: {log_safe(e)}")
        raise SDKKnowledgeError(500, f"Knowledge delete failed: {str(e)}") from None


async def delete_knowledge_namespace(
    session: AsyncSession,
    *,
    namespace: str,
    org_id: UUID | None,
) -> dict[str, Any]:
    """Delete every document in a namespace in the exact resolved scope.

    Args:
        session: Short-lived parent/HTTP database session.
        namespace: Namespace to delete.
        org_id: Already-resolved effective scope (None for global).

    Returns:
        ``{"deleted_count": int}``.

    Raises:
        SDKKnowledgeError: 500 on failure. Details match the historical
            handler.
    """
    try:
        repo = knowledge_repo_module.KnowledgeRepository(session, org_id=org_id)
        deleted_count = await repo.delete_namespace(namespace=namespace)

        await session.commit()
        if deleted_count:
            from src.services.usage_metering import record_resource_activity

            await record_resource_activity(
                resource_type="knowledge_namespace", resource_id=namespace,
                organization_id=org_id, kind="write",
            )

        logger.info(
            f"CLI knowledge delete namespace: namespace={log_safe(namespace)}, "
            f"deleted_count={deleted_count}"
        )

        return {"deleted_count": deleted_count}
    except Exception as e:
        await session.rollback()
        log_safe_exception(logger, f"CLI knowledge delete namespace failed: {log_safe(e)}")
        raise SDKKnowledgeError(
            500, f"Knowledge delete namespace failed: {str(e)}"
        ) from None


async def list_knowledge_namespaces(
    session: AsyncSession,
    *,
    org_id: UUID | None,
    include_global: bool = True,
) -> list[dict[str, Any]]:
    """List namespaces with document counts (no commit).

    Args:
        session: Short-lived parent/HTTP database session.
        org_id: Already-resolved effective scope (None for global).
        include_global: If True, include global namespaces.

    Returns:
        ``CLIKnowledgeNamespaceInfo`` shapes as plain dicts (the caller
        builds the DTOs).

    Raises:
        SDKKnowledgeError: 500 on failure. Details match the historical
            handler.
    """
    try:
        repo = knowledge_repo_module.KnowledgeRepository(session, org_id=org_id)
        results = await repo.list_namespaces(include_global=include_global)

        return [
            {"namespace": ns.namespace, "scopes": ns.scopes} for ns in results
        ]
    except Exception as e:
        log_safe_exception(logger, f"CLI knowledge list namespaces failed: {log_safe(e)}")
        raise SDKKnowledgeError(
            500, f"Knowledge list namespaces failed: {str(e)}"
        ) from None


async def get_knowledge_document(
    session: AsyncSession,
    *,
    key: str,
    namespace: str = "default",
    org_id: UUID | None,
) -> dict[str, Any]:
    """Get one document by key with full-content reassembly (no commit).

    Args:
        session: Short-lived parent/HTTP database session.
        key: Document key.
        namespace: Namespace.
        org_id: Already-resolved effective scope (None for global).

    Returns:
        The ``CLIKnowledgeDocumentResponse`` shape as a plain dict (the
        caller builds the DTO).

    Raises:
        SDKKnowledgeError: 404 when the repository misses (the HTTP
            handler surfaces this as ``HTTPException`` 404; the Python
            facade maps that 404 to ``None``), 500 otherwise. Details
            match the historical handler.
    """
    try:
        repo = knowledge_repo_module.KnowledgeRepository(session, org_id=org_id)
        result = await repo.get_by_key(key=key, namespace=namespace)

        if not result:
            raise SDKKnowledgeError(404, "Document not found")

        return _stored_result_dict(result)
    except SDKKnowledgeError:
        raise
    except Exception as e:
        log_safe_exception(logger, f"CLI knowledge get failed: {log_safe(e)}")
        raise SDKKnowledgeError(500, f"Knowledge get failed: {str(e)}") from None


__all__ = [
    "KnowledgeAuthorizationError",
    "SDKKnowledgeError",
    "delete_knowledge_document",
    "delete_knowledge_namespace",
    "get_knowledge_document",
    "list_knowledge_namespaces",
    "require_direct_knowledge_access",
    "resolve_knowledge_scope",
    "search_knowledge_documents",
    "store_knowledge_document",
    "store_many_knowledge_documents",
]
