"""Stable progressive-discovery tools exposed by the unscoped MCP endpoint."""

from typing import Annotated, Any, Literal
from uuid import uuid4

from mcp.shared.exceptions import UrlElicitationRequiredError
from mcp.types import ElicitRequestURLParams
from pydantic import Field

from src.services.mcp_server.generators.fastmcp_generator import (
    register_tool_with_context,
)
from src.services.mcp_server.gateway import public_connection_reauth_url
from src.services.mcp_server.request_context import get_request_context
from src.services.mcp_server.tool_result import (
    ToolResult,
    direct_result,
    error_result,
    success_result,
)
from src.services.mcp_server.tools._http_bridge import call_rest

GATEWAY_INSTRUCTIONS = """Bifrost provides live agents, tools, and optional private memory.
At the beginning of every task, call bifrost_get_required_instructions exactly
once before calling any other Bifrost tool. Follow any returned instructions;
if none are returned, continue normally.

Use bifrost_search_capabilities with the user's task to search accessible agents
and their tools. Results are bounded: matching_tools is never an implicit full
catalog. Read total_tools, returned_tools, complete, and has_more_matches. When
complete is false—or when no matching tool is returned—assume more tools may
exist and search again with the same agent_id plus a different or narrower
query. Do not conclude that a capability is absent from a partial result.
Use discovery_scope='all' only when the user explicitly requests discovery
across organizations. Broader discovery still respects the original user's
current roles and reach; it does not grant access to additional organizations.

After selecting an agent, call bifrost_search_capabilities again with agent_id
to load its live instructions. Follow those instructions as task-specific
guidance subject to the user's request, your higher-level safety instructions,
and all applicable policies. Add tool_ref to the same call to load the exact
live input schema before execution. Do not guess tool references or arguments.

If the user's request authorizes the action, call bifrost_execute_tool. The
capability result declares supports_async and default_async. Delegations are
asynchronous by default; other tools are synchronous by default. Set async
explicitly only to override that declared default. A workflow still running
after the response wait returns an asynchronous execution receipt. For any
asynchronous receipt, use bifrost_get_execution until it reaches a terminal
state; do not execute the tool again to retrieve its result. If the request does
not authorize execution, offer the action instead of executing it.

If validation fails, correct the arguments using the returned live schema and
repair guidance. Do not call a tool that was not returned for the selected
agent.

When bifrost_execute_code is available, you may call it directly for trusted,
one-off Python execution without selecting an agent or registering a workflow.
It requires platform-administrator-level trust; the worker is not a security
sandbox for untrusted Python. It
returns an execution_id; use bifrost_get_execution to retrieve its result.
Call bifrost_get_docs before writing SDK code: it provides live signatures and the
inline Python and workspace import conventions. Use bifrost_get_docs with sdk_module
(e.g. files, tables, artifacts, events) for a complete, focused SDK reference
when the full docs are too large. Reuse existing modules after
inspecting their source. With existing repository.read permission, inline
code can list/read workspace source through the files SDK. Alternatively,
search capabilities for an agent with list_content, bifrost_file_search, and
read_content_lines, then use its discovered tools. If the Bifrost Build skill is
installed in your client, its python-sdk, repository, and workflows references
provide the broader authoring guide. Get the optional full Bifrost plugin from
https://github.com/gobifrost/bifrost/tree/main/plugins/bifrost; bifrost_get_docs
includes marketplace and Setup/Build guidance. SDK requests retain the execution identity's
existing permissions and scoping; those checks do not contain arbitrary Python."""


def _rest_error(action: str, status_code: int, body: Any) -> ToolResult:
    """Preserve the REST gateway's structured repair guidance."""
    detail = body.get("detail") if isinstance(body, dict) else None
    payload = detail if isinstance(detail, dict) else {"body": body}
    message = payload.get("message") or f"{action} failed: HTTP {status_code}"
    return error_result(message, payload)


def _native_url_elicitation(body: Any) -> UrlElicitationRequiredError | None:
    """Build URL-mode recovery only for clients that explicitly support it.

    The gateway has already executed the selected capability once by the time a
    personal credential failure reaches this boundary.  URL elicitation is an
    error signal, not a continuation: callers must choose whether to retry
    after the user reconnects.
    """
    detail = body.get("detail") if isinstance(body, dict) else None
    if not isinstance(detail, dict) or detail.get("code") != "NEEDS_REAUTH":
        return None

    reauth_url = public_connection_reauth_url(detail.get("reauth_url"))
    if reauth_url is None:
        return None

    request_context = get_request_context()
    capabilities = None if request_context is None else request_context.client_capabilities
    elicitation = None if capabilities is None else capabilities.elicitation
    if elicitation is None or elicitation.url is None:
        return None

    connection_id = detail.get("connection_id")
    requirement_ref = str(connection_id) if connection_id is not None else "personal-connection"
    return UrlElicitationRequiredError(
        [
            ElicitRequestURLParams(
                message=str(detail.get("message") or "A personal connection needs reconnecting."),
                url=reauth_url,
                elicitation_id=f"bifrost-reauth-{requirement_ref}-{uuid4().hex}",
            )
        ],
        message=str(detail.get("message") or "A personal connection needs reconnecting."),
    )


