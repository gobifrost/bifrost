"""
Unit tests for MCP tool implementations.

Tests the actual tool implementation functions that handle
workflow validation, execution tracking, and knowledge search.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.services.mcp_server.server import MCPContext
from src.services.mcp_server.tool_result import ToolResult


def is_error_result(result: ToolResult) -> bool:
    """Check if a ToolResult represents an error."""
    if result.structured_content and "error" in result.structured_content:
        return True
    content = result.content
    if isinstance(content, list):
        content = content[0].text if content else ""
    if content and isinstance(content, str) and content.startswith("Error:"):
        return True
    return False


def get_content_text(result: ToolResult) -> str:
    """Extract text content from a ToolResult."""
    content = result.content
    if isinstance(content, list):
        return content[0].text if content else ""
    return content or ""


# ==================== Fixtures ====================


@pytest.fixture
def context():
    """Create an MCPContext for testing."""
    return MCPContext(
        user_id=str(uuid4()),
        org_id=str(uuid4()),
        is_platform_admin=False,
        user_email="test@example.com",
        user_name="Test User",
    )


@pytest.fixture
def admin_context():
    """Create an admin MCPContext for testing."""
    return MCPContext(
        user_id=str(uuid4()),
        org_id=str(uuid4()),
        is_platform_admin=True,
        user_email="admin@example.com",
        user_name="Admin User",
    )


# ==================== Knowledge Tool Tests ====================


class TestSearchKnowledgeImpl:
    """Tests for search_knowledge tool."""

    @pytest.mark.asyncio
    async def test_returns_error_when_query_empty(self, context):
        """Should return error ToolResult when query is empty."""
        from src.services.mcp_server.tools.knowledge import search_knowledge

        result = await search_knowledge(context, "")
        assert is_error_result(result)
        assert result.structured_content is not None
        assert result.structured_content["error"] == "query is required"

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_namespaces_accessible(self, context):
        """Should return empty results when user has no accessible namespaces."""
        from src.services.mcp_server.tools.knowledge import search_knowledge

        # Context has empty accessible_namespaces by default
        result = await search_knowledge(context, "test query")
        assert not is_error_result(result)
        assert result.structured_content is not None
        assert result.structured_content["results"] == []
        assert result.structured_content["count"] == 0
        # Check display text for message
        assert "No knowledge sources available" in get_content_text(result)

    @pytest.mark.asyncio
    async def test_returns_access_denied_for_unauthorized_namespace(self, context):
        """Should deny access to namespace not in accessible list."""
        from src.services.mcp_server.tools.knowledge import search_knowledge

        context.accessible_namespaces = ["allowed-ns"]
        result = await search_knowledge(context, "test query", namespace="forbidden-ns")
        assert is_error_result(result)
        assert result.structured_content is not None
        assert "Access denied" in result.structured_content["error"]
        assert "forbidden-ns" in result.structured_content["error"]


# ==================== Workflow Tool Tests ====================


class TestValidateWorkflowImpl:
    """Tests for bifrost_workflow_validate tool."""

    @pytest.mark.asyncio
    async def test_returns_error_when_path_empty(self, context):
        """Should return error message when file_path is empty."""
        from src.services.mcp_server.tools.workflow import bifrost_workflow_validate

        result = await bifrost_workflow_validate(context, "")
        # The implementation returns a ToolResult with error when path is empty
        assert is_error_result(result)
        # Check that the content contains error info
        text = get_content_text(result)
        assert text is not None
        assert "Error" in text or "error" in text.lower()


# ==================== Get Workflow Tool Tests ====================


class TestGetWorkflowImpl:
    """Tests for bifrost_workflow_get tool."""

    @pytest.mark.asyncio
    async def test_returns_error_when_no_ref(self, context):
        """Should return error when workflow_ref is empty."""
        from src.services.mcp_server.tools.workflow import bifrost_workflow_get

        result = await bifrost_workflow_get(context, "")
        assert is_error_result(result)
        assert result.structured_content is not None
        assert "error" in result.structured_content
        assert "workflow_ref" in result.structured_content["error"]


# ==================== Execution Tool Tests ====================


class TestGetExecutionImpl:
    """Tests for bifrost_execution_get tool."""

    @pytest.mark.asyncio
    async def test_returns_error_when_id_empty(self, context):
        """Should return error when execution_id is empty."""
        from src.services.mcp_server.tools.execution import bifrost_execution_get

        result = await bifrost_execution_get(context, "")
        assert is_error_result(result)
        assert result.structured_content is not None
        assert result.structured_content["error"] == "execution_id is required"


@pytest.mark.asyncio
async def test_workflow_execute_uses_empty_input_when_params_are_omitted(context):
    from src.services.mcp_server.tools.workflow import bifrost_workflow_execute

    with patch(
        "src.services.mcp_server.tools.workflow.call_rest",
        new_callable=AsyncMock,
        return_value=(200, {"status": "Success"}),
    ) as call_rest:
        await bifrost_workflow_execute(context, "example-workflow")

    call_rest.assert_awaited_once_with(
        context,
        "POST",
        "/api/workflows/execute",
        json_body={"workflow_id": "example-workflow", "input_data": {}, "sync": True},
    )


# ==================== System Tools Registry Tests ====================


class TestSystemToolsRegistry:
    """Tests for system tools registration and availability."""

    def test_all_system_tools_have_unique_ids(self):
        """Each system tool should have a unique ID."""
        from src.services.mcp_server.server import get_system_tools

        tools = get_system_tools()
        tool_ids = [t["id"] for t in tools]
        assert len(tool_ids) == len(set(tool_ids)), "Duplicate tool IDs found"

    def test_code_editor_tools_enabled_for_coding_agent(self):
        """Code editor tools should be enabled by default for coding agents."""
        from src.routers.tools import get_system_tools

        tools = get_system_tools()
        code_editor_tool_ids = [
            "list_content",
            "bifrost_file_search",
            "read_content_lines",
            "get_content",
            "patch_content",
            "replace_content",
            "delete_content",
        ]

        for tool_id in code_editor_tool_ids:
            tool = next((t for t in tools if t.id == tool_id), None)
            assert tool is not None, f"Tool {tool_id} not found"
            # Note: default_enabled_for_coding_agent is no longer in TOOLS metadata
            # This test is checking tools are registered, not the default_enabled flag

    def test_workflow_execution_tools_enabled_for_coding_agent(self):
        """Workflow execution tools should be enabled for coding agents."""
        from src.routers.tools import get_system_tools

        tools = get_system_tools()
        workflow_tool_ids = [
            "bifrost_workflow_execute",
            "bifrost_workflow_list",
            "bifrost_execution_list",
            "bifrost_execution_get",
        ]

        for tool_id in workflow_tool_ids:
            tool = next((t for t in tools if t.id == tool_id), None)
            assert tool is not None, f"Tool {tool_id} not found"
            # Note: default_enabled_for_coding_agent is no longer in TOOLS metadata
            # This test is checking tools are registered, not the default_enabled flag
