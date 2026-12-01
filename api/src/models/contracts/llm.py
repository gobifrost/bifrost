"""
LLM Configuration Pydantic Models

Request/response models for LLM admin endpoints.
"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

class LLMModelInfo(BaseModel):
    """Model information with both ID and display name.

    Catalog fields are filled when the model is in the models.dev catalog and
    left empty for models listed live from a custom endpoint.
    """

    id: str
    display_name: str
    output_modalities: list[str] | None = None
    input_modalities: list[str] | None = None
    context_window: int | None = None
    max_output_tokens: int | None = None
    # USD per million tokens, as decimal strings.
    input_price: str | None = None
    output_price: str | None = None
    cache_read_price: str | None = None
    tool_call: bool | None = None
    # Values a profile may choose for reasoning; empty when the model has no
    # reasoning control (or the catalog does not know the model).
    reasoning_choices: list[str] = Field(default_factory=list)

# =============================================================================
# Embedding Configuration
# =============================================================================


EmbeddingProtocol = Literal["openai", "openai_input_type", "cohere"]


class EmbeddingConfigResponse(BaseModel):
    """Embedding configuration response (API key is never returned)."""

    connection_id: UUID | None = None
    model: str = "text-embedding-3-small"
    protocol: EmbeddingProtocol = "openai"
    dimensions: int = 1536  # Last-known vector size; informational only.
    endpoint: str | None = None  # Resolved endpoint (dedicated, inherited, or null = OpenAI default).
    is_configured: bool = True
    api_key_set: bool = False
    uses_llm_key: bool = False  # True if falling back to LLM provider's key.


class EmbeddingConfigRequest(BaseModel):
    """Request to set dedicated embedding configuration."""

    connection_id: UUID = Field(
        ...,
        description="Provider connection to use for embeddings.",
    )
    model: str = Field(
        "text-embedding-3-small",
        description="Embedding model identifier",
    )
    protocol: EmbeddingProtocol | None = Field(
        None,
        description="Override the API format. Omit to match the provider connection.",
    )
    confirm_reindex: bool = Field(
        default=False,
        description=(
            "When the embedding configuration changes or stale vectors exist and "
            "there are existing knowledge or memory vectors, the first POST returns "
            "needs_reindex_confirmation. Re-POST with this flag set to true to "
            "persist the new config and trigger a reindex."
        ),
    )


class EmbeddingTestRequest(BaseModel):
    """Request to test an embedding configuration before saving."""

    api_key: str | None = Field(
        None,
        description="API key to test. Omit to use the saved key.",
    )
    model: str = Field(
        "text-embedding-3-small",
        description="Embedding model identifier",
    )
    endpoint: str | None = Field(
        None,
        description="Endpoint URL to test against. Null/empty means OpenAI default.",
    )


class EmbeddingTestResponse(BaseModel):
    """Response from testing embedding configuration."""

    success: bool
    message: str
    dimensions: int | None = None
    models: list[str] | None = None  # Embedding-capable model ids when endpoint exposes them.


class EmbeddingReindexResponse(BaseModel):
    """Response from triggering an on-demand embedding reindex."""

    notification_id: str = Field(
        ...,
        description=(
            "Notification ID — subscribe via WebSocket on `notification:{user_id}` "
            "to track progress, cancel via DELETE /api/notifications/{id}."
        ),
    )
    row_count: int = Field(
        ...,
        description="Number of stored knowledge and memory vectors that will be rebuilt.",
    )


class EmbeddingConfigSaveResponse(BaseModel):
    """
    Response from POST /embedding-config.

    Two shapes:
    - Save persisted: `saved=True`, `config` populated, `notification_id` set if
      a confirmed reindex was kicked off.
    - Confirmation needed: `saved=False`, `needs_reindex_confirmation=True`,
      and the reindex details populated. Re-POST with `confirm_reindex: true`
      to proceed.
    """

    saved: bool
    config: EmbeddingConfigResponse | None = None
    notification_id: str | None = Field(
        default=None,
        description="Set when a reindex was triggered alongside the save.",
    )
    needs_reindex_confirmation: bool = False
    reason: str | None = Field(
        default=None,
        description="Why confirmation is required (e.g. 'dim_change').",
    )
    old_dim: int | None = None
    new_dim: int | None = None
    old_model: str | None = None
    new_model: str | None = None
    row_count: int | None = Field(
        default=None,
        description="Rows that would be re-embedded if confirmed.",
    )