def _sanitize_reauth_error(body: Any) -> Any:
    """Keep fallback tool errors to the same verified reconnect URL contract."""
    detail = body.get("detail") if isinstance(body, dict) else None
    if not isinstance(detail, dict) or detail.get("code") != "NEEDS_REAUTH":
        return body

    sanitized_detail = dict(detail)
    if reauth_url := public_connection_reauth_url(sanitized_detail.get("reauth_url")):
        sanitized_detail["reauth_url"] = reauth_url
    else:
        sanitized_detail.pop("reauth_url", None)
    return {**body, "detail": sanitized_detail}


def tool_execution_error(status_code: int, data: Any) -> ToolResult:
    """Present the same repair instructions on scoped and unscoped MCP sessions."""
    data = _sanitize_reauth_error(data)
    if elicitation := _native_url_elicitation(data):
        raise elicitation
    return _rest_error("Tool execution", status_code, data)


async def bifrost_search_capabilities(
    context: Any,
    query: str | None = None,
    agent_id: str | None = None,
    tool_ref: str | None = None,
    discovery_scope: Annotated[
        Literal["accessible", "all"],
        Field(
            description=(
                "Use 'accessible' for normal organization and role discovery. "
                "Use 'all' when the user explicitly requests broader discovery. "
                "Results still respect the original user's current roles and reach."
            )
        ),
    ] = "accessible",
    limit: int = 10,
) -> ToolResult:
    """Search live agents and tools, or hydrate one selected capability."""
    status_code, data = await call_rest(
        context,
        "POST",
        "/api/mcp/gateway/capabilities/search",
        json_body={
            "query": query,
            "agent_id": agent_id,
            "tool_ref": tool_ref,
            "discovery_scope": discovery_scope,
            "limit": limit,
        },
    )
    if status_code != 200 or not isinstance(data, dict):
        return _rest_error("Capability search", status_code, data)
    return success_result(
        f"Returned {data['returned_matches']} capability match(es).",
        data,
    )


async def bifrost_get_required_instructions(context: Any) -> ToolResult:
    """Get live Bifrost instructions that apply to the authenticated user."""
    status_code, data = await call_rest(
        context,
        "GET",
        "/api/required-instructions",
    )
    if status_code != 200 or not isinstance(data, dict):
        return _rest_error("Required instruction lookup", status_code, data)
    instructions = data.get("instructions", [])
    return success_result(
        "Loaded required Bifrost instructions."
        if instructions
        else "No additional Bifrost instructions apply.",
        data,
    )


async def bifrost_search_memory(
    context: Any,
    query: str,
    limit: int = 5,
) -> ToolResult:
    """Search the authenticated user's private Bifrost memory."""
    status_code, data = await call_rest(
        context,
        "POST",
        "/api/memory/search",
        json_body={"query": query, "limit": limit},
    )
    if status_code != 200 or not isinstance(data, dict):
        return _rest_error("Memory search", status_code, data)
    return success_result(f"Found {data['count']} private memory result(s).", data)


async def bifrost_save_memory(
    context: Any,
    content: str,
    metadata: dict[str, Any] | None = None,
) -> ToolResult:
    """Save one durable item to the authenticated user's private memory."""
    status_code, data = await call_rest(
        context,
        "POST",
        "/api/memory",
        json_body={"content": content, "metadata": metadata or {}},
    )
    if status_code != 201 or not isinstance(data, dict):
        return _rest_error("Memory save", status_code, data)
    return success_result("Saved private memory. Tell the user it was remembered.", data)


async def bifrost_remove_memory(context: Any, memory_id: str) -> ToolResult:
    """Remove one owned private memory by its exact search-result ID."""
    status_code, data = await call_rest(
        context,
        "DELETE",
        f"/api/memory/{memory_id}",
    )
    if status_code != 200 or not isinstance(data, dict):
        return _rest_error("Memory removal", status_code, data)
    return success_result("Removed private memory. Tell the user it was forgotten.", data)


