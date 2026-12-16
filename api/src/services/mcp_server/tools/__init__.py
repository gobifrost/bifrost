"""
MCP System Tools

Each module provides a register_tools(mcp, get_context_fn) function.
"""

from src.services.mcp_server.tools import (
    agents,
    apps,
    base_role_defaults,
    claims,
    code_execution,
    code_editor,
    configs,
    docs,
    events,
    execution,
    files,
    forms,
    integrations,
    knowledge,
    mcp_connections,
    organizations,
    platform_jobs,
    policy_rules,
    roles,
    sdk,
    tables,
    workflow,
    workflow_conversion,
)
from src.services.mcp_server.tools import gateway

TOOL_MODULES = [
    agents,
    apps,
    base_role_defaults,
    claims,
    code_execution,
    code_editor,
    configs,
    docs,
    events,
    execution,
    files,
    forms,
    integrations,
    knowledge,
    mcp_connections,
    organizations,
    platform_jobs,
    policy_rules,
    roles,
    sdk,
    tables,
    workflow,
    workflow_conversion,
]


def register_all_tools(mcp, get_context_fn) -> None:
    """Register all system tools with FastMCP."""
    for module in TOOL_MODULES:
        module.register_tools(mcp, get_context_fn)


def register_gateway_tools(mcp, get_context_fn) -> None:
    """Register stable discovery/dispatch tools for the unscoped endpoint."""
    gateway.register_tools(mcp, get_context_fn)
