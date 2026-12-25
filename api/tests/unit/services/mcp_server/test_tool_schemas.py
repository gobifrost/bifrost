"""
Tests for tool schema generation — additionalProperties + array items.

Ensures outer schemas have additionalProperties: false, inner dict/object
params signal freeform keys to the LLM, and every array param carries an
`items` field (Gemini rejects array schemas without `items`).
"""

import pytest


@pytest.mark.parametrize(
    ("tool_id", "parameter", "expected"),
    [
        ("bifrost_agent_create", "tool_ids", {"type": "array", "items": {"type": "string"}}),
        ("bifrost_agent_list", "active_only", {"type": "boolean"}),
        ("bifrost_agent_create", "max_iterations", {"type": "integer"}),
        ("bifrost_claim_create", "query", {"type": "object", "additionalProperties": True}),
        (
            "bifrost_file_policy_set",
            "policies",
            {
                "anyOf": [
                    {"type": "array", "items": {"type": "object", "additionalProperties": True}},
                    {"type": "object", "additionalProperties": True},
                ]
            },
        ),
    ],
)
def test_a_parameter_keeps_its_declared_type(tool_id, parameter, expected):
    from src.services.mcp_server.server import get_system_tools

    tool = next(t for t in get_system_tools() if t["id"] == tool_id)
    assert tool["parameters"]["properties"][parameter] == expected


class TestSystemToolsOuterSchema:
    """Verify get_system_tools adds additionalProperties: false to outer schemas."""

    def test_all_system_tools_have_additional_properties_false(self):
        from src.services.mcp_server.server import get_system_tools

        tools = get_system_tools()
        assert len(tools) > 0, "Expected at least one system tool"

        for tool in tools:
            params = tool["parameters"]
            assert params.get("additionalProperties") is False, (
                f"Tool {tool['name']} ({tool['id']}) outer schema missing "
                f"additionalProperties: false"
            )

    def test_all_array_params_declare_items(self):
        """Every `type: array` schema must carry an `items` field.

        Gemini (Google AI Studio) rejects function declarations whose array
        parameters are missing `items`, while OpenAI and Anthropic accept the
        field. Emitting `items` unconditionally keeps all three providers
        happy.
        """
        from src.services.mcp_server.server import get_system_tools

        offenders: list[str] = []
        for tool in get_system_tools():
            for prop_name, prop_schema in tool["parameters"]["properties"].items():
                if prop_schema.get("type") == "array" and "items" not in prop_schema:
                    offenders.append(f"{tool['id']}.{prop_name}")

        assert not offenders, (
            "Found array params missing `items` (Gemini rejects these): "
            + ", ".join(offenders)
        )

    def test_workflow_execute_params_is_an_optional_object(self):
        from src.services.mcp_server.server import get_system_tools

        tool = next(t for t in get_system_tools() if t["id"] == "bifrost_workflow_execute")
        props = tool["parameters"]["properties"]

        assert props["workflow_id"] == {"type": "string"}
        assert props["params"] == {"type": "object", "additionalProperties": True}
        assert tool["parameters"]["required"] == ["workflow_id"]
