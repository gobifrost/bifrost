"""AI provider connection and reusable model profile ORM models."""

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, query_expression, relationship

from src.models.orm.base import Base

if TYPE_CHECKING:
    from src.models.orm.agents import Agent


class AIProviderConnection(Base):
    """Named credentials and endpoint for an AI provider."""

    __tablename__ = "ai_provider_connections"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    endpoint: Mapped[str | None] = mapped_column(String(500), nullable=True)
    encrypted_api_key: Mapped[str] = mapped_column(Text, nullable=False)
    anthropic_prompt_cache_supported: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True
    )
    # models.dev provider id this connection was created from. Null for a
    # custom endpoint that is not in the catalog.
    catalog_provider_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # Reverse collections belong to management queries. Resolving one runtime
    # profile or embedding config must not hydrate every consumer of its provider.
    profiles: Mapped[list["AIModelProfile"]] = relationship(back_populates="connection", lazy="raise")
    embedding_config: Mapped["AIEmbeddingConfig | None"] = relationship(
        back_populates="connection",
        lazy="raise",
        uselist=False,
    )
    # Management responses need counts, not hydrated reverse collections.
    profile_count: Mapped[int | None] = query_expression()

    __table_args__ = (
        CheckConstraint(
            "provider IN ('openai', 'anthropic', 'google', 'openrouter', 'openai_compatible', 'opencode_go')",
            name="ck_ai_provider_connections_provider",
        ),
        Index("uq_ai_provider_connections_name_ci", text("lower(name)"), unique=True),
    )


class AIModelProfile(Base):
    """Reusable model selection backed by a provider connection."""

    __tablename__ = "ai_model_profiles"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    connection_id: Mapped[UUID] = mapped_column(
        ForeignKey("ai_provider_connections.id", ondelete="RESTRICT"),
        nullable=False,
    )
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    anthropic_prompt_cache_supported: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    openai_transport: Mapped[str | None] = mapped_column(String(32), nullable=True)
    wire_api: Mapped[str | None] = mapped_column(String(32), nullable=True)
    default_max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    capabilities: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # One value from the model's catalog reasoning options: an effort level,
    # "on"/"off" for a toggle, or null for the model's default behavior.
    reasoning_effort: Mapped[str | None] = mapped_column(String(32), nullable=True)
    enabled_for_chat: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    connection: Mapped[AIProviderConnection] = relationship(back_populates="profiles", lazy="joined")
    failover_profile_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("ai_model_profiles.id", ondelete="RESTRICT"),
        nullable=True,
        default=None,
    )
    # Runtime chains follow IDs explicitly. Management queries load the one
    # referenced name they display without recursively loading a profile graph.
    failover_profile: Mapped["AIModelProfile | None"] = relationship(
        remote_side="AIModelProfile.id",
        lazy="raise",
    )
    assignments: Mapped[list["AIModelAssignment"]] = relationship(back_populates="profile", lazy="raise")
    agents: Mapped[list["Agent"]] = relationship(back_populates="llm_profile", lazy="raise")
    referenced_agent_count: Mapped[int | None] = query_expression()

    __table_args__ = (
        CheckConstraint(
            "openai_transport IS NULL OR openai_transport IN ('responses', 'chat_completions')",
            name="ck_ai_model_profiles_openai_transport",
        ),
        CheckConstraint(
            "wire_api IS NULL OR wire_api IN ('chat_completions', 'responses', 'messages')",
            name="ck_ai_model_profiles_wire_api",
        ),
        CheckConstraint(
            "default_max_tokens IS NULL OR (default_max_tokens >= 1 AND default_max_tokens <= 200000)",
            name="ck_ai_model_profiles_default_max_tokens_range",
        ),
        Index("uq_ai_model_profiles_name_ci", text("lower(name)"), unique=True),
        Index("ix_ai_model_profiles_connection_id", "connection_id"),
        Index("ix_ai_model_profiles_enabled_for_chat", "enabled_for_chat"),
        Index("ix_ai_model_profiles_failover_profile_id", "failover_profile_id"),
    )


class AIModelAssignment(Base):
    """Global model profile assignment for a runtime use case."""

    __tablename__ = "ai_model_assignments"

    assignment_key: Mapped[str] = mapped_column(String(50), primary_key=True)
    profile_id: Mapped[UUID] = mapped_column(
        ForeignKey("ai_model_profiles.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    profile: Mapped[AIModelProfile] = relationship(back_populates="assignments", lazy="joined")

    __table_args__ = (
        CheckConstraint(
            "assignment_key IN ('primary', 'summarization', 'tuning', 'image_generation', 'video_generation', 'chat_default')",
            name="ck_ai_model_assignments_key",
        ),
        Index("ix_ai_model_assignments_profile_id", "profile_id"),
    )


class AIEmbeddingConfig(Base):
    """Singleton embedding model selection backed by a provider connection."""

    __tablename__ = "ai_embedding_configs"

    key: Mapped[str] = mapped_column(String(50), primary_key=True, default="default")
    connection_id: Mapped[UUID] = mapped_column(
        ForeignKey("ai_provider_connections.id", ondelete="RESTRICT"),
        nullable=False,
    )
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    protocol: Mapped[str] = mapped_column(String(30), nullable=False, default="openai", server_default="openai")
    dimensions: Mapped[int] = mapped_column(Integer, nullable=False, default=1536, server_default="1536")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    connection: Mapped[AIProviderConnection] = relationship(back_populates="embedding_config", lazy="joined")

    __table_args__ = (
        CheckConstraint("key = 'default'", name="ck_ai_embedding_configs_singleton"),
        CheckConstraint("protocol IN ('openai', 'openai_input_type', 'cohere')", name="ck_ai_embedding_configs_protocol"),
        CheckConstraint("dimensions > 0", name="ck_ai_embedding_configs_dimensions_positive"),
        Index("ix_ai_embedding_configs_connection_id", "connection_id"),
    )


class AIModelCatalog(Base):
    """Last good copy of an external model catalog (models.dev)."""

    __tablename__ = "ai_model_catalog"

    source: Mapped[str] = mapped_column(String(50), primary_key=True)
    etag: Mapped[str | None] = mapped_column(String(200), nullable=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    provider_count: Mapped[int] = mapped_column(Integer, nullable=False)
    model_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # When the stored payload last changed, and when the source was last asked.
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
