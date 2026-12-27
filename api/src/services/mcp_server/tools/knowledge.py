"""
Knowledge MCP Tools

Search knowledge and add source-attributed documents to approved destinations.
"""

import logging
from typing import Any
from uuid import uuid4

from shared import sdk_knowledge
from src.services.mcp_server.tool_result import ToolResult, error_result, success_result
from src.services.mcp_server.tools.db import get_tool_db
from src.services.knowledge.search_budget import (
    KNOWLEDGE_FULL_CONTENT_HINT,
    build_compact_knowledge_document,
    clamp_knowledge_result_limit,
    compact_knowledge_metadata,
)

# MCPContext is imported where needed to avoid circular imports

logger = logging.getLogger(__name__)


async def create_knowledge(
    context: Any,
    content: str,
    namespace: str,
    source: str,
    key: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> ToolResult:
    """Create an append-only knowledge document in an approved namespace.

    The owning agent must explicitly list the namespace as a write
    destination. New namespaces additionally require the agent's namespace
    creation setting. Documents never upsert: a supplied key collision is a
    conflict and generated keys are unique.
    """
    from shared.scope_resolver import resolve_effective_scope
    from src.repositories.knowledge import KnowledgeRepository
    from src.services.authorization.enforce import require_named_permission
    from src.services.mcp_server.authorization import load_mcp_caller

    content = content.strip()
    namespace = namespace.strip()
    source = source.strip()
    if not content:
        return error_result("content is required")
    if len(content) > 500_000:
        return error_result("content must not exceed 500000 characters")
    if not namespace:
        return error_result("namespace is required")
    if len(namespace) > 255:
        return error_result("namespace must not exceed 255 characters")
    if not source:
        return error_result("source is required")
    if len(source) > 2_000:
        return error_result("source must not exceed 2000 characters")
    if metadata is not None and not isinstance(metadata, dict):
        return error_result("metadata must be an object")
    if metadata and "source" in metadata:
        return error_result("pass source as the source argument, not metadata.source")

    destinations = set(getattr(context, "knowledge_write_destinations", ()) or ())
    if namespace not in destinations:
        return error_result(
            f"Access denied: namespace '{namespace}' is not an enabled knowledge write destination."
        )

    # Avoid the generic MCP store's historic upsert semantics. A generated
    # key makes every source-backed note a distinct immutable document.
    document_key = key.strip() if key else f"agent-{uuid4()}"
    if not document_key:
        return error_result("key must not be blank")
    if len(document_key) > 255:
        return error_result("key must not exceed 255 characters")

    try:
        async with get_tool_db(context) as db:
            caller = await load_mcp_caller(db, context)
            try:
                sdk_knowledge.require_direct_knowledge_access(caller)
            except sdk_knowledge.KnowledgeAuthorizationError as exc:
                return error_result(exc.detail)
            # The shared resolver uses the durable execution target for runs.
            organization_id = resolve_effective_scope(caller=caller)
            require_named_permission(caller, "knowledge.readwrite", organization_id)

            repo = KnowledgeRepository(db, org_id=organization_id)
            if not await repo.namespace_exists(namespace, organization_id):
                if not bool(
                    getattr(context, "allow_knowledge_namespace_creation", False)
                ):
                    return error_result(
                        f"Access denied: creating knowledge namespace '{namespace}' is not enabled."
                    )

            document_metadata = dict(metadata or {})
            document_metadata["source"] = source
            embedder = await sdk_knowledge.get_knowledge_write_embedder(db, None)
            document_ids = await repo.store_new_chunked(
                content=content,
                namespace=namespace,
                key=document_key,
                metadata=document_metadata,
                org_id=organization_id,
                created_by=caller.principal.user_id,
                embedder=embedder,
            )
            if document_ids is None:
                return error_result(
                    f"A knowledge document with key '{document_key}' already exists in namespace '{namespace}'."
                )
            await db.commit()
    except sdk_knowledge.SDKKnowledgeError as exc:
        return error_result(exc.detail)
    except ValueError as exc:
        return error_result(f"Knowledge storage unavailable: {exc}")
    except Exception:
        logger.exception("Error creating knowledge via MCP")
        return error_result("Knowledge storage failed")

    return success_result(
        f"Created knowledge document in '{namespace}'",
        {"id": document_ids[0], "namespace": namespace, "key": document_key},
    )


async def search_knowledge(
    context: Any,
    query: str,
    namespace: str | None = None,
    limit: int = 5,
    include_full_content: bool = False,
    doc_id: str | None = None,
) -> ToolResult:
    """Search the knowledge base.

    Compact default: ranked id + title + confidence + bounded excerpt. Pass
    ``include_full_content=True`` (optionally with a ``doc_id`` from a prior
    search) to receive full document content.

    Args:
        context: MCP context with user permissions
        query: Search query text
        namespace: Optional specific namespace to search (must be accessible)
        limit: Maximum number of results
        include_full_content: Return full content instead of excerpts
        doc_id: Reserved for agent run-cache follow-ups (ignored here)
    """
    from src.repositories.knowledge import KnowledgeRepository
    from src.services.embeddings import get_embedding_client

    logger.info(f"MCP search_knowledge called with query={query}, namespace={namespace}")

    if not query:
        return error_result("query is required")

    limit = clamp_knowledge_result_limit(limit)

    # External (portal/guest) principals have no direct knowledge surface:
    # the store has no grant axis (no roles, no access_level), so it is
    # implicitly internal-only. Externals reach KB content only THROUGH
    # agents/workflows they were granted (the engine keeps the full cascade).
    if bool(getattr(context, "is_external", False)):
        return error_result(
            "Access denied: external users cannot search the knowledge store directly."
        )

    # Validate namespace access
    accessible = context.accessible_namespaces
    if not accessible:
        return success_result(
            "No knowledge sources available",
            {
                "results": [],
                "count": 0,
                "message": "No knowledge sources available. No agents with knowledge access configured.",
            },
        )

    if namespace:
        if namespace not in accessible:
            return error_result(f"Access denied: namespace '{namespace}' is not accessible.")
        namespaces_to_search = [namespace]
    else:
        namespaces_to_search = accessible

    try:
        async with get_tool_db(context) as db:
            from shared.scope_resolver import resolve_effective_scope
            from src.services.authorization.enforce import require_named_permission
            from src.services.mcp_server.authorization import load_mcp_caller

            caller = await load_mcp_caller(db, context)
            organization_id = resolve_effective_scope(caller=caller)
            require_named_permission(caller, "knowledge.read", organization_id)
            # Generate query embedding
            embedding_client = await get_embedding_client(db)
            query_embedding = await embedding_client.embed_single(query, purpose="query")

            repo = KnowledgeRepository(
                db, org_id=organization_id
            )
            results = await repo.search(
                query_embedding=query_embedding,
                namespace=namespaces_to_search,
                query_text=query,
                limit=limit,
                fallback=True,
            )

            if not results:
                return success_result(
                    f"No results found for '{query}'",
                    {
                        "results": [],
                        "count": 0,
                        "message": f"No results found for query: '{query}'",
                    },
                )

            result_data = []
            for doc in results:
                metadata = compact_knowledge_metadata(doc.metadata or {})
                result_data.append(build_compact_knowledge_document(
                    doc.id,
                    content=doc.content,
                    namespace=doc.namespace,
                    score=doc.score,
                    key=getattr(doc, "key", None),
                    metadata=metadata,
                    include_full=include_full_content,
                ))

            display_text = f"Found {len(result_data)} result(s) for '{query}'"
            return success_result(display_text, {
                "results": result_data,
                "count": len(result_data),
                "compact": True,
                "hint": KNOWLEDGE_FULL_CONTENT_HINT,
            })

    except Exception as e:
        logger.exception(f"Error searching knowledge via MCP: {e}")
        return error_result(f"Error searching knowledge: {str(e)}")


# Tool metadata for registration
TOOLS = [
    (
        "create_knowledge",
        "Create Knowledge",
        (
            "Create an append-only, source-attributed knowledge document in an "
            "agent-approved write destination. Existing documents are never overwritten."
        ),
    ),
    (
        "search_knowledge",
        "Search Knowledge",
        (
            "Hybrid-search the Bifrost knowledge base. Returns at most 5 "
            "compact results (id + title + confidence + bounded excerpt); "
            "pass include_full_content=true for full content and use "
            "materially different queries for follow-up searches."
        ),
    ),
]


def register_tools(mcp: Any, get_context_fn: Any) -> None:
    """Register all knowledge tools with FastMCP."""
    from src.services.mcp_server.generators.fastmcp_generator import register_tool_with_context

    tool_funcs = {
        "create_knowledge": create_knowledge,
        "search_knowledge": search_knowledge,
    }

    for tool_id, name, description in TOOLS:
        register_tool_with_context(mcp, tool_funcs[tool_id], tool_id, description, get_context_fn)
