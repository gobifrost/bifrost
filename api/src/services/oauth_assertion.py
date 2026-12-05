"""File-backed authentication for the outbound OAuth client credentials grant."""

import base64
import hashlib
import json
import os
import re
import stat
import time
from asyncio import IncompleteReadError, sleep, to_thread
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

import aiohttp

if TYPE_CHECKING:
    from src.config import OutboundOAuthAssertion

_MAX_ASSERTION_BYTES = 16_384
_MAX_RESPONSE_BYTES = 65_536
_JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\Z")
_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


class AssertionExchangeError(RuntimeError):
    """A safe error that carries no assertion or downstream response data."""


def assertion_binding(provider_id: UUID | None) -> "OutboundOAuthAssertion | None":
    from src.config import get_settings

    return get_settings().outbound_oauth_assertions.get(provider_id) if provider_id else None


def _read_assertion(path: Path) -> str:
    try:
        # Projected volumes can use symlinks and replace the file atomically.
        # Reject special files without blocking on a misconfigured FIFO.
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise AssertionExchangeError("OAuth assertion source is not a regular file")
            contents = stream.read(_MAX_ASSERTION_BYTES + 1)
    except OSError:
        raise AssertionExchangeError("OAuth assertion file is unavailable") from None

    if len(contents) > _MAX_ASSERTION_BYTES:
        raise AssertionExchangeError("OAuth assertion exceeds the size limit")
    try:
        assertion = contents.decode("ascii").strip()
        if not _JWT.fullmatch(assertion):
            raise ValueError
        claims_part = assertion.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(claims_part + "=" * (-len(claims_part) % 4)))
        expiry = claims.get("exp") if isinstance(claims, dict) else None
        if type(expiry) is not int:
            raise ValueError
    except (UnicodeError, ValueError):
        raise AssertionExchangeError("OAuth assertion has an invalid JWT or expiry") from None

    # This is a local freshness check. The provider validates the signature
    # and its configured issuer, subject and audience.
    if expiry <= time.time():
        raise AssertionExchangeError("OAuth assertion has expired")
    return assertion


async def exchange_assertion(
    binding: "OutboundOAuthAssertion",
    *,
    timeout: aiohttp.ClientTimeout,
    max_attempts: int,
) -> dict:
    """Exchange one fresh assertion per attempt, retaining only the access token."""
    used_assertions: set[bytes] = set()
    async with aiohttp.ClientSession(timeout=timeout) as session:
        for attempt in range(max_attempts):
            assertion = await to_thread(_read_assertion, binding.token_file)
            digest = hashlib.sha256(assertion.encode("ascii")).digest()
            if digest in used_assertions:
                raise AssertionExchangeError("A fresh OAuth assertion is unavailable for retry")
            used_assertions.add(digest)
            payload = {
                "grant_type": "client_credentials",
                "client_id": binding.client_id,
                "client_assertion_type": _ASSERTION_TYPE,
                "client_assertion": assertion,
            }
            if binding.scopes:
                payload["scope"] = " ".join(binding.scopes).replace(",", " ")
            if binding.audience:
                payload["audience"] = binding.audience

            try:
                async with session.post(binding.token_url, data=payload, allow_redirects=False) as response:
                    if 300 <= response.status < 400:
                        raise AssertionExchangeError("OAuth assertion endpoint returned a redirect")
                    if 200 <= response.status < 300:
                        return await _parse_response(response)
                    if response.status < 500:
                        raise AssertionExchangeError(
                            f"OAuth assertion endpoint rejected the request (HTTP {response.status})"
                        )
            except (aiohttp.ClientError, TimeoutError):
                pass  # Retry only if the deployment has supplied another assertion.

            del payload, assertion
            if attempt + 1 < max_attempts:
                await sleep(2 ** attempt)

    raise AssertionExchangeError("OAuth assertion endpoint could not complete the exchange")


async def _parse_response(response: aiohttp.ClientResponse) -> dict:
    try:
        # Bound the decoded response, including responses with no Content-Length.
        body = await response.content.readexactly(_MAX_RESPONSE_BYTES + 1)
    except IncompleteReadError as end:
        body = end.partial
    if len(body) > _MAX_RESPONSE_BYTES:
        raise AssertionExchangeError("OAuth assertion response exceeds the size limit")

    try:
        result = json.loads(body)
        token = result["access_token"]
        lifetime = result["expires_in"]
        if (
            not isinstance(token, str)
            or not token.strip()
            or result.get("token_type", "").lower() != "bearer"
            or type(lifetime) is not int
            or lifetime <= 0
        ):
            raise ValueError
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=lifetime)
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        raise AssertionExchangeError("OAuth assertion endpoint returned an invalid access token") from None

    return {"access_token": token, "expires_at": expires_at}
