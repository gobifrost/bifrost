"""
Knowledge MCP Tools

Tools for searching the Bifrost knowledge base.
"""

import logging
from typing import Any

from src.services.mcp_server.tool_result import ToolResult

from src.services.mcp_server.tool_result import error_result, success_result
from src.services.mcp_server.tools.db import get_tool_db
from src.services.knowledge.search_budget import (
    KNOWLEDGE_FULL_CONTENT_HINT,
    build_compact_knowledge_document,
    clamp_knowledge_result_limit,
    compact_knowledge_metadata,
)

# MCPContext is imported where needed to avoid circular imports

logger = logging.getLogger(__name__)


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
        "search_knowledge": search_knowledge,
    }

    for tool_id, name, description in TOOLS:
        register_tool_with_context(mcp, tool_funcs[tool_id], tool_id, description, get_context_fn)
