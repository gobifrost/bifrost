"""Exercise image uploads through the live SDK, provider fixture, and object store."""

from base64 import b64encode
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import UUID, uuid4

import httpx
import pytest
from PIL import Image
from sqlalchemy import delete, select

from shared.knowledge_images import VISION_UNAVAILABLE, cleanup_detached_knowledge_images
from src.models.orm.ai_models import AIEmbeddingConfig, AIModelAssignment, AIModelProfile, AIProviderConnection
from src.models.orm.knowledge import KnowledgeImageAttachment
from src.config import get_settings
from src.services.file_storage.object_storage import FileObjectStorage
from src.services.embeddings.factory import get_embedding_client
from src.services.model_capabilities import model_fingerprint
from src.services.embeddings.reindex import run_reindex_for_group


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_search_and_open_an_image_bearing_guide(
    async_session_factory, e2e_client, platform_admin, org1, org2_user,
):
    namespace = f"knowledge-images-{uuid4().hex}"
    organization_id = UUID(org1["id"])
    headers = platform_admin.headers
    connection = e2e_client.post("/api/admin/ai/connections", headers=headers, json={
        "name": namespace,
        "provider": "openai_compatible",
        "api_key": "fixture-key",
        "endpoint": "http://scheduler-fixtures:8080/v1",
    })
    assert connection.status_code == 201, connection.text
    connection_id = UUID(connection.json()["id"])

    async with async_session_factory() as db:
        config = await db.get(AIEmbeddingConfig, "default")
        previous_embedding = (config.connection_id, config.model, config.dimensions) if config else None
        if config:
            config.connection_id, config.model, config.dimensions = connection_id, "fixture-embedding", 1536
        else:
            db.add(AIEmbeddingConfig(connection_id=connection_id, model="fixture-embedding", dimensions=1536))
        previous_assignments = dict((await db.execute(select(
            AIModelAssignment.assignment_key, AIModelAssignment.profile_id
        ))).all())
        await db.execute(delete(AIModelAssignment).where(AIModelAssignment.assignment_key == "chat_default"))
        await db.commit()

    image = BytesIO()
    Image.new("RGB", (12, 12), "blue").save(image, format="PNG")
    content = (
        "Open the policy and check the settings. " * 65
        + "\n\n![Settings](attachment:settings)"
    )
    payload = {
        "namespace": namespace,
        "key": "guide",
        "content": content,
        "scope": str(organization_id),
        "images": {"settings": {
            "filename": "settings.png",
            "content_type": "image/png",
            "data": b64encode(image.getvalue()).decode(),
        }},
    }
    profile_id = None
    path = f"/api/knowledge-sources/{namespace}/documents"
    doc_path = None
    attachment_id = None

    try:
        response = e2e_client.post("/api/sdk/knowledge/store", headers=headers, json=payload)
        assert response.status_code == 503 and response.json()["detail"] == VISION_UNAVAILABLE

        profile = e2e_client.post("/api/admin/ai/profiles", headers=headers, json={
            "name": namespace,
            "connection_id": str(connection_id),
            "model": "fixture-knowledge-vision",
            "enabled_for_chat": True,
            "capabilities": {
                "source": "manual", "image_input": True,
                "fingerprint": model_fingerprint(
                    provider="openai_compatible", model="fixture-knowledge-vision",
                    endpoint="http://scheduler-fixtures:8080/v1",
                ),
            },
        })
        assert profile.status_code == 201, profile.text
        profile_id = UUID(profile.json()["id"])
        async with async_session_factory() as db:
            model = await db.get_one(AIModelProfile, profile_id)
            model.openai_transport = "chat_completions"
            await db.commit()

        response = e2e_client.post("/api/sdk/knowledge/store", headers=headers, json=payload)
        assert response.status_code == 200, response.text
        doc_id = UUID(response.json()["id"])
        doc_path = f"{path}/{doc_id}"
        response = e2e_client.post("/api/sdk/knowledge/search", headers=headers, json={
            "namespace": [namespace], "query": "BitLocker recovery key escrow", "scope": str(organization_id),
        })
        assert response.status_code == 200, response.text
        assert response.json()[0]["key"] == "guide"
        assert "BitLocker recovery key escrow" in response.json()[0]["content"]
        response = e2e_client.get(doc_path, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["content"] == content
        signed_url = response.json()["images"]["settings"]["url"]
        async with async_session_factory() as db:
            attachment_id = await db.scalar(select(KnowledgeImageAttachment.id).where(
                KnowledgeImageAttachment.document_id == doc_id
            ))
        downloaded = httpx.get(signed_url)
        assert downloaded.status_code == 200
        assert downloaded.content == image.getvalue()

        foreign = e2e_client.get(doc_path, headers=org2_user.headers)
        assert foreign.status_code in (403, 404)
        assert "images" not in foreign.json()

        async with async_session_factory() as db:
            await db.execute(delete(AIModelAssignment).where(AIModelAssignment.assignment_key == "chat_default"))
            embedder = await get_embedding_client(db)
            await run_reindex_for_group(
                db, embedder, namespace=namespace, organization_id=organization_id, key="guide"
            )
            await db.commit()

        reloaded = e2e_client.get(doc_path, headers=headers).json()
        assert reloaded["content"] == content
        assert "BitLocker recovery key escrow" in reloaded["images"]["settings"]["description"]

        moved = e2e_client.patch("/api/knowledge-sources/documents/scope", headers=headers, json={
            "scope": "global", "document_ids": [str(doc_id)]
        })
        assert moved.status_code == 200, moved.text
        assert moved.json() == {"updated": 1}
        moved_doc = e2e_client.get(doc_path, headers=headers).json()
        assert moved_doc["organization_id"] is None
        assert moved_doc["content"] == content
        assert "settings" in moved_doc["images"]

        response = e2e_client.put(doc_path, headers=headers, json={"content": "No screenshot"})
        assert response.status_code == 200, response.text
        assert e2e_client.get(doc_path, headers=headers).json()["images"] == {}
        async with async_session_factory() as db:
            assert attachment_id is not None
            attachment = await db.get(KnowledgeImageAttachment, attachment_id)
            assert attachment is not None and attachment.document_id is None
            attachment.created_at = datetime.now(UTC) - timedelta(hours=2)
            await db.flush()
            deleted, failed = await cleanup_detached_knowledge_images(db)
            assert deleted >= 1 and failed == 0
            assert await db.get(KnowledgeImageAttachment, attachment_id) is None
            await db.commit()
        assert httpx.get(signed_url).status_code == 404
    finally:
        if doc_path is not None:
            e2e_client.delete(doc_path, headers=headers)
        async with async_session_factory() as db:
            if attachment_id is not None:
                attachment = await db.get(KnowledgeImageAttachment, attachment_id)
                if attachment is not None:
                    await FileObjectStorage(get_settings()).delete_object_strict(attachment.object_key)
                    await db.delete(attachment)
            await db.execute(delete(AIModelAssignment).where(AIModelAssignment.profile_id == profile_id))
            for name, previous_id in previous_assignments.items():
                assignment = await db.get(AIModelAssignment, name)
                if assignment is None:
                    db.add(AIModelAssignment(assignment_key=name, profile_id=previous_id))
                else:
                    assignment.profile_id = previous_id
            config = await db.get_one(AIEmbeddingConfig, "default")
            if previous_embedding:
                config.connection_id, config.model, config.dimensions = previous_embedding
            else:
                await db.delete(config)
            await db.flush()
            if profile_id is not None:
                await db.execute(delete(AIModelProfile).where(AIModelProfile.id == profile_id))
            await db.execute(delete(AIProviderConnection).where(AIProviderConnection.id == connection_id))
            await db.commit()
