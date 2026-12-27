"""Ref resolution shared by the REST-bridge tools."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest

from src.services.mcp_server.tools import configs, integrations, roles, workflow

_ROLE_ID = "11111111-2222-3333-4444-555555555555"

# Each tool takes the ref under test as its first argument.
_TOOLS = [
    (roles, roles.bifrost_role_get, "role", ()),
    (roles, roles.bifrost_role_inclusion_grant, "role", (_ROLE_ID,)),
    (configs, configs.bifrost_config_delete, "config", ()),
    (integrations, integrations.bifrost_integration_get, "integration", ()),
    (workflow, workflow.bifrost_workflow_role_revoke, "workflow", (_ROLE_ID,)),
]


def _bridge(rows):
    @asynccontextmanager
    async def rest_client(_context):
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=rows))
        async with httpx.AsyncClient(transport=transport, base_url="http://bridge") as client:
            yield client

    return rest_client


@pytest.mark.parametrize(("module", "tool", "kind", "rest"), _TOOLS)
async def test_unknown_ref_is_a_tool_error(monkeypatch, module, tool, kind, rest):
    monkeypatch.setattr(module, "rest_client", _bridge([]))

    result = await tool(SimpleNamespace(), "Missing", *rest)

    assert result.is_error
    assert result.structured_content == {
        "error": f"could not resolve {kind} 'Missing'", "kind": kind, "value": "Missing",
    }


async def test_ambiguous_ref_lists_the_candidates(monkeypatch):
    rows = [{"id": _ROLE_ID, "name": "Tech"}, {"id": _ROLE_ID[:-1] + "6", "name": "Tech"}]
    monkeypatch.setattr(roles, "rest_client", _bridge(rows))

    result = await roles.bifrost_role_inclusion_revoke(SimpleNamespace(), _ROLE_ID, "Tech")

    assert result.structured_content is not None
    assert result.structured_content["error"] == "could not resolve role 'Tech'"
    assert [c["uuid"] for c in result.structured_content["candidates"]] == [r["id"] for r in rows]


@pytest.mark.parametrize(("module", "tool", "kind", "rest"), _TOOLS)
async def test_bridge_auth_failure_is_not_reported_as_a_bad_ref(monkeypatch, module, tool, kind, rest):
    @asynccontextmanager
    async def rest_client(_context):
        raise RuntimeError("credential is no longer valid")
        yield

    monkeypatch.setattr(module, "rest_client", rest_client)

    with pytest.raises(RuntimeError, match="credential is no longer valid"):
        await tool(SimpleNamespace(), _ROLE_ID, *rest)
