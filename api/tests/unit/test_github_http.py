from unittest.mock import AsyncMock

import httpx
import pytest

from shared import github_http as http


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path", [("GET", "/app"), ("POST", "/app/installations/17/access_tokens")])
async def test_transient_errors_recover_with_bounded_jitter(monkeypatch, method, path):
    sleep = AsyncMock()
    monkeypatch.setattr(http.asyncio, "sleep", sleep)
    client = AsyncMock()
    client.request.side_effect = (
        [httpx.ReadTimeout("timeout"), httpx.Response(503), httpx.Response(200)] if method == "GET" else
        [httpx.ConnectTimeout("timeout"), httpx.Response(429, headers={"Retry-After": "0"}), httpx.Response(201)]
    )
    result = await http.github_request(client, method, path)
    assert result.is_success and client.request.await_count == 3
    first, second = [call.args[0] for call in sleep.await_args_list]
    assert 0.1 <= first <= 0.25 and 0.2 <= second <= 0.5


@pytest.mark.asyncio
@pytest.mark.parametrize("method,status,headers", [
    ("PATCH", 503, {}), ("POST", 500, {}), ("GET", 403, {}), ("GET", 401, {}), ("GET", 404, {}),
    ("GET", 429, {"Retry-After": "15"}), ("GET", 403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "150"}),
])
async def test_never_replay_writes_denials_or_long_waits(monkeypatch, method, status, headers):
    monkeypatch.setattr(http.time, "time", lambda: 100)
    client = AsyncMock()
    client.request.return_value = httpx.Response(status, headers=headers)
    result = await http.github_request(client, method, "/app/hook/config")
    assert result.status_code == status
    client.request.assert_awaited_once()


@pytest.mark.asyncio
async def test_retry_after_http_date_and_exhaustion(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr(http.asyncio, "sleep", sleep)
    monkeypatch.setattr(http.time, "time", lambda: 100)
    client = AsyncMock()
    client.request.return_value = httpx.Response(429, headers={"Retry-After": "Thu, 01 Jan 1970 00:01:41 GMT"})
    result = await http.github_request(client, "GET", "/app")
    assert result.status_code == 429 and client.request.await_count == 3
    assert all(call.args[0] >= 1 for call in sleep.await_args_list)

@pytest.mark.asyncio
async def test_ambiguous_token_mint_is_not_replayed():
    client = AsyncMock()
    client.request.side_effect = httpx.ReadTimeout("response lost")
    with pytest.raises(httpx.ReadTimeout):
        await http.github_request(client, "POST", "/app/installations/17/access_tokens")
    client.request.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["https://example.org/app", "//example.org/app", "/a/../b", "/./app", "/a\\b", "/a\nb"])
async def test_invalid_api_path_never_reaches_transport(path):
    client = AsyncMock()
    with pytest.raises(ValueError, match="Invalid GitHub API path"):
        await http.github_request(client, "GET", path)
    client.request.assert_not_awaited()


@pytest.mark.asyncio
async def test_ref_delimiters_are_data_and_pagination_is_separate():
    transport = httpx.MockTransport(lambda request: httpx.Response(200))
    async with httpx.AsyncClient(transport=transport) as client:
        response = await http.github_request(
            client, "GET", "/repos/org/repo/commits/tags/v1+build#test?page=9", params={"page": 2},
        )
    assert str(response.request.url) == "https://api.github.com/repos/org/repo/commits/tags/v1%2Bbuild%23test%3Fpage%3D9?page=2"
