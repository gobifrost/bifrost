"""Import the server's optional, untrusted icon during catalog discovery."""
import asyncio
import base64
from urllib.parse import urlsplit

import httpx

from shared.logo_processing import LOGO_MAX_SOURCE_BYTES, ProcessedLogo, process_logo
from src.models.orm.external_mcp import MCPServer


def set_logo(server: MCPServer, logo: ProcessedLogo | None, *, uploaded: bool) -> None:
    server.logo_thumbnail_data = logo.thumbnail_data if logo else None
    server.logo_thumbnail_content_type = logo.thumbnail_content_type if logo else None
    server.logo_thumbnail_version = logo.thumbnail_version if logo else None
    server.logo_uploaded = uploaded


async def _icon_data(src: str, endpoint: str) -> tuple[bytes, str]:
    if src.startswith("data:"):
        header, _, data = src.partition(",")
        if not header.endswith(";base64") or len(data) > 4 * ((LOGO_MAX_SOURCE_BYTES + 2) // 3):
            raise ValueError("Invalid inline icon")
        return base64.b64decode(data, validate=True), header[5:-7]
    url, base = urlsplit(src), urlsplit(endpoint)
    if url.scheme != "https" or url.netloc != base.netloc or url.username is not None:
        raise ValueError("Use an HTTPS icon on the MCP server's own host")
    # No cookies, OAuth credentials or redirects to another destination.
    async with httpx.AsyncClient(timeout=3, follow_redirects=False) as client:
        async with client.stream("GET", src) as response:
            response.raise_for_status()
            buf = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(buf) + len(chunk) > LOGO_MAX_SOURCE_BYTES:
                    raise ValueError("Oversized icon")
                buf.extend(chunk)
            return bytes(buf), response.headers.get("content-type", "").split(";")[0]


async def discover_icon(server: MCPServer, endpoint: str, sources: list[str]) -> None:
    if server.logo_uploaded:
        return
    for src in sources[:3]:
        try:
            data, media_type = await asyncio.wait_for(_icon_data(src, endpoint), timeout=4)
            logo = await asyncio.to_thread(process_logo, data, media_type)
        except (httpx.HTTPError, ValueError, TimeoutError, OSError):
            continue
        set_logo(server, logo, uploaded=False)
        return
