"""
Unit tests for ToolRegistry and tool name normalization.

Tests cover:
- Tool name normalization with category prefixing
- ToolDefinition dataclass
- ToolRegistry._to_tool_definition and get_tool_definitions
"""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from src.models.orm import Workflow
from src.services.tool_registry import (
    _normalize_tool_name,
    ToolDefinition,
    RegisteredTool,
    ToolRegistry,
)


# ── helpers ──────────────────────────────────────────────────────────

def _make_registered_tool(**overrides) -> RegisteredTool:
    defaults = dict(
        id=uuid4(),
        name="Test Tool",
        description="A test tool",
        category="General",
        parameters_schema=[],
        file_path="workflows/test.py",
        function_name="run",
    )
    defaults.update(overrides)
    return RegisteredTool(**defaults)


def _make_tool_definition(**overrides) -> ToolDefinition:
    defaults = dict(
        id=uuid4(),
        name="wf_test",
        description="A test tool",
        parameters={"type": "object", "properties": {}},
        workflow_name="Test",
        category=None,
    )
    defaults.update(overrides)
    return ToolDefinition(**defaults)


def _make_registry() -> ToolRegistry:
    return ToolRegistry(session=MagicMock())


# ── _normalize_tool_name ─────────────────────────────────────────────

class TestNormalizeToolName:

    def test_basic_name_without_category_gets_wf_prefix(self):
        assert _normalize_tool_name("Add Comment") == "wf_add_comment"

    def test_basic_name_with_none_category_gets_wf_prefix(self):
        assert _normalize_tool_name("Add Comment", category=None) == "wf_add_comment"

    def test_basic_name_with_general_category_gets_wf_prefix(self):
        assert _normalize_tool_name("Add Comment", category="General") == "wf_add_comment"

    def test_general_category_case_insensitive(self):
        assert _normalize_tool_name("Test", category="general") == "wf_test"
        assert _normalize_tool_name("Test", category="GENERAL") == "wf_test"
        assert _normalize_tool_name("Test", category="GeNeRaL") == "wf_test"

    def test_explicit_category_becomes_prefix(self):
        assert _normalize_tool_name("Add Comment", category="HaloPSA") == "halopsa_add_comment"

    def test_already_prefixed_name_is_idempotent_for_its_normalized_category(self):
        assert (
            _normalize_tool_name("halopsa_submit_triage", category="HaloPSA")
            == "halopsa_submit_triage"
        )

    def test_existing_different_category_prefix_does_not_bypass_category_namespace(self):
        assert (
            _normalize_tool_name("halopsa_submit_triage", category="AI Ticketing")
            == "ai_ticketing_halopsa_submit_triage"
        )

    def test_parentheses_stripped_from_name(self):
        assert _normalize_tool_name("Add Comment (Demo)", category="HaloPSA") == "halopsa_add_comment_demo"

    def test_leading_trailing_spaces_stripped(self):
        assert _normalize_tool_name("  spaces  ", None) == "wf_spaces"

    def test_hyphens_become_underscores(self):
        assert _normalize_tool_name("my-tool", None) == "wf_my_tool"

    def test_uppercase_lowered(self):
        assert _normalize_tool_name("UPPER case", None) == "wf_upper_case"

    def test_special_bang_at_hash_chars_removed(self):
        assert _normalize_tool_name("special!@#chars", None) == "wf_specialchars"

    def test_category_none_uses_wf_prefix(self):
        result = _normalize_tool_name("Category With Spaces", None)
        assert result.startswith("wf_")

    def test_category_with_hyphen(self):
        assert _normalize_tool_name("tool", "My-Category") == "my_category_tool"

    def test_category_with_spaces(self):
        assert _normalize_tool_name("Create Asset", category="IT Glue") == "it_glue_create_asset"

    def test_special_characters_removed_from_category(self):
        assert _normalize_tool_name("Test", category="My-Category! #1") == "my_category_1_test"

    def test_multiple_spaces_collapsed(self):
        assert _normalize_tool_name("Add   Multiple   Spaces") == "wf_add_multiple_spaces"

    def test_leading_trailing_underscores_stripped(self):
        assert _normalize_tool_name("_test_name_") == "wf_test_name"

    def test_empty_string_name(self):
        assert _normalize_tool_name("") == "wf_"

    def test_empty_category_treated_as_none(self):
        assert _normalize_tool_name("Test", category="") == "wf_test"

    def test_collision_prevention_with_system_tool_names(self):
        assert _normalize_tool_name("Execute Workflow") == "wf_execute_workflow"

    def test_collision_prevention_with_search_knowledge(self):
        assert _normalize_tool_name("Search Knowledge") == "wf_search_knowledge"

    def test_realistic_halopsa_workflow_names(self):
        assert _normalize_tool_name("List Agents", category="HaloPSA") == "halopsa_list_agents"
        assert _normalize_tool_name("Get Ticket", category="HaloPSA") == "halopsa_get_ticket"
        assert _normalize_tool_name("Add Note to Ticket", category="HaloPSA") == "halopsa_add_note_to_ticket"
        assert _normalize_tool_name("Update Asset", category="HaloPSA") == "halopsa_update_asset"

    def test_unicode_characters_removed(self):
        assert _normalize_tool_name("Créer Document", category="Système") == "systme_crer_document"

    def test_numbers_preserved(self):
        assert _normalize_tool_name("API v2 Call", category="Service123") == "service123_api_v2_call"


