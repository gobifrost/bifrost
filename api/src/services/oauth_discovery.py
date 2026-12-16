"""Public OAuth metadata discovery shared by Integrations and MCP."""
import asyncio
import logging
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

from shared.url_safety import validate_public_https_url

logger = logging.getLogger(__name__)


def _oidc_discovery_url(issuer: str) -> str:
    """Return the OIDC discovery document for an advertised issuer URL."""
    parsed = urlparse(issuer)
    if not parsed.scheme or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("Invalid authorization server issuer")
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            f"{parsed.path.rstrip('/')}/.well-known/openid-configuration",
            "",
            "",
            "",
        )
    )


def _oauth_authorization_server_metadata_url(issuer: str) -> str:
    """Return the RFC 8414 metadata URL, including a path-qualified issuer."""
    parsed = urlparse(issuer)
    if not parsed.scheme or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("Invalid authorization server issuer")
    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            f"/.well-known/oauth-authorization-server{parsed.path.rstrip('/')}",
            "",
            "",
            "",
        )
    )


def _validate_discovery_url(url: str) -> None:
    """Use the shared public-HTTPS guard before every untrusted fetch."""
    validate_public_https_url(url)


async def fetch_well_known(
    client: httpx.AsyncClient, url: str
) -> dict[str, Any] | None:
    """Fetch a single ``/.well-known`` endpoint, returning its JSON body or None."""
    try:
        await asyncio.to_thread(_validate_discovery_url, url)
        response = await client.get(url)
    except (httpx.TimeoutException, httpx.ConnectError, httpx.RequestError, ValueError) as exc:
        logger.debug(
            "OAuth discovery: %s unreachable (%s)", url, exc.__class__.__name__
        )
        return None

    if response.status_code == 404:
        logger.debug("OAuth discovery: %s returned 404", url)
        return None
    if response.status_code != 200:
        logger.warning(
            "OAuth discovery: %s returned %s", url, response.status_code
        )
        return None

    try:
        body = response.json()
    except ValueError:
        logger.warning("OAuth discovery: %s returned non-JSON body", url)
        return None

    if not isinstance(body, dict):
        logger.warning(
            "OAuth discovery: %s returned non-object JSON (%s)", url, type(body).__name__
        )
        return None

    return body


async def discover_issuer(client: httpx.AsyncClient, issuer: str) -> dict[str, Any] | None:
    """Accept endpoints only from a document naming the requested issuer."""
    try:
        parsed = urlparse(issuer)
        if parsed.username is not None or parsed.password is not None or parsed.params:
            return None
        urls = (_oidc_discovery_url(issuer), _oauth_authorization_server_metadata_url(issuer))
    except ValueError:
        return None
    for url in urls:
        document = await fetch_well_known(client, url)
        if document is not None and document.get("issuer") == issuer:
            return document
    return None


def validate_public_client(document: dict[str, Any]) -> None:
    """Reject issuer capabilities that rule out the Bifrost URL client."""
    if document.get("client_id_metadata_document_supported") is not True:
        raise ValueError("The issuer did not confirm support for client metadata. Check the issuer URL.")
    # Public clients send no client authentication. Some issuers list only
    # credential-bearing authentication methods even for working URL clients.
    # Keep the explicit client metadata and PKCE checks authoritative.
    methods = document.get("code_challenge_methods_supported")
    if methods is not None and (not isinstance(methods, list) or "S256" not in methods):
        raise ValueError("The issuer does not support S256 PKCE.")
    grants = document.get("grant_types_supported")
    if grants is not None and (not isinstance(grants, list) or "authorization_code" not in grants):
        raise ValueError("The issuer does not support authorization code grants.")


async def discover_public_client(issuer: str) -> tuple[str, str]:
    """Discover a public client flow with a URL client ID and S256 PKCE."""
    async with httpx.AsyncClient(timeout=5, follow_redirects=False) as client:
        document = await discover_issuer(client, issuer)
    if not document:
        raise ValueError("The issuer did not return OAuth metadata.")
    validate_public_client(document)
    endpoints = []
    for key in ("authorization_endpoint", "token_endpoint"):
        url = document.get(key)
        if not isinstance(url, str) or urlparse(url).username is not None or urlparse(url).fragment:
            raise ValueError("The issuer returned invalid OAuth endpoints.")
        await asyncio.to_thread(_validate_discovery_url, url)
        endpoints.append(url)
    return endpoints[0], endpoints[1]
