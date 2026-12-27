"""Knowledge-storage daily snapshots distinguish logical docs from chunks."""

from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import String, func, select

from src.models.orm import KnowledgeStorageDaily, KnowledgeStore
from src.models.orm.knowledge import KnowledgeImageAttachment


class _DbContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *_args):
        return False


@pytest.mark.asyncio
async def test_refresh_counts_logical_documents_and_exact_vector_attachment_bytes(db_session):
    """Chunk rows stay billable while canonical chunks count one source document."""
    from src.jobs.schedulers.knowledge_storage_refresh import refresh_knowledge_storage_daily

    namespace = f"snapshot-{uuid4()}"
    canonical = KnowledgeStore(
        id=uuid4(),
        namespace=namespace,
        key="chunked-document",
        content="first chunk",
        doc_metadata={"title": "Chunked"},
        embedding=[0.1, 0.2],
        chunk_index=0,
        chunk_count=2,
    )
    sibling = KnowledgeStore(
        id=uuid4(),
        namespace=namespace,
        key="chunked-document",
        content="second chunk",
        doc_metadata={"title": "Chunked"},
        embedding=[0.3, 0.4, 0.5],
        chunk_index=1,
        chunk_count=2,
    )
    single = KnowledgeStore(
        id=uuid4(),
        namespace=namespace,
        content="single chunk document",
        doc_metadata={},
        embedding=[0.6],
        chunk_index=0,
        chunk_count=1,
    )
    image = KnowledgeImageAttachment(
        id=uuid4(),
        document_id=canonical.id,
        name="screenshot",
        filename="screenshot.png",
        content_type="image/png",
        digest="a" * 64,
        size_bytes=29,
        description="A test screenshot",
    )
    db_session.add_all([canonical, sibling, single])
    await db_session.flush()
    db_session.add(image)
    await db_session.commit()

    attachment_bytes = (
        select(func.sum(KnowledgeImageAttachment.size_bytes))
        .where(KnowledgeImageAttachment.document_id == KnowledgeStore.id)
        .correlate(KnowledgeStore)
        .scalar_subquery()
    )
    exact_bytes = await db_session.scalar(
        select(
            func.sum(
                func.coalesce(func.octet_length(KnowledgeStore.content), 0)
                + func.coalesce(func.octet_length(func.cast(KnowledgeStore.doc_metadata, String)), 0)
                + func.coalesce(func.pg_column_size(KnowledgeStore.embedding), 0)
                + func.coalesce(attachment_bytes, 0)
            )
        ).where(KnowledgeStore.namespace == namespace)
    )

    with patch(
        "src.jobs.schedulers.knowledge_storage_refresh.get_session_factory",
        return_value=lambda: _DbContext(db_session),
    ):
        result = await refresh_knowledge_storage_daily()

    snapshot = await db_session.scalar(
        select(KnowledgeStorageDaily).where(KnowledgeStorageDaily.namespace == namespace)
    )
    assert snapshot is not None
    assert snapshot.document_count == 3
    assert snapshot.logical_document_count == 2
    assert snapshot.size_bytes == exact_bytes
    assert snapshot.size_bytes < 3 * 6144
    assert result["total_documents"] == 3
    assert result["total_logical_documents"] == 2