# ── ToolDefinition dataclass ─────────────────────────────────────────

class TestToolDefinitionCategory:

    def test_tool_definition_has_category_field(self):
        td = _make_tool_definition(category="TestCategory")
        assert td.category == "TestCategory"

    def test_tool_definition_category_defaults_to_none(self):
        td = ToolDefinition(
            id=uuid4(),
            name="test_tool",
            description="A test tool",
            parameters={"type": "object", "properties": {}},
            workflow_name="Test Tool",
        )
        assert td.category is None


# ── ToolRegistry._to_tool_definition ──────────────────────────────────

class TestToToolDefinition:

    def setup_method(self):
        self.registry = _make_registry()

    def test_converts_registered_tool_to_definition(self):
        tool_id = uuid4()
        tool = _make_registered_tool(
            id=tool_id,
            name="Add Comment",
            description="Add a comment to a ticket",
            category="HaloPSA",
            parameters_schema=[
                {"name": "ticket_id", "type": "int", "label": "Ticket ID", "required": True},
                {"name": "comment", "type": "string", "label": "Comment Body", "required": True},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert isinstance(result, ToolDefinition)
        assert result.id == tool_id
        assert result.name == "halopsa_add_comment"
        assert result.description == "Add a comment to a ticket"
        assert result.workflow_name == "Add Comment"
        assert result.category == "HaloPSA"

    def test_json_schema_structure(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "ticket_id", "type": "int", "label": "Ticket ID", "required": True},
                {"name": "note", "type": "string", "label": "Note Text", "required": False},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert result.parameters["type"] == "object"
        props = result.parameters["properties"]
        assert "ticket_id" in props
        assert props["ticket_id"]["type"] == "integer"
        assert props["ticket_id"]["description"] == "Ticket ID"
        assert "note" in props
        assert props["note"]["type"] == "string"
        assert result.parameters["required"] == ["ticket_id"]

    def test_required_list_omitted_when_empty(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "optional_param", "type": "string", "label": "Optional"},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert "required" not in result.parameters

    def test_default_value_included(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "count", "type": "int", "label": "Count", "default_value": 10},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert result.parameters["properties"]["count"]["default"] == 10

    def test_none_default_value_not_included(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "count", "type": "int", "label": "Count", "default_value": None},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert "default" not in result.parameters["properties"]["count"]

    def test_empty_parameters_schema(self):
        tool = _make_registered_tool(parameters_schema=[])

        result = self.registry._to_tool_definition(tool)

        # Legacy Solution rows used [] for both zero-argument tools and tools
        # whose signatures were never indexed. Keep them callable until the
        # next Solution deploy backfills the real contract from source.
        assert result.parameters == {
            "type": "object",
            "properties": {},
            "additionalProperties": True,
        }

    def test_array_type_includes_items(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "systems_involved", "type": "list", "label": "Systems Involved"},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        prop = result.parameters["properties"]["systems_involved"]
        assert prop["type"] == "array"
        assert prop["items"] == {"type": "string"}

    def test_outer_schema_has_additional_properties_false(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "ticket_id", "type": "int", "label": "Ticket ID", "required": True},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert result.parameters["additionalProperties"] is False

    def test_object_type_has_additional_properties_true(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "fields", "type": "dict", "label": "Fields"},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        prop = result.parameters["properties"]["fields"]
        assert prop["type"] == "object"
        assert prop["additionalProperties"] is True

    def test_json_schema_field_is_preserved_when_present(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {
                    "name": "payload_items",
                    "type": "list",
                    "label": "Payload Items",
                    "json_schema": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": {"type": "integer"},
                        },
                    },
                },
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert result.parameters["properties"]["payload_items"] == {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": {"type": "integer"},
            },
            "description": "Payload Items",
        }

    def test_non_array_type_has_no_items(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "name", "type": "string", "label": "Name"},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert "items" not in result.parameters["properties"]["name"]

    def test_options_become_enum(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {
                    "name": "status",
                    "type": "string",
                    "label": "Status",
                    "options": [
                        {"label": "Open", "value": "open"},
                        {"label": "Closed", "value": "closed"},
                    ],
                },
            ],
        )

        result = self.registry._to_tool_definition(tool)

        prop = result.parameters["properties"]["status"]
        assert prop["enum"] == ["open", "closed"]

    def test_no_options_means_no_enum(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "name", "type": "string", "label": "Name"},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert "enum" not in result.parameters["properties"]["name"]

    def test_options_list_supports_plain_values_for_backwards_compatibility(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {
                    "name": "status",
                    "type": "string",
                    "label": "Status",
                    "options": ["open", "closed"],
                },
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert result.parameters["properties"]["status"]["enum"] == ["open", "closed"]

    def test_label_falls_back_to_name(self):
        tool = _make_registered_tool(
            parameters_schema=[
                {"name": "ticket_id", "type": "int"},
            ],
        )

        result = self.registry._to_tool_definition(tool)

        assert result.parameters["properties"]["ticket_id"]["description"] == "ticket_id"


# ── ToolRegistry.get_tool_definitions ─────────────────────────────────

@pytest.mark.parametrize(
    ("tool_description", "description", "expected"),
    [("For the model", "For people", "For the model"), (None, "For people", "For people"), (None, None, "")],
)
async def test_get_tool_definitions_describes_the_workflow(tool_description, description, expected):
    workflow = Workflow(
        id=uuid4(),
        name="Get Ticket",
        tool_description=tool_description,
        description=description,
        category="HaloPSA",
        parameters_schema=[{"name": "ticket_id", "type": "int"}],
        path="workflows/halo.py",
        function_name="get_ticket",
        type="tool",
        is_active=True,
    )
    result = MagicMock()
    result.fetchall.return_value = [workflow]
    result.scalars.return_value.all.return_value = [workflow]
    registry = ToolRegistry(session=MagicMock(execute=AsyncMock(return_value=result)))

    [definition] = await registry.get_tool_definitions([workflow.id])

    assert (definition.id, definition.name, definition.workflow_name) == (
        workflow.id, "halopsa_get_ticket", "Get Ticket",
    )
    assert definition.description == expected
    assert definition.parameters["properties"]["ticket_id"]["type"] == "integer"


async def test_get_tool_definitions_without_ids_reads_nothing():
    session = MagicMock(execute=AsyncMock())

    assert await ToolRegistry(session=session).get_tool_definitions([]) == []
    session.execute.assert_not_awaited()
