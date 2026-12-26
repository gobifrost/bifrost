"""
MCP (Model Context Protocol) Router

Provides external access to Bifrost's MCP server for LLM clients like Claude Desktop.
Uses the bundled MCP SDK to expose tools via Streamable HTTP with Bearer authentication.

Architecture:
    - MCP SDK server is mounted as an ASGI sub-application at /mcp
    - JWT Bearer token authentication using Bifrost's existing auth system
    - /mcp exposes stable agent discovery, dispatch, instruction, and memory tools
    - /mcp/{agent_id} preserves the native agent-scoped tool surface

Authentication:
    Users authenticate through Bifrost's normal login flow (UI or CLI) and use
    their access token as a Bearer token for MCP requests. The token is validated
    using Bifrost's existing JWT infrastructure (HS256 with shared secret).

Usage:
    # Get access token from Bifrost login
    curl -X POST https://your-bifrost.com/auth/login \
        --data-urlencode 'username=admin@example.com' \
        --data-urlencode 'password=...'

    # Use token for MCP access (example with test initialize)
    curl -X POST https://your-bifrost.com/mcp \
        -H "Authorization: Bearer <access_token>" \
        -H "Accept: application/json, text/event-stream" \
        -d '{"jsonrpc":"2.0","id":1,"method":"initialize",...}'
"""

import logging
from typing import Annotated, NoReturn

from fastapi import APIRouter, File, HTTPException, Query, UploadFile, status
from fastapi.responses import Response
from mcp.server.auth.middleware.bearer_auth import RequireAuthMiddleware
from mcp.server.auth.routes import build_resource_metadata_url
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.routing import Route

from src.config import get_settings
from src.core.auth import CurrentActiveUser
from shared.run_lineage import principal_lineage
from shared.models import MCPPackageBranding, MCPPackageBrandingUpdate
from shared.mcp_package_branding import MCPPackageBrandingService
from shared.logo_processing import LOGO_MAX_SOURCE_BYTES, LogoProcessingError
from src.core.db_deps import DbSession
from src.models.contracts.mcp import (
    MCPConfigRequest,
    MCPConfigResponse,
    MCPGatewayCapabilitySearchRequest,
    MCPGatewayCapabilitySearchResponse,
    MCPGatewayExecuteRequest,
    MCPGatewayExecuteResponse,
    MCPGatewayExecutionResponse,
    MCPRunInfoResponse,
    MCPToolInfo,
    MCPToolsResponse,
)
from src.services.mcp_server.config_service import (
    MCPConfigService,
    invalidate_mcp_config_cache,
)
from src.services.authorization.enforce import (
    allows_permission,
    load_caller,
    require_permission,
)

logger = logging.getLogger(__name__)

# Note: Router uses /api/mcp prefix for REST endpoints (status, config)
# The MCP protocol endpoint is also at /api/mcp (FastMCP handles it)
router = APIRouter(prefix="/api/mcp", tags=["mcp"])


def _gateway_service(current_user: CurrentActiveUser):
    """Create the canonical gateway service for an authenticated REST caller."""
    from src.services.mcp_server.gateway import MCPAgentGatewayService
    from src.services.mcp_server.server import context_from_principal

    return MCPAgentGatewayService(context_from_principal(current_user))


async def _require_mcp_enabled(db: DbSession) -> None:
    """Keep the internal gateway REST surface behind the MCP feature flag."""
    config = await MCPConfigService(db).get_config()
    if not config.enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="External MCP access is disabled",
        )


