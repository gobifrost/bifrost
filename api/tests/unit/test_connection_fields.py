"""Cross-provider field resolution, safe destinations and server branding."""
import base64
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

from PIL import Image
from pydantic import TypeAdapter, ValidationError
import pytest

from shared.connection_fields import ConnectionFields, render_scope, render_url
from src.services.connection_fields import ConnectionFieldsRequired, ResolvedField, inspect_fields, resolve_fields
from src.services.mcp_client.destination import bound_destination, destination
from src.services.mcp_client.icons import discover_icon

FIELDS = [
    {"key": "tenant_id", "label": "Tenant ID", "source_integration": "Directory"},
    {"key": "workspace", "label": "Workspace", "managed": False},
]


@pytest.mark.asyncio
async def test_values_have_explicit_provenance_and_never_borrow_personal_tenants():
    db = AsyncMock()
    db.execute.return_value = [("Directory", "from-mapping")]
    org = uuid4()
    values = {"workspace": "Engineering", "tenant_id": "untrusted"}
    resolved = await inspect_fields(db, FIELDS, org, {"tenant_id": "explicit"}, values)
    assert [(f.source, f.value) for f in resolved] == [("override", "explicit"), ("personal", "Engineering")]
    db.execute.assert_not_awaited()
    assert (await resolve_fields(db, FIELDS, org, {}, values))["tenant_id"] == "from-mapping"
    with pytest.raises(ConnectionFieldsRequired, match="Tenant ID"):
        await resolve_fields(db, FIELDS, None, {}, values)


def test_template_schema_rejects_duplicate_or_unusable_keys():
    adapter = TypeAdapter(ConnectionFields)
    with pytest.raises(ValidationError, match="unique"):
        adapter.validate_python(FIELDS * 2)
    with pytest.raises(ValidationError):
        adapter.validate_python([{"key": "tenant.id", "label": "Tenant"}])


def test_rendering_cannot_change_hosts_or_inject_another_scope():
    assert render_scope("mail/{name}", {"name": "two words"}) == "mail/two%20words"
    with pytest.raises(ValueError):
        render_url("https://{host}/api", {"host": "other.org"})
    for value in ("", "..", "bad/path", "%2f"):
        with pytest.raises(ValueError):
            render_url("https://api.example/{name}", {"name": value})


@pytest.mark.asyncio
async def test_destination_change_invalidates_issued_token():
    db = AsyncMock()
    server = SimpleNamespace(allow_personal_connections=True, is_active=True, organization_id=None, oauth_provider_id=uuid4(),
                             connection_fields=FIELDS, server_url="https://mail.example/{tenant_id}/{workspace}")
    conn = SimpleNamespace(id=uuid4(), organization_id=uuid4(), server=server, server_url_override=None,
                           client_id="bifrost", use_personal_connections=True, connection_field_overrides={"tenant_id": "first"})
    provider = SimpleNamespace(id=server.oauth_provider_id, token_url_defaults={}, audience=None,
                               authorization_url="https://auth.example/{tenant_id}/authorize",
                               token_url="https://auth.example/{tenant_id}/token",
                               scopes=["https://mail.example/{tenant_id}/.default"])
    personal = {"workspace": "inbox"}
    first = await destination(db, conn, provider, personal)
    assert first.url == "https://mail.example/first/inbox"
    assert first.token_url == "https://auth.example/first/token"
    assert first.scopes == ["https://mail.example/first/.default"]
    token = SimpleNamespace(user_id=uuid4(), provider_id=provider.id, organization_id=conn.organization_id,
                            mcp_field_values=personal, mcp_destination=first.fingerprint)
    assert await bound_destination(db, conn, token, provider) == first
    conn.connection_field_overrides["tenant_id"] = "second"
    with pytest.raises(ValueError, match="destination changed"):
        await bound_destination(db, conn, token, provider)


@pytest.mark.asyncio
async def test_mapping_provenance_omits_effective_values(monkeypatch):
    """Administrative mapping inspection exposes source labels, never resolved values."""
    from src.routers import integrations as integrations_router

    private_value = "tenant-from-another-connection"
    monkeypatch.setattr(
        integrations_router,
        "inspect_fields",
        AsyncMock(return_value=[ResolvedField("tenant_id", "Tenant ID", True, "mapping", private_value)]),
    )
    now = datetime.now(timezone.utc)
    mapping = SimpleNamespace(
        connection_field_overrides={},
        integration=SimpleNamespace(connection_fields=FIELDS),
        organization_id=uuid4(),
        oauth_token_id=None,
        id=uuid4(),
        integration_id=uuid4(),
        entity_id="entity",
        entity_name=None,
        created_at=now,
        updated_at=now,
    )

    db = AsyncMock()
    db.get.return_value = SimpleNamespace(connection_fields=FIELDS)

    result = await integrations_router._mapping_to_response(db, mapping)

    assert result.connection_field_sources[0].source == "mapping"
    assert "value" not in result.connection_field_sources[0].model_dump()
    assert private_value not in result.model_dump_json()


@pytest.mark.asyncio
async def test_mcp_provenance_omits_effective_values(monkeypatch):
    """MCP connection inspection follows the same non-sensitive projection."""
    from src.routers import mcp_connections as mcp_connections_router

    private_value = "tenant-from-another-connection"
    monkeypatch.setattr(
        mcp_connections_router,
        "inspect_fields",
        AsyncMock(return_value=[ResolvedField("tenant_id", "Tenant ID", True, "mapping", private_value)]),
    )
    now = datetime.now(timezone.utc)
    connection = SimpleNamespace(
        connection_field_overrides={},
        id=uuid4(),
        server_id=uuid4(),
        organization_id=uuid4(),
        client_id="client-id",
        use_personal_connections=True,
        token_endpoint_auth_method="client_secret_post",
        assertion_source_id=None,
        encrypted_client_secret="",
        server_url_override=None,
        available_in_chat=False,
        available_to_autonomous=False,
        service_oauth_token_id=None,
        service_oauth_token=None,
        tools=[],
        server=SimpleNamespace(connection_fields=FIELDS),
        created_at=now,
        updated_at=now,
    )

    result = await mcp_connections_router._connection_to_public(
        SimpleNamespace(db=AsyncMock()), connection
    )

    assert result.connection_field_sources[0].source == "mapping"
    assert "value" not in result.connection_field_sources[0].model_dump()
    assert private_value not in result.model_dump_json()


@pytest.mark.asyncio
async def test_logo_discovery_uses_valid_icon_and_preserves_user_upload():
    raw = BytesIO()
    Image.new("RGB", (32, 32), "red").save(raw, "PNG")
    src = "data:image/png;base64," + base64.b64encode(raw.getvalue()).decode()
    server = SimpleNamespace(logo_uploaded=False)
    await discover_icon(server, "https://mail.example/mcp", ["https://other.example/logo.png", "data:image/png;base64,!!", src])
    assert server.logo_thumbnail_content_type == "image/webp"
    server.logo_uploaded = True
    server.logo_thumbnail_version = "custom"
    await discover_icon(server, "https://mail.example/mcp", [src])
    assert server.logo_thumbnail_version == "custom"
