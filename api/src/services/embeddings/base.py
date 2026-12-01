"""
Embedding Service Base Interface

Abstract base class and configuration for embedding providers.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Literal

from src.models.contracts.llm import EmbeddingProtocol


# Default embedding model - 1536 dimensions, good balance of quality and cost
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIMENSIONS = 1536
EmbeddingPurpose = Literal["document", "query"]


@dataclass
class EmbeddingConfig:
    """Configuration for embedding client."""

    api_key: str
    model: str = DEFAULT_EMBEDDING_MODEL
    dimensions: int = EMBEDDING_DIMENSIONS
    endpoint: str | None = None
    protocol: EmbeddingProtocol = "openai"


class BaseEmbeddingClient(ABC):
    """
    Abstract base class for embedding providers.

    Implementations must provide embedding generation for text.
    """

    def __init__(self, config: EmbeddingConfig):
        self.config = config

    @abstractmethod
    async def embed(
        self, texts: list[str], *, purpose: EmbeddingPurpose = "document"
    ) -> list[list[float]]:
        """
        Generate embeddings for a list of texts.

        Args:
            texts: List of text strings to embed
            purpose: Whether the text will be indexed or used to query the index.

        Returns:
            List of embedding vectors (each is a list of floats)
        """
        ...

    async def embed_single(
        self, text: str, *, purpose: EmbeddingPurpose = "document"
    ) -> list[float]:
        """
        Generate embedding for a single text.

        Args:
            text: Text string to embed
            purpose: Whether the text will be indexed or used to query the index.

        Returns:
            Embedding vector as a list of floats
        """
        return (await self.embed([text], purpose=purpose))[0]

    @property
    def model_name(self) -> str:
        """Return the model name."""
        return self.config.model

    @property
    def dimensions(self) -> int:
        """Return the embedding dimensions."""
        return self.config.dimensions
