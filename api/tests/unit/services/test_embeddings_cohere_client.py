"""Verify Cohere v2 request and response formats at the HTTP boundary."""

import json

import httpx2
import pytest

from src.services.embeddings import cohere_client
from src.services.embeddings.base import EmbeddingConfig


@pytest.mark.asyncio
async def test_cohere_v2_sends_query_and_batched_document_embeddings(monkeypatch):
    requests: list[dict] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/providers/cohere/v2/embed"
        assert request.headers["Authorization"] == "Bearer test-key"
        body = json.loads(request.content)
        requests.append(body)
        return httpx2.Response(
            200, json={"embeddings": {"float": [[float(text)] for text in body["texts"]]}}
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(respond)) as transport:
        monkeypatch.setattr(cohere_client, "get_ai_retry_http_client", lambda: transport)
        client = cohere_client.CohereEmbeddingClient(
            EmbeddingConfig(
                api_key="test-key",
                model="my-cohere-deployment",
                endpoint="https://example.services.ai.azure.com/providers/cohere/v2",
                protocol="cohere",
            )
        )
        assert await client.embed_single("42", purpose="query") == [42.0]
        assert await client.embed([str(i) for i in range(97)]) == [[float(i)] for i in range(97)]

    assert requests[0] == {
        "model": "my-cohere-deployment",
        "texts": ["42"],
        "input_type": "search_query",
        "embedding_types": ["float"],
    }
    assert [len(request["texts"]) for request in requests[1:]] == [96, 1]
    assert all(request["input_type"] == "search_document" for request in requests[1:])