def _raise_gateway_http_error(exc: Exception) -> NoReturn:
    """Map structured gateway failures to REST status codes."""
    from src.services.mcp_server.gateway import GatewayError

    if not isinstance(exc, GatewayError):
        raise exc
    status_code = {
        "AUTHENTICATION_REQUIRED": status.HTTP_401_UNAUTHORIZED,
        "AUTHORIZATION_FORBIDDEN": status.HTTP_403_FORBIDDEN,
        "INVALID_ARGUMENTS": status.HTTP_422_UNPROCESSABLE_ENTITY,
        "INVALID_CAPABILITY_SEARCH": status.HTTP_422_UNPROCESSABLE_ENTITY,
        "IMPERSONATION_FORBIDDEN": status.HTTP_403_FORBIDDEN,
        "INVALID_RESULT_PATH": status.HTTP_422_UNPROCESSABLE_ENTITY,
        "AGENT_NOT_FOUND_OR_FORBIDDEN": status.HTTP_404_NOT_FOUND,
        "TOOL_NOT_FOUND_OR_FORBIDDEN": status.HTTP_404_NOT_FOUND,
        "EXECUTION_NOT_FOUND_OR_FORBIDDEN": status.HTTP_404_NOT_FOUND,
        "ASYNC_NOT_SUPPORTED": status.HTTP_422_UNPROCESSABLE_ENTITY,
        "NEEDS_REAUTH": status.HTTP_409_CONFLICT,
        "TOOL_SCHEMA_INVALID": status.HTTP_500_INTERNAL_SERVER_ERROR,
        "TOOL_EXECUTION_FAILED": status.HTTP_502_BAD_GATEWAY,
    }.get(exc.code, status.HTTP_500_INTERNAL_SERVER_ERROR)
    raise HTTPException(status_code=status_code, detail=exc.as_dict()) from exc


@router.post(
    "/gateway/capabilities/search",
    response_model=MCPGatewayCapabilitySearchResponse,
)
async def search_gateway_capabilities(
    request: MCPGatewayCapabilitySearchRequest,
    current_user: CurrentActiveUser,
    db: DbSession,
) -> dict:
    """Search agents and tools or hydrate one exact capability."""
    await _require_mcp_enabled(db)
    try:
        return await _gateway_service(current_user).search_capabilities(
            query=request.query,
            agent_id=request.agent_id,
            tool_ref=request.tool_ref,
            discovery_scope=request.discovery_scope,
            limit=request.limit,
        )
    except Exception as exc:
        _raise_gateway_http_error(exc)


@router.get(
    "/gateway/executions/{execution_id}",
    response_model=MCPGatewayExecutionResponse,
)
async def get_gateway_execution(
    execution_id: str,
    current_user: CurrentActiveUser,
    db: DbSession,
    result_path: str = "",
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
) -> dict:
    """Read compact status and a bounded result page for an owned execution."""
    await _require_mcp_enabled(db)
    try:
        return await _gateway_service(current_user).get_execution(
            execution_id,
            result_path=result_path,
            offset=offset,
            limit=limit,
        )
    except Exception as exc:
        _raise_gateway_http_error(exc)


@router.post(
    "/gateway/agents/{agent_id}/tools/{tool_ref}/execute",
    response_model=MCPGatewayExecuteResponse,
)
async def execute_gateway_tool(
    agent_id: str,
    tool_ref: str,
    request: MCPGatewayExecuteRequest,
    current_user: CurrentActiveUser,
    db: DbSession,
) -> dict:
    """Re-resolve, validate, and execute an agent-bound tool."""
    await _require_mcp_enabled(db)
    try:
        return await _gateway_service(current_user).execute_agent_tool(
            agent_id,
            tool_ref,
            request.arguments,
            async_execution=request.async_,
            lineage=await principal_lineage(db, current_user),
        )
    except Exception as exc:
        _raise_gateway_http_error(exc)


# =============================================================================
# MCP Status Endpoint (for debugging/info)
# =============================================================================


@router.get("/run", response_model=MCPRunInfoResponse)
async def mcp_run_info(
    current_user: CurrentActiveUser,
    db: DbSession,
) -> MCPRunInfoResponse:
    """Return install information for the Bifrost Agent plugin."""
    from src.services.mcp_server.run_package import build_setup_prompt, mcp_url

    config = await MCPConfigService(db).get_config()
    return MCPRunInfoResponse(
        enabled=config.enabled,
        mcp_url=mcp_url(get_settings().public_url),
        setup_prompt=build_setup_prompt(),
    )


