"""Cohere Embed v2 client for Cohere and Microsoft Foundry."""

from shared.ai_http_retry import ai_retry_context
from src.services.agent_runtime.retry_transport import get_ai_retry_http_client
from src.services.embeddings.base import BaseEmbeddingClient, EmbeddingConfig, EmbeddingPurpose

_MAX_BATCH_SIZE = 96


class CohereEmbeddingClient(BaseEmbeddingClient):
    def __init__(self, config: EmbeddingConfig):
        super().__init__(config)
        if config.endpoint is None:
            raise ValueError("Cohere embeddings require a configured endpoint.")
        self._url = f"{config.endpoint.rstrip('/')}/embed"
        self._client = get_ai_retry_http_client()

    async def embed(
        self, texts: list[str], *, purpose: EmbeddingPurpose = "document"
    ) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _MAX_BATCH_SIZE):
            batch = texts[start : start + _MAX_BATCH_SIZE]
            with ai_retry_context(
                provider="cohere", model=self.config.model, surface="embeddings"
            ):
                response = await self._client.post(
                    self._url,
                    headers={"Authorization": f"Bearer {self.config.api_key}"},
                    json={
                        "model": self.config.model,
                        "texts": batch,
                        "input_type": f"search_{purpose}",
                        "embedding_types": ["float"],
                    },
                )
            response.raise_for_status()
            embeddings = response.json()["embeddings"]["float"]
            if len(embeddings) != len(batch):
                raise ValueError("Cohere returned a different number of embeddings than requested.")
            vectors.extend(embeddings)
        return vectors
