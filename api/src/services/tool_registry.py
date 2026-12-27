"""
Tool Registry Service

Provides AI agent tools from workflows with type='tool'.
Converts workflow metadata to LLM-friendly tool definitions.
"""

import logging
import re
from dataclasses import dataclass
from typing import Any, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.orm import Workflow
from src.services.tool_schema import parameters_json_schema

logger = logging.getLogger(__name__)


def _normalize_tool_name(name: str, category: str | None = None) -> str:
    """
    Convert workflow name to valid API tool name with category prefix.

    Anthropic API requires tool names to match ^[a-zA-Z0-9_-]{1,128}$
    This converts names like "Add Comment (Demo)" to "halopsa_add_comment_demo"
    when category="HaloPSA", or "wf_add_comment_demo" when category is None/General.

    The prefix prevents collisions between workflow tools and system tools
    (e.g., a workflow named "Execute Workflow" won't shadow the system tool).
    """
    # Determine prefix from category
    if category and category.lower() != "general":
        prefix = category.lower().strip()
        prefix = re.sub(r"[\s\-]+", "_", prefix)
        prefix = re.sub(r"[^a-z0-9_]", "", prefix)
        prefix = re.sub(r"_+", "_", prefix)
        prefix = prefix.strip("_")
    else:
        prefix = "wf"

    name = name.lower().strip()
    # Replace spaces and hyphens with underscores
    name = re.sub(r"[\s\-]+", "_", name)
    # Remove invalid characters (keep only alphanumeric and underscore)
    name = re.sub(r"[^a-z0-9_]", "", name)
    # Collapse multiple underscores
    name = re.sub(r"_+", "_", name)
    # Strip leading/trailing underscores
    name = name.strip("_")
    if name.startswith(f"{prefix}_"):
        return name
    return f"{prefix}_{name}"


@dataclass
class ToolDefinition:
    """Tool definition in LLM-friendly format."""

    id: UUID
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema format
    workflow_name: str  # Original workflow name for execution
    category: str | None = None


@dataclass
class RegisteredTool:
    """Registered tool with full workflow metadata."""

    id: UUID
    name: str
    description: str
    category: str
    parameters_schema: list[dict[str, Any]]
    file_path: str
    function_name: str


def _registered_tool(workflow: Workflow) -> RegisteredTool:
    return RegisteredTool(
        id=workflow.id,
        name=workflow.name,
        description=workflow.tool_description or workflow.description or "",
        category=workflow.category,
        parameters_schema=workflow.parameters_schema,
        file_path=workflow.path,
        function_name=workflow.function_name,
    )


class ToolRegistry:
    """
    Registry for AI agent tools.

    Provides tools from workflows with type='tool'.
    """

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_all_tools(self) -> Sequence[RegisteredTool]:
        """
        Get all registered tools.

        Returns:
            List of RegisteredTool objects
        """
        result = await self.session.execute(
            select(Workflow)
            .where(Workflow.is_active.is_(True))
            .where(Workflow.type == "tool")
            .order_by(Workflow.name)
        )
        workflows = result.scalars().all()

        return [_registered_tool(w) for w in workflows]

    async def get_tools_by_ids(self, tool_ids: list[UUID]) -> Sequence[RegisteredTool]:
        """
        Get specific tools by their IDs.

        Args:
            tool_ids: List of workflow UUIDs to retrieve

        Returns:
            List of RegisteredTool objects
        """
        if not tool_ids:
            return []

        # First, check what workflows exist with these IDs (for debugging)
        all_workflows_result = await self.session.execute(
            select(Workflow.id, Workflow.name, Workflow.is_active, Workflow.type)
            .where(Workflow.id.in_(tool_ids))
        )
        all_workflows = all_workflows_result.fetchall()
        for w in all_workflows:
            logger.debug(
                f"Workflow '{w.name}' (id={w.id}): is_active={w.is_active}, type={w.type}"
            )
            if w.type != "tool":
                logger.warning(
                    f"Workflow '{w.name}' is assigned to agent but type='{w.type}' - "
                    "it won't be available as a tool!"
                )
            if not w.is_active:
                logger.warning(
                    f"Workflow '{w.name}' is assigned to agent but is_active=False - "
                    "it won't be available as a tool!"
                )

        result = await self.session.execute(
            select(Workflow)
            .where(Workflow.id.in_(tool_ids))
            .where(Workflow.is_active.is_(True))
            .where(Workflow.type == "tool")
            .order_by(Workflow.name)
        )
        workflows = result.scalars().all()
        logger.info(f"Filtered to {len(workflows)} active tools from {len(tool_ids)} requested IDs")

        return [_registered_tool(w) for w in workflows]

    async def get_tool_definitions(self, tool_ids: list[UUID]) -> list[ToolDefinition]:
        """
        Get tool definitions in LLM-friendly format.

        Args:
            tool_ids: Workflow IDs of the tools to return.

        Returns:
            List of ToolDefinition objects ready for LLM function calling
        """
        return [self._to_tool_definition(t) for t in await self.get_tools_by_ids(tool_ids)]

    def _to_tool_definition(self, tool: RegisteredTool) -> ToolDefinition:
        """
        Convert a RegisteredTool to LLM-friendly ToolDefinition.

        Converts workflow parameter schema to JSON Schema format
        compatible with OpenAI/Anthropic function calling.
        """
        parameters_schema = parameters_json_schema(
            tool.parameters_schema,
            allow_unknown_when_empty=True,
        )
        for param_name, param_schema in parameters_schema["properties"].items():
            matching = next(
                (param for param in tool.parameters_schema if param.get("name") == param_name),
                None,
            )
            if matching and matching.get("label") and "description" not in param_schema:
                param_schema["description"] = matching["label"]
            elif matching and matching.get("description") and "description" not in param_schema:
                param_schema["description"] = matching["description"]
            elif "description" not in param_schema:
                param_schema["description"] = param_name
        return ToolDefinition(
            id=tool.id,
            name=_normalize_tool_name(tool.name, category=tool.category),
            description=tool.description,
            parameters=parameters_schema,
            workflow_name=tool.name,  # Keep original for execution lookup
            category=tool.category,
        )