@router.get(
    "/run/plugin",
    responses={200: {"content": {"application/zip": {}}}},
)
async def download_mcp_run_plugin(
    current_user: CurrentActiveUser,
    db: DbSession,
) -> Response:
    """Download the instance-matched Bifrost Agent package."""
    from shared.version import get_version
    from src.services.mcp_server.run_package import (
        PackageIdentity,
        build_bifrost_run_plugin,
    )

    await _require_mcp_enabled(db)
    service = MCPPackageBrandingService(db)
    branding = await service.get()
    identity = PackageIdentity(branding.name, await service.logo())
    zip_bytes = build_bifrost_run_plugin(
        get_settings().public_url, get_version(), identity,
    )
    return Response(
        content=zip_bytes,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{identity.filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/run/branding", response_model=MCPPackageBranding)
async def get_package_branding(current_user: CurrentActiveUser, db: DbSession) -> MCPPackageBranding:
    require_permission(await load_caller(db, current_user), "mcp.read", None)
    return await MCPPackageBrandingService(db).get()


@router.put("/run/branding", response_model=MCPPackageBranding)
async def update_package_branding(
    request: MCPPackageBrandingUpdate, current_user: CurrentActiveUser, db: DbSession,
) -> MCPPackageBranding:
    require_permission(await load_caller(db, current_user), "mcp.readwrite", None)
    result = await MCPPackageBrandingService(db).update(request, current_user.email)
    await db.commit()
    return result


@router.get("/run/branding/logo")
async def get_package_logo(db: DbSession) -> Response:
    logo = await MCPPackageBrandingService(db).logo()
    if logo is None:
        raise HTTPException(status_code=404, detail="No custom package logo")
    return Response(logo, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/run/branding/logo", response_model=MCPPackageBranding)
async def upload_package_logo(
    file: Annotated[UploadFile, File()], current_user: CurrentActiveUser, db: DbSession,
) -> MCPPackageBranding:
    require_permission(await load_caller(db, current_user), "mcp.readwrite", None)
    content = await file.read(LOGO_MAX_SOURCE_BYTES + 1)
    try:
        result = await MCPPackageBrandingService(db).upload_logo(
            content, file.content_type or "", current_user.email,
        )
    except LogoProcessingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await db.commit()
    return result


@router.delete("/run/branding/logo", response_model=MCPPackageBranding)
async def delete_package_logo(current_user: CurrentActiveUser, db: DbSession) -> MCPPackageBranding:
    require_permission(await load_caller(db, current_user), "mcp.readwrite", None)
    result = await MCPPackageBrandingService(db).delete_logo(current_user.email)
    await db.commit()
    return result


@router.get("/status")
async def mcp_status(
    current_user: CurrentActiveUser,
    db: DbSession,
) -> dict:
    """
    Get MCP server status and available tools for the current user.

    This is a REST endpoint (not MCP protocol) for debugging and discovery.
    Returns the gateway and permission-enabled tools plus the number of
    agents the caller can discover through them.
    """
    from src.services.mcp_server.tools.gateway import GATEWAY_TOOL_NAMES

    # Check MCP config for access control
    config_service = MCPConfigService(db)
    config = await config_service.get_config()

    if not config.enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="External MCP access is disabled",
        )

    gateway = _gateway_service(current_user)
    accessible_agents_count = await gateway.accessible_agent_count()
    from src.services.mcp_server.tool_access import MCPToolAccessService

    direct_tools = await MCPToolAccessService(db).get_default_tools(await load_caller(db, current_user))
    gateway_tools = sorted(set(GATEWAY_TOOL_NAMES) | {tool.id for tool in direct_tools})

    return {
        "status": "available",
        "user_id": str(current_user.user_id),
        "is_platform_admin": current_user.is_superuser,
        "tools_count": len(gateway_tools),
        "tools": gateway_tools,
        "accessible_agents_count": accessible_agents_count,
        "mcp_endpoint": "/mcp",
        "transport": "streamable-http",
        "auth": "oauth2.1",
    }


# =============================================================================
# MCP ASGI App Mount (FastMCP)
# =============================================================================

# Note: The actual MCP protocol endpoint is mounted separately in main.py
# using FastMCP's http_app() method. This router just provides helper endpoints.

def get_mcp_asgi_app():
    """
    Create the FastMCP ASGI application for mounting.

    This creates a FastMCP server with the stable gateway tools plus the native
    tools retained for agent-scoped URLs, then returns the root-mounted ASGI app.

    Authentication:
        Uses BifrostAuthProvider which implements OAuth 2.1 with:
        - Discovery endpoints (/.well-known/oauth-*)
        - Authorization code flow with PKCE
        - Dynamic client registration
        - JWT token validation using Bifrost's existing tokens

        Users authenticate through Bifrost's normal login flow via OAuth redirect.
        Agent and tool visibility is enforced for each authenticated caller.

    Returns:
        ASGI application from FastMCP
    """
    from contextlib import asynccontextmanager

    # Import here to avoid the router/server cycle during application startup.
    from src.services.mcp_server.server import (
        BifrostMCPServer,
        MCPContext,
        _register_workflow_tools,
    )

    # Create OAuth 2.1 auth provider for Bifrost. MCP is never mounted without
    # this verifier: an unavailable auth implementation is a startup failure.
    from src.services.mcp_server.auth import create_bifrost_auth_provider

    auth_provider = create_bifrost_auth_provider()
    logger.info("Created Bifrost OAuth 2.1 auth provider for MCP")

    # Create a default context for tool schema generation
    # The actual user context is derived from the validated JWT token
    default_context = MCPContext(
        user_id="00000000-0000-0000-0000-000000000000",
        is_platform_admin=True,  # Shows all tools in schema
    )

    server = BifrostMCPServer(default_context)
    fastmcp_server = server.get_fastmcp_server(auth=auth_provider)

    # The SDK manager owns Streamable HTTP session and notification behavior.
    # We deliberately retain stateless JSON responses to match the former
    # FastMCP mount's wire contract.
    session_manager = StreamableHTTPSessionManager(
        app=fastmcp_server._lowlevel_server,
        json_response=True,
        stateless=True,
        # Match the documented ingress ceiling; the SDK defaults to only 4 MiB.
        max_request_body_size=100 * 1024 * 1024,
    )

    async def mcp_endpoint(scope, receive, send):
        from src.core.maintenance_http import serve_mcp

        await serve_mcp(session_manager.handle_request, scope, receive, send)

    mcp_app = Starlette(
        routes=[
            Route(
                "/mcp",
                endpoint=RequireAuthMiddleware(
                    mcp_endpoint,
                    auth_provider.required_scopes,
                    build_resource_metadata_url(
                        AnyHttpUrl(f"{auth_provider.base_url}/mcp")
                    ),
                ),
                methods=["POST", "DELETE"],
            ),
            *auth_provider.get_routes(mcp_path="/mcp"),
        ],
        middleware=auth_provider.get_middleware(),
    )

    # Create combined lifespan that registers workflow tools on startup
    @asynccontextmanager
    async def combined_lifespan(app):
        """Register workflow tools and run the SDK session manager."""
        # Register workflow tools on startup
        try:
            count = await _register_workflow_tools(fastmcp_server)
            logger.info(f"Registered {count} workflow tools during MCP startup")
        except Exception as e:
            logger.warning(f"Failed to register workflow tools: {e}")

        async with session_manager.run():
            yield

    # Wrap with agent-scoping middleware to handle /mcp/{agent_id} paths
    from src.services.mcp_server.agent_scope import AgentScopeMCPMiddleware
    agent_scoped_app = AgentScopeMCPMiddleware(mcp_app)

    # Wrap with CORS middleware to expose Mcp-Session-Id header
    # Required for browser-based clients like MCP Inspector to read session ID
    # Without this, CORS policy prevents JavaScript from reading the header
    cors_app = CORSMiddleware(
        agent_scoped_app,
        allow_origins=["*"],  # MCP clients can come from anywhere
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["Mcp-Session-Id"],
    )

    # Store combined lifespan on the wrapper for main.py to find
    cors_app.lifespan = combined_lifespan  # type: ignore[attr-defined]

    logger.info("Created MCP SDK ASGI application with OAuth 2.1 auth and CORS")

    return cors_app


# =============================================================================
# MCP Configuration Endpoints (Platform Admin Only)
# =============================================================================


@router.get("/config")
async def get_mcp_config(
    current_user: CurrentActiveUser,
    db: DbSession,
) -> MCPConfigResponse:
    """
    Get MCP external access configuration.

    Returns the current configuration for external MCP access,
    including whether it's enabled and what restrictions apply.
    """
    require_permission(await load_caller(db, current_user), "mcp.read", None)

    service = MCPConfigService(db)
    config = await service.get_config()

    return MCPConfigResponse(
        enabled=config.enabled,
        allowed_tool_ids=config.allowed_tool_ids,
        blocked_tool_ids=config.blocked_tool_ids or [],
        is_configured=config.is_configured,
        configured_at=config.configured_at,
        configured_by=config.configured_by,
    )


@router.put("/config")
async def update_mcp_config(
    current_user: CurrentActiveUser,
    db: DbSession,
    request: MCPConfigRequest,
) -> MCPConfigResponse:
    """
    Update MCP external access configuration.

    Allows platform admins to configure:
    - Whether MCP is enabled
    - Whether platform admin is required
    - Which tools are allowed/blocked
    """
    require_permission(await load_caller(db, current_user), "mcp.readwrite", None)

    service = MCPConfigService(db)
    config = await service.save_config(
        enabled=request.enabled,
        allowed_tool_ids=request.allowed_tool_ids,
        blocked_tool_ids=request.blocked_tool_ids,
        updated_by=current_user.email,
        user_id=current_user.user_id,
    )

    # The request-scoped DB dependency commits after the response is sent.
    # Commit this feature-flag transition before invalidating the cache and
    # returning so the next gateway request cannot observe the old value.
    await db.commit()
    invalidate_mcp_config_cache()

    return MCPConfigResponse(
        enabled=config.enabled,
        allowed_tool_ids=config.allowed_tool_ids,
        blocked_tool_ids=config.blocked_tool_ids or [],
        is_configured=config.is_configured,
        configured_at=config.configured_at,
        configured_by=config.configured_by,
    )


@router.delete("/config")
async def delete_mcp_config(
    current_user: CurrentActiveUser,
    db: DbSession,
) -> dict:
    """
    Delete MCP configuration and revert to defaults.

    This removes any custom configuration and reverts to:
    - enabled: True
    - all tools allowed
    """
    require_permission(await load_caller(db, current_user), "mcp.readwrite", None)

    service = MCPConfigService(db)
    deleted = await service.delete_config()

    # Keep the reset visible before the caller can make its next MCP request.
    await db.commit()
    invalidate_mcp_config_cache()

    if deleted:
        return {"message": "MCP configuration deleted, reverted to defaults"}
    else:
        return {"message": "No custom MCP configuration existed"}


@router.get("/tools")
async def list_mcp_tools(
    current_user: CurrentActiveUser,
    db: DbSession,
) -> MCPToolsResponse:
    """
    List underlying MCP tools available to the current user.

    This inventory backs platform allow/block configuration. The unscoped
    protocol endpoint itself exposes the stable gateway tools.
    """
    from src.services.mcp_server.tool_access import MCPToolAccessService

    # Check MCP config for access control
    config_service = MCPConfigService(db)
    config = await config_service.get_config()

    caller = await load_caller(db, current_user)
    for_configuration = allows_permission(caller, "mcp.read", None)
    if not for_configuration:
        from shared.scope_resolver import resolve_effective_scope

        require_permission(caller, "mcp.readbasic", resolve_effective_scope(caller=caller))
    if not config.enabled and not for_configuration:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="External MCP access is disabled",
        )

    # This REST inventory backs the platform settings allow/block controls.
    # Normal MCP discovery remains role-scoped in the protocol gateway.
    tool_service = MCPToolAccessService(db)
    result = await tool_service.get_accessible_tools(caller, for_configuration=for_configuration)

    # Convert ToolInfo to MCPToolInfo for response
    tools = [
        MCPToolInfo(
            id=tool.id,
            name=tool.name,
            description=tool.description,
            is_system=(tool.type == "system"),
        )
        for tool in result.tools
    ]

    return MCPToolsResponse(tools=tools)
