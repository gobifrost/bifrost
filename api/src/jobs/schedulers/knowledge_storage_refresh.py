"""
Knowledge Storage Refresh Scheduler

Computes daily knowledge storage usage per organization and namespace.
Runs daily to populate the knowledge_storage_daily table for usage reporting.
"""

import logging
from datetime import date
from typing import Any

from sqlalchemy import String, delete, func, select

from src.core.database import get_session_factory
from src.models.orm import KnowledgeStorageDaily, KnowledgeStore
from src.models.orm.knowledge import KnowledgeImageAttachment

logger = logging.getLogger(__name__)


async def refresh_knowledge_storage_daily() -> dict[str, Any]:
    """
    Compute today's knowledge storage snapshot.

    Aggregates storage usage from knowledge_store by organization and namespace,
    calculating total size from content, metadata, and vector embeddings.

    Size calculation:
    - Content: octet_length(content)
    - Metadata: octet_length(metadata::text)
    - Embedding: pg_column_size(embedding), preserving the stored vector's
      actual dimension and representation
    - Attachments: original image bytes billed to the owning document scope

    Returns:
        Summary of the refresh operation
    """
    logger.info("▶ Knowledge storage refresh starting")
    today = date.today()

    try:
        session_factory = get_session_factory()
        async with session_factory() as db:
            # Delete existing rows for today (idempotent re-runs)
            delete_result = await db.execute(
                delete(KnowledgeStorageDaily).where(
                    KnowledgeStorageDaily.snapshot_date == today
                )
            )
            deleted_count = delete_result.rowcount

            # Aggregate storage from knowledge_store
            # Note: metadata is the DB column name, accessed via doc_metadata in ORM
            image_bytes = (
                select(func.sum(KnowledgeImageAttachment.size_bytes))
                .where(KnowledgeImageAttachment.document_id == KnowledgeStore.id)
                .correlate(KnowledgeStore)
                .scalar_subquery()
            )
            storage_query = (
                select(
                    KnowledgeStore.organization_id,
                    KnowledgeStore.namespace,
                    func.count(KnowledgeStore.id).label("doc_count"),
                    func.count(KnowledgeStore.id)
                    .filter(KnowledgeStore.chunk_index == 0)
                    .label("logical_doc_count"),
                    func.sum(
                        func.coalesce(func.octet_length(KnowledgeStore.content), 0)
                        + func.coalesce(
                            func.octet_length(
                                func.cast(KnowledgeStore.doc_metadata, String)
                            ),
                            0,
                        )
                        + func.coalesce(func.pg_column_size(KnowledgeStore.embedding), 0)
                        + func.coalesce(image_bytes, 0)
                    ).label("size_bytes"),
                )
                .group_by(KnowledgeStore.organization_id, KnowledgeStore.namespace)
            )

            result = await db.execute(storage_query)
            rows_data = result.all()

            # Insert rows for today
            total_docs = 0
            total_logical_docs = 0
            total_bytes = 0
            rows = []

            for row in rows_data:
                doc_count = row.doc_count or 0
                logical_doc_count = row.logical_doc_count or 0
                size_bytes = row.size_bytes or 0
                total_docs += doc_count
                total_logical_docs += logical_doc_count
                total_bytes += size_bytes

                rows.append(
                    KnowledgeStorageDaily(
                        snapshot_date=today,
                        organization_id=row.organization_id,
                        namespace=row.namespace,
                        logical_document_count=logical_doc_count,
                        document_count=doc_count,
                        size_bytes=size_bytes,
                    )
                )

            if rows:
                db.add_all(rows)
                await db.commit()

            size_mb = round(total_bytes / 1048576, 2)
            logger.info(
                f"✓ Knowledge storage refreshed: "
                f"{len(rows)} rows, {total_docs} chunks, {total_logical_docs} logical documents, {size_mb} MB total "
                f"(deleted {deleted_count} old rows)"
            )

            return {
                "date": today.isoformat(),
                "rows": len(rows),
                "total_documents": total_docs,
                "total_logical_documents": total_logical_docs,
                "total_size_bytes": total_bytes,
                "total_size_mb": size_mb,
            }

    except Exception as e:
        logger.exception(f"✗ Knowledge storage refresh failed: {e}", exc_info=True)
        return {"error": str(e)}
