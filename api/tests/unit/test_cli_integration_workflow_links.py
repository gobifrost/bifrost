import json
from unittest.mock import Mock
from uuid import uuid4

import click
import pytest

from bifrost.contracts import ApplicationCreate, ApplicationUpdate, IntegrationCreate, IntegrationUpdate
from bifrost.dto_flags import assemble_body


@pytest.mark.parametrize("dto", [IntegrationCreate, IntegrationUpdate])
@pytest.mark.asyncio
async def test_cli_link_json_file_and_clear(tmp_path, dto):
    link = {"workflow_id": str(uuid4()), "label": "Sync Now", "pinned": True}
    path = tmp_path / "links.yaml"
    path.write_text(json.dumps([link]))
    for value in (json.dumps(link), f"@{path}"):
        body = await assemble_body(dto, {"workflow_links": (value,)}, resolver=Mock())
        assert body == {"workflow_links": [link]}
    assert await assemble_body(dto, {"workflow_links": ("[]",)}, resolver=Mock()) == {"workflow_links": []}
    assert await assemble_body(dto, {}, resolver=Mock()) == {}


@pytest.mark.parametrize("dto", [IntegrationCreate, IntegrationUpdate])
@pytest.mark.asyncio
async def test_cli_connection_fields_and_personal_opt_in(dto, tmp_path):
    path = tmp_path / "fields.yaml"
    path.write_text("- key: tenant_id\n  label: Tenant ID\n  source_integration: Directory\n")
    args = {"connection_fields": (f"@{path}", '{"key":"site","label":"Site","managed":false}'),
            "allow_personal_connections": True}
    body = await assemble_body(dto, args, resolver=Mock())
    assert body == {"allow_personal_connections": True, "connection_fields": [
        {"key": "tenant_id", "label": "Tenant ID", "managed": True, "source_integration": "Directory"},
        {"key": "site", "label": "Site", "managed": False, "source_integration": None},
    ]}


@pytest.mark.parametrize("dto", [ApplicationCreate, ApplicationUpdate])
@pytest.mark.asyncio
async def test_cli_app_connection_requirements(dto):
    requirements = [{"kind": "mcp_server", "name": "Tasks"}, {"kind": "integration", "name": "Directory"}]
    args = {"connection_requirements": (json.dumps(requirements),)}
    assert await assemble_body(dto, args, resolver=Mock()) == {"connection_requirements": requirements}
    assert await assemble_body(dto, {"connection_requirements": ()}, resolver=Mock()) == {}
    assert await assemble_body(dto, {"connection_requirements": ("[]",)}, resolver=Mock()) == {"connection_requirements": []}
    with pytest.raises(click.BadParameter, match="kind"):
        await assemble_body(dto, {"connection_requirements": ('{"name":"Tasks"}',)}, resolver=Mock())
