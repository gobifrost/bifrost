"""OAuth metadata discovery for external MCP servers.

When an admin pastes a server URL in the "New MCP Server" form (mockup §3)
and clicks "Discover OAuth metadata", the router calls
``discover_oauth_metadata`` which fetches the two RFC-defined ``/.well-known``
endpoints and merges them into a single dict. Authorization-server metadata
is host-scoped; RFC 9728 protected-resource metadata preserves the MCP resource
path. The
result preserves each discovery document under its own key while retaining
the flattened fields consumed by the existing form. The payload is stored on
``MCPServer.discovery_metadata`` for diff-on-rediscovery later.

Per the design: 5-second timeout, no retries, no global client. These are
infrequent admin operations — the cost of a fresh ``httpx.AsyncClient`` per
call is negligible compared to the simplicity of not managing a long-lived
client. ``None`` is returned on 404 / connect timeout / invalid JSON; the
caller falls back to manual entry rather than retrying automatically (see
spec: "operators should know whether they're working from discovery or from
manual config").
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from urllib.parse import urlparse, urlunparse
from urllib.request import parse_http_list

import httpx

from src.services.oauth_discovery import _validate_discovery_url, discover_issuer, fetch_well_known

logger = logging.getLogger(__name__)


_DISCOVERY_TIMEOUT_SECONDS = 5.0
_AUTHZ_SERVER_PATH = "/.well-known/oauth-authorization-server"
_PROTECTED_RESOURCE_PATH = "/.well-known/oauth-protected-resource"
_PROTECTED_RESOURCE_FLAT_FIELDS = frozenset(
    {
        "resource",
        "authorization_servers",
        "bearer_methods_supported",
        "authorization_details_types_supported",
        "dpop_bound_access_tokens_required",
        "dpop_signing_alg_values_supported",
        "resource_documentation",
        "resource_name",
        "resource_policy_uri",
        "resource_signing_alg_values_supported",
        "resource_encryption_alg_values_supported",
        "resource_encryption_enc_values_supported",
        "resource_tos_uri",
        "scopes_supported",
        "jwks_uri",
        "signed_metadata",
        "tls_client_certificate_bound_access_tokens",
        # Compatibility alias used by existing MCP server templates.
        "audience",
    }
)


def _well_known_base(server_url: str) -> str:
    """Strip path/query/fragment to get the scheme://host[:port] base.

    The two ``/.well-known`` endpoints live at the *server's host*, not at
    sub-paths beneath the MCP endpoint. A vendor whose MCP endpoint is at
    ``https://graph.microsoft.com/v1.0/copilot/mcp`` exposes discovery at
    ``https://graph.microsoft.com/.well-known/...``.
    """
    parsed = urlparse(server_url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid server_url: {server_url!r}")
    return urlunparse((parsed.scheme, parsed.netloc, "", "", "", ""))


def _protected_resource_metadata_url(server_url: str) -> str:
    """Build the RFC 9728 path-aware protected-resource metadata URL."""
    parsed = urlparse(server_url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid server_url: {server_url!r}")
    resource_path = parsed.path.rstrip("/")
    well_known_path = f"{_PROTECTED_RESOURCE_PATH}{resource_path}"
    return urlunparse(
        (parsed.scheme, parsed.netloc, well_known_path, "", "", "")
    )


async def _challenge_metadata(client: httpx.AsyncClient, server_url: str) -> dict[str, Any] | None:
    """Ask an MCP endpoint for its RFC 9728 location when conventional paths are absent.

    Read headers only. A successful Streamable HTTP GET can remain open indefinitely.
    Do not send an initialize request, credentials or cookies from earlier discovery.
    """
    try:
        await asyncio.to_thread(_validate_discovery_url, server_url)
        client.cookies.clear()
        async with client.stream("GET", server_url, headers={"Accept": "text/event-stream"}) as response:
            if response.status_code != 401:
                return None
            challenges = response.headers.get_list("www-authenticate")
    except (httpx.RequestError, ValueError):
        return None
    for challenge in challenges:
        scheme, _, parameters = challenge.partition(" ")
        if scheme.lower() != "bearer":
            continue
        for item in parse_http_list(parameters):
            name, _, value = item.partition("=")
            if name.strip().lower() != "resource_metadata":
                continue
            url = value.strip().strip('"')
            client.cookies.clear()
            document = await fetch_well_known(client, url)
            if document and document.get("resource") == server_url:
                return document
            return None
    return None


async def discover_oauth_metadata(server_url: str) -> dict[str, Any] | None:
    """Discover OAuth metadata for an MCP server via ``/.well-known``.

    Fetches ``/.well-known/oauth-authorization-server`` from the server host
    and the RFC 9728 path-aware protected-resource metadata URL (falling back
    to the host-root URL), then preserves them separately. Flattened compatibility fields are also
    returned for the form; the protected-resource document takes precedence
    for resource-scoped fields.

    Args:
        server_url: The MCP resource URL. Query and fragment are ignored;
            its path is retained for protected-resource metadata discovery.

    Returns:
        Metadata dict on success, including separate authorization-server and
        protected-resource documents, or ``None`` when neither endpoint is
        reachable / returns valid JSON.
    """
    try:
        base = _well_known_base(server_url)
    except ValueError as exc:
        logger.warning("MCP discovery: %s", exc)
        return None

    timeout = httpx.Timeout(_DISCOVERY_TIMEOUT_SECONDS)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        authz_doc = await fetch_well_known(client, base + _AUTHZ_SERVER_PATH)
        # MCP authorization spec: try the path-inserted RFC 9728 URL first,
        # then fall back to the host root.
        resource_url = _protected_resource_metadata_url(server_url)
        resource_doc = await fetch_well_known(client, resource_url)
        root_resource_url = base + _PROTECTED_RESOURCE_PATH
        if resource_doc is None and resource_url != root_resource_url:
            resource_doc = await fetch_well_known(client, root_resource_url)

        if resource_doc is None:
            resource_doc = await _challenge_metadata(client, server_url)

        # A protected-resource document may advertise the authorization
        # server responsible for this resource. Discover its OIDC document
        # instead of assuming the MCP server host also owns OAuth metadata.
        # Each URL is SSRF-checked by fetch_well_known; redirects are never
        # followed, and no registration request is made.
        advertised_servers = (
            resource_doc.get("authorization_servers")
            if resource_doc is not None
            else None
        )
        if isinstance(advertised_servers, list) and advertised_servers:
            # An advertised issuer replaces any unrelated document at the resource host.
            authz_doc = None
            for issuer in advertised_servers[:3]:
                if not isinstance(issuer, str):
                    continue
                discovered = await discover_issuer(client, issuer)
                if discovered is not None:
                    authz_doc = discovered
                    break

    if authz_doc is None and resource_doc is None:
        return None

    merged: dict[str, Any] = {
        "authorization_server_metadata": authz_doc,
        "protected_resource_metadata": resource_doc,
    }
    if authz_doc:
        merged.update(authz_doc)
    if resource_doc:
        # RFC 9728 metadata may override only resource-scoped compatibility
        # fields. In particular, never allow it to replace the authorization
        # server's issuer or endpoints in the flattened snapshot.
        merged.update(
            {
                key: value
                for key, value in resource_doc.items()
                if key in _PROTECTED_RESOURCE_FLAT_FIELDS
            }
        )

    return merged
