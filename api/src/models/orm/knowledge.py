"""
KnowledgeStore ORM model.

Represents the vector knowledge store for RAG (Retrieval Augmented Generation).
Uses pgvector for semantic search with org-scoped data and global fallback.
"""

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import (
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.models.orm.base import Base
from src.models.orm.vector_type import Vector

if TYPE_CHECKING:
    from src.models.orm.organizations import Organization
    from src.models.orm.users import User


# Execution-resolution entity — access via KnowledgeRepository (OrgScopedRepository).
# See api/src/repositories/README.md.
class KnowledgeStore(Base):
    """
    Vector knowledge store for semantic search.

    Supports:
    - Namespace-based organization (like folders)
    - Org-scoped data with global fallback (org_id=NULL for global)
    - User-provided keys for upsert/re-indexing
    - Rich metadata for filtering
    - Vector embeddings for semantic search

    Usage:
        # Store with key for easy updates
        await knowledge.store(
            content="...",
            namespace="tickets",
            key="ticket-123",
            metadata={"status": "open"}
        )

        # Search with org->global fallback
        results = await knowledge.search("query", namespace="tickets")
    """

    __tablename__ = "knowledge_store"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)

    # Scoping
    namespace: Mapped[str] = mapped_column(String(255), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True
    )
    key: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Content
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source_content_length: Mapped[int | None] = mapped_column(Integer)
    # Note: Using 'doc_metadata' as column name because 'metadata' is reserved in SQLAlchemy
    doc_metadata: Mapped[dict] = mapped_column(
        "metadata", JSONB, nullable=False, default=dict
    )

    # Vector embedding — unconstrained dim so any embedding model works.
    # Search relies on the *currently configured* embedder being the one used
    # at store time (otherwise stored vectors live in a different vector space
    # than the query, and similarity is meaningless even at matching dims).
    # No fixed-dim ANN index because pgvector's HNSW/IVFFlat both require a
    # known dimension; sequential scan is fine at our scale.
    embedding: Mapped[list] = mapped_column(Vector(), nullable=False)

    # Lexical side of hybrid retrieval. Imported knowledge commonly stores
    # titles and navigation context in metadata rather than repeating them in
    # every chunk, so those fields are weighted above body text. Avoid indexing
    # the entire metadata JSON: image UUIDs and other transport metadata add
    # noise without improving retrieval.
    search_tsv: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            """
            setweight(to_tsvector('english', coalesce(key, '')), 'A') ||
            setweight(
                to_tsvector('english', coalesce(metadata ->> 'title', '')),
                'A'
            ) ||
            setweight(
                to_tsvector('english', coalesce(metadata ->> 'parent_slug', '')),
                'B'
            ) ||
            setweight(
                to_tsvector(
                    'english',
                    coalesce(metadata ->> 'faq_breadcrumbs', '')
                ),
                'B'
            ) ||
            setweight(to_tsvector('english', coalesce(content, '')), 'C')
            """,
            persisted=True,
        ),
        deferred=True,
    )

    # Audit
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    # Chunking — see migration knowledge_chunking_columns.
    # Long content is split on store() into multiple rows sharing
    # (namespace, organization_id, key). Single-chunk rows have
    # chunk_index=0, chunk_count=1, which is byte-identical to pre-chunking
    # storage. chunk_count is denormalized for cheap "is this a chunked doc"
    # checks without an extra query.
    chunk_index: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default=text("0")
    )
    chunk_count: Mapped[int] = mapped_column(
        nullable=False, default=1, server_default=text("1")
    )

    # Relationships
    organization: Mapped["Organization | None"] = relationship(
        "Organization", back_populates="knowledge_entries"
    )
    creator: Mapped["User | None"] = relationship("User")

    __table_args__ = (
        # Unique constraint on namespace + org + key + chunk_index (when key is provided)
        # This enables upsert behavior for documents with keys, while allowing
        # multiple chunk rows per key.
        UniqueConstraint(
            "namespace", "organization_id", "key", "chunk_index",
            name="uq_knowledge_ns_org_key_chunk",
            postgresql_nulls_not_distinct=True,  # Treat NULL org_id as equal for uniqueness
        ),
        # Namespace + org lookup (for listing and searching)
        Index("ix_knowledge_ns_org", "namespace", "organization_id"),
        # Lookup index for "find all chunks of this doc" — used by reindex
        # grouping and search dedup. Restricted to non-null keys.
        Index(
            "ix_knowledge_ns_org_key",
            "namespace", "organization_id", "key",
            postgresql_where=text("key IS NOT NULL"),
        ),
        # Metadata filtering (GIN index for JSONB) - uses column name "metadata" not attribute name
        Index("ix_knowledge_metadata", "metadata", postgresql_using="gin"),
        # PostgreSQL full-text candidate retrieval for hybrid knowledge search.
        Index(
            "ix_knowledge_search_tsv_gin",
            "search_tsv",
            postgresql_using="gin",
        ),
        # Note: Vector index (IVFFlat) is created in migration since it requires
        # special syntax not easily expressed in SQLAlchemy
    )

    def __repr__(self) -> str:
        return (
            f"<KnowledgeStore(namespace={self.namespace!r}, "
            f"key={self.key!r}, org_id={self.organization_id})>"
        )


class KnowledgeImageAttachment(Base):
    """Original image belonging to a canonical document row."""

    __tablename__ = "knowledge_images"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("knowledge_store.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    filename: Mapped[str] = mapped_column(String(200))
    content_type: Mapped[str] = mapped_column(String(32))
    digest: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("NOW()"))

    @property
    def object_key(self) -> str:
        return f"_knowledge_images/{self.id}"
