"""Retry policy shared by GitHub App and Git data requests."""
import asyncio
import math
import random
import re
import time
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import httpx


def rate_limited(response: httpx.Response) -> bool:
    return response.status_code == 429 or (
        response.status_code == 403 and (
            response.headers.get("X-RateLimit-Remaining") == "0" or "Retry-After" in response.headers
        )
    )


def retry_delay(response: httpx.Response) -> int | None:
    """Honor the later applicable deadline. Never shorten a server-directed wait."""
    waits = []
    after = response.headers.get("Retry-After")
    if isinstance(after, str):
        try:
            waits.append(int(after) if after.isdecimal() else math.ceil(parsedate_to_datetime(after).timestamp() - time.time()))
        except (ValueError, TypeError, OverflowError, OSError):
            waits.append(60)
    reset = response.headers.get("X-RateLimit-Reset")
    if rate_limited(response) and isinstance(reset, str) and reset.isdecimal() and len(reset) <= 12:
        waits.append(math.ceil(int(reset) - time.time()))
    if waits:
        return max(0, *waits)
    return 60 if rate_limited(response) else None


async def github_request(client: httpx.AsyncClient, method: str, path: str, **kwargs) -> httpx.Response:
    """Retry reads and installation token minting only. Leave long waits to the caller."""
    if (
        not path.startswith("/")
        or any(part in {"", ".", ".."} for part in path[1:].split("/"))
        or re.search(r"[\\\x00-\x1f\x7f]", path)
    ):
        raise ValueError("Invalid GitHub API path")
    # The caller supplies a path only. Encode delimiters in refs as data,
    # and let httpx serialize query parameters separately.
    url = "https://api.github.com" + quote(path, safe="/")
    mint = method == "POST" and bool(re.fullmatch(
        r"/app/installations/[1-9][0-9]*/access_tokens", path,
    ))
    attempts = 3 if method in {"GET", "HEAD"} or mint else 1
    deadline = time.monotonic() + 8
    for attempt in range(attempts):
        delay = random.uniform(0.1, 0.25) * 2**attempt
        try:
            response = await client.request(method=method, url=url, **kwargs)
        except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
            # A lost response can mean GitHub already issued a token. Only
            # retry minting when the request could not have been sent.
            if mint and not isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout)):
                raise
            if attempt + 1 == attempts or time.monotonic() + delay > deadline:
                raise
        else:
            if mint and not rate_limited(response):
                return response
            if attempt + 1 == attempts or (
                response.status_code not in {408, 500, 502, 503, 504} and not rate_limited(response)
            ):
                return response
            delay += retry_delay(response) or 0
            if delay > 2.5 or time.monotonic() + delay > deadline:
                return response
        await asyncio.sleep(delay)
    raise AssertionError("Unreachable")
