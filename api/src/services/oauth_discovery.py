"""Public OAuth metadata discovery shared by Integrations and MCP."""
import asyncio
from typing import Any
from urllib.parse import urlparse, urlunparse

import httpx

from shared.url_safety import validate_public_https_url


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


def discovery_client(*, timeout: float) -> httpx.AsyncClient:
    # An IP can host distinct issuers. Each request needs its own TLS session
    # and must use the same destination we validated, even with a proxy configured.
    return httpx.AsyncClient(
        timeout=timeout, follow_redirects=False, trust_env=False,
        limits=httpx.Limits(max_keepalive_connections=0),
    )


async def discovery_request(url: str, *, accept: str) -> httpx.Request:
    """Connect to the checked address while verifying TLS for the original authority."""
    target = httpx.URL(url)
    if target.userinfo or target.fragment or target.scheme != "https" or not target.host:
        raise ValueError("Expected an HTTPS metadata URL without credentials or fragment")
    address = await asyncio.to_thread(validate_public_https_url, str(target))
    # Build a fresh request without cookies or authorization from previous responses.
    return httpx.Request(
        "GET",
        httpx.URL(scheme="https", host=address, port=target.port, raw_path=target.raw_path),
        headers={"Host": target.netloc.decode("ascii"), "Accept": accept},
        extensions={"sni_hostname": target.raw_host.decode("ascii")},
    )


async def fetch_well_known(
    client: httpx.AsyncClient, url: str
) -> dict[str, Any] | None:
    """Fetch a single metadata document. No response may redirect discovery."""
    try:
        request = await discovery_request(url, accept="application/json")
        response = await client.send(request)
        if response.status_code != 200:
            return None
        body = response.json()
    except (httpx.RequestError, httpx.InvalidURL, ValueError):
        return None
    return body if isinstance(body, dict) else None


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
    async with discovery_client(timeout=5) as client:
        document = await discover_issuer(client, issuer)
    if not document:
        raise ValueError("The issuer did not return OAuth metadata.")
    validate_public_client(document)
    endpoints = []
    for key in ("authorization_endpoint", "token_endpoint"):
        url = document.get(key)
        if not isinstance(url, str) or urlparse(url).username is not None or urlparse(url).fragment:
            raise ValueError("The issuer returned invalid OAuth endpoints.")
        await asyncio.to_thread(validate_public_https_url, url)
        endpoints.append(url)
    return endpoints[0], endpoints[1]
