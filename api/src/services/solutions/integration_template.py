"""Build a secret-scrubbed, portable skeleton of an Integration for a Solution
connection declaration. Carries the fill-out shape (config schema, OAuth provider
shape, data provider) but NEVER client_id/client_secret/tokens/mappings/org ids.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

# Safe OAuthProvider fields to carry. Everything not listed is dropped — in
# particular client_id, encrypted_client_secret, organization_id, status*,
# tokens, last_token_refresh.
_SAFE_OAUTH_FIELDS = (
    "provider_name", "display_name", "oauth_flow_type", "authorization_url",
    "token_url", "audience", "entity_id_source", "scopes",
)

_SAFE_CONNECTION_TEMPLATE_FIELDS = (
    "name",
    "connection_fields",
    "allow_personal_connections",
    "entity_id_name",
    "workflow_links",
    "config_schema",
    "oauth",
)


def build_oauth_template(provider: Any) -> dict[str, Any] | None:
    """Return the portable OAuth shape for either supported connection kind."""
    if provider is None:
        return None
    return {field: getattr(provider, field, None) for field in _SAFE_OAUTH_FIELDS}


def scrub_connection_template(template: object, *, kind: str = "integration") -> dict[str, Any]:
    """Return only portable, credential-free connection declaration fields.

    Capture constructs this shape from live ORM rows, but Solution export can
    also encounter declarations persisted from older packages.  Keep that
    export boundary defensive so a legacy template cannot re-publish tenant
    defaults, callback URLs, or arbitrary provider metadata.
    """
    if not isinstance(template, dict):
        return {}
    scrubbed = {
        field: deepcopy(template[field])
        for field in _SAFE_CONNECTION_TEMPLATE_FIELDS
        if field in template and field != "oauth"
    }
    if "oauth" in template:
        oauth = template["oauth"]
        # A destination admin binds an existing MCP server. Issuer URLs can
        # contain a source tenant ID, and the destination never uses them.
        oauth_fields = ("scopes",) if kind == "mcp_server" else _SAFE_OAUTH_FIELDS
        scrubbed["oauth"] = (
            {field: deepcopy(oauth[field]) for field in oauth_fields if field in oauth}
            if isinstance(oauth, dict)
            else None
        )
    return scrubbed


def build_integration_template(integration: Any) -> dict[str, Any]:
    config_schema = [
        {
            "key": s.key, "type": s.type, "required": bool(s.required),
            "description": s.description, "options": s.options,
            "option_labels": s.option_labels,
            "position": s.position,
        }
        for s in (integration.config_schema or [])
    ]
    oauth = build_oauth_template(getattr(integration, "oauth_provider", None))
    return scrub_connection_template({
        "name": integration.name,
        "connection_fields": list(getattr(integration, "connection_fields", None) or []),
        "allow_personal_connections": bool(
            getattr(integration, "allow_personal_connections", False)
        ),
        "entity_id_name": getattr(integration, "entity_id_name", None),
        "workflow_links": list(getattr(integration, "workflow_links", None) or []),
        "config_schema": config_schema,
        "oauth": oauth,
    })


def build_mcp_server_template(server: Any) -> dict[str, Any]:
    """Build the portable, credential-free portion of an MCP declaration.

    MCP servers use the same OAuth provider model as Integrations, so their
    requested scopes must travel through a Solution and be reviewed at the
    destination as well. The server URL and connection credentials remain
    destination-owned and are intentionally excluded.
    """
    return scrub_connection_template({
        "name": server.name,
        "connection_fields": list(getattr(server, "connection_fields", None) or []),
        "allow_personal_connections": bool(
            getattr(server, "allow_personal_connections", False)
        ),
        "oauth": build_oauth_template(getattr(server, "oauth_provider", None)),
    }, kind="mcp_server")