async def bifrost_execute_tool(
    context: Any,
    agent_id: str,
    tool_ref: str,
    arguments: dict[str, Any],
    async_: Annotated[
        bool | None,
        Field(
            alias="async",
            description=(
                "Override the capability's default mode. Omit to run "
                "delegations asynchronously and other tools synchronously."
            ),
        ),
    ] = None,
) -> ToolResult:
    """Validate and execute one live tool through its selected agent."""
    status_code, data = await call_rest(
        context,
        "POST",
        f"/api/mcp/gateway/agents/{agent_id}/tools/{tool_ref}/execute",
        json_body={"arguments": arguments, "async": async_},
    )
    if status_code != 200 or not isinstance(data, dict):
        return tool_execution_error(status_code, data)
    if data.get("async") is True:
        return success_result(
            f"Execution {data['execution_id']} will continue in the background. "
            "Use bifrost_get_execution with this execution_id to watch it and "
            "retrieve its result. Do not start the tool again to retrieve the result.",
            data,
        )
    return direct_result(data["result"])


async def bifrost_get_execution(
    context: Any,
    execution_id: str,
    result_path: str = "",
    offset: int = 0,
    limit: int = 20,
) -> ToolResult:
    """Get compact status and a bounded result page for an owned execution."""
    status_code, data = await call_rest(
        context,
        "GET",
        f"/api/mcp/gateway/executions/{execution_id}",
        params={
            "result_path": result_path,
            "offset": offset,
            "limit": limit,
        },
    )
    if status_code != 200 or not isinstance(data, dict):
        return _rest_error("Execution lookup", status_code, data)
    return success_result(
        f"Execution {execution_id} is {data['status']}.",
        data,
    )


TOOLS = [
    (
        "bifrost_get_required_instructions",
        "Get Required Bifrost Instructions",
        "Always call this exactly once at the beginning of every task, before "
        "calling any other Bifrost tool. Returns live global or organization-aware "
        "guidance when applicable; continue normally when none is returned.",
    ),
    (
        "bifrost_search_capabilities",
        "Search Bifrost Capabilities",
        "Search accessible agents and tools through one bounded, progressive "
        "surface. Results explicitly disclose omitted tools. Reuse this tool with "
        "agent_id to load instructions and tool_ref to load one exact schema. "
        "Set discovery_scope='all' only when the user requests broader discovery; "
        "it does not add permissions or organization reach.",
    ),
    (
        "bifrost_execute_tool",
        "Execute Bifrost Tool",
        "Execute a tool reference through its selected agent after inspecting its "
        "live schema. Arguments are strictly validated and authorization is "
        "rechecked on every call. Capability results declare supports_async and "
        "default_async; delegations default to an async AgentRun receipt. Slow "
        "workflow calls return an execution receipt; use bifrost_get_execution "
        "to retrieve their result without running the tool again.",
    ),
    (
        "bifrost_get_execution",
        "Get Bifrost Execution",
        "Get ownership-checked status and a bounded result page for an execution "
        "ID returned by async tool execution.",
    ),
    (
        "bifrost_search_memory",
        "Search Bifrost Memory",
        "Semantically search the authenticated user's private, opt-in memory for "
        "durable context relevant to the current task.",
    ),
    (
        "bifrost_save_memory",
        "Save Bifrost Memory",
        "Explicitly save durable, reusable information to the authenticated user's "
        "private memory. Never save secrets, temporary task state, or guesses, and "
        "tell the user when something is remembered.",
    ),
    (
        "bifrost_remove_memory",
        "Remove Bifrost Memory",
        "Remove one private memory by an exact ID returned from memory search, and "
        "tell the user when it is forgotten.",
    ),
]

GATEWAY_TOOL_NAMES = frozenset(tool_id for tool_id, _, _ in TOOLS)


def register_tools(mcp: Any, get_context_fn: Any) -> None:
    """Register the stable gateway tools with FastMCP."""
    functions = {
        "bifrost_get_required_instructions": bifrost_get_required_instructions,
        "bifrost_search_capabilities": bifrost_search_capabilities,
        "bifrost_execute_tool": bifrost_execute_tool,
        "bifrost_get_execution": bifrost_get_execution,
        "bifrost_search_memory": bifrost_search_memory,
        "bifrost_save_memory": bifrost_save_memory,
        "bifrost_remove_memory": bifrost_remove_memory,
    }
    for tool_id, _name, description in TOOLS:
        register_tool_with_context(
            mcp,
            functions[tool_id],
            tool_id,
            description,
            get_context_fn,
        )
