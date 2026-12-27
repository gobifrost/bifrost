"""
Chat E2E Tests.

Tests chat conversation and message operations.
Requires LLM configuration to be set for message sending tests.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from shared.chat_context import store_chat_context_usage
from src.models.contracts.agents import ChatContextUsage
from src.models.enums import MessageRole
from src.models.orm import Conversation, Message
from src.services.chat_attachments import ChatAttachmentService
from tests.e2e.fixtures.setup import _login_user

logger = logging.getLogger(__name__)


async def _set_role_permissions(
    session_factory, role_id: str, permissions: frozenset[str]
) -> None:
    from src.services.role_permissions import set_role_permissions

    async with session_factory() as session:
        await set_role_permissions(
            session,
            role_id=UUID(role_id),
            permissions=permissions,
        )
        await session.commit()


# =============================================================================
# Conversation CRUD Tests
# =============================================================================


class TestConversationsCRUD:
    """Test conversation CRUD operations."""

    def test_create_conversation(
        self,
        e2e_client,
        platform_admin,
        test_chat_agent,
    ):
        """Test creating a conversation with an agent."""
        response = e2e_client.post(
            "/api/chat/conversations",
            json={
                "agent_id": test_chat_agent["id"],
                "channel": "chat",
                "title": "Test Conversation",
            },
            headers=platform_admin.headers,
        )
        assert response.status_code == 201, f"Create conversation failed: {response.text}"

        data = response.json()
        assert data["agent_id"] == test_chat_agent["id"]
        assert data["channel"] == "chat"
        assert data["title"] == "Test Conversation"
        assert data["is_active"] is True
        assert data["message_count"] == 0
        assert "id" in data

    def test_create_conversation_with_nonexistent_agent(
        self,
        e2e_client,
        platform_admin,
    ):
        """Test creating a conversation with nonexistent agent returns 404."""
        import uuid
        fake_agent_id = str(uuid.uuid4())

        response = e2e_client.post(
            "/api/chat/conversations",
            json={
                "agent_id": fake_agent_id,
                "channel": "chat",
            },
            headers=platform_admin.headers,
        )
        assert response.status_code == 404

    def test_list_conversations_empty(
        self,
        e2e_client,
        platform_admin,
    ):
        """Test listing conversations when none exist."""
        response = e2e_client.get(
            "/api/chat/conversations",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)

    def test_list_conversations(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
    ):
        """Test listing user's conversations."""
        response = e2e_client.get(
            "/api/chat/conversations",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200

        data = response.json()
        assert isinstance(data, list)
        # Should include the test conversation
        conv_ids = [c["id"] for c in data]
        assert test_conversation["id"] in conv_ids

    def test_get_conversation(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
    ):
        """Test getting a conversation by ID."""
        response = e2e_client.get(
            f"/api/chat/conversations/{test_conversation['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200

        data = response.json()
        assert data["id"] == test_conversation["id"]
        assert data["agent_name"] is not None

    def test_get_conversation_not_found(
        self,
        e2e_client,
        platform_admin,
    ):
        """Test getting nonexistent conversation returns 404."""
        import uuid
        fake_id = str(uuid.uuid4())

        response = e2e_client.get(
            f"/api/chat/conversations/{fake_id}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 404

    def test_delete_conversation(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
    ):
        """Test soft deleting a conversation."""
        response = e2e_client.delete(
            f"/api/chat/conversations/{test_conversation['id']}",
            headers=platform_admin.headers,
        )
        assert response.status_code == 204

        # Verify it's not listed by default (inactive)
        response = e2e_client.get(
            "/api/chat/conversations",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200
        conv_ids = [c["id"] for c in response.json()]
        assert test_conversation["id"] not in conv_ids


class TestChatSpaces:
    """A caller can organize only their own regular Chat conversations."""

    def test_creates_renames_and_assigns_private_spaces(
        self,
        e2e_client,
        platform_admin,
        org1_user,
        test_conversation,
    ):
        spaces_path = "/api/chat/spaces"
        empty = e2e_client.get(spaces_path, headers=platform_admin.headers)
        assert empty.status_code == 200, empty.text
        assert empty.json() == []

        created = e2e_client.post(
            spaces_path,
            headers=platform_admin.headers,
            json={"name": "Focused work", "appearance": "development"},
        )
        assert created.status_code == 201, created.text
        space = created.json()
        assert space["name"] == "Focused work"
        assert space["appearance"] == "development"

        renamed = e2e_client.patch(
            f"{spaces_path}/{space['id']}",
            headers=platform_admin.headers,
            json={"name": "Priority work"},
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["name"] == "Priority work"
        assert renamed.json()["appearance"] == "development"

        restyled = e2e_client.patch(
            f"{spaces_path}/{space['id']}",
            headers=platform_admin.headers,
            json={"appearance": "service"},
        )
        assert restyled.status_code == 200, restyled.text
        assert restyled.json()["name"] == "Priority work"
        assert restyled.json()["appearance"] == "service"

        assigned = e2e_client.put(
            f"/api/chat/conversations/{test_conversation['id']}/space",
            headers=platform_admin.headers,
            json={"space_id": space["id"]},
        )
        assert assigned.status_code == 200, assigned.text
        assert assigned.json()["space_id"] == space["id"]

        visible = e2e_client.get(
            "/api/chat/conversations",
            params={"space_id": space["id"]},
            headers=platform_admin.headers,
        )
        assert visible.status_code == 200, visible.text
        assert [conversation["id"] for conversation in visible.json()] == [test_conversation["id"]]

        created_in_space = e2e_client.post(
            "/api/chat/conversations",
            headers=platform_admin.headers,
            json={"channel": "chat", "title": "Already filed", "space_id": space["id"]},
        )
        assert created_in_space.status_code == 201, created_in_space.text
        assert created_in_space.json()["space_id"] == space["id"]

        foreign_space = e2e_client.post(
            spaces_path,
            headers=org1_user.headers,
            json={"name": "Private to someone else"},
        )
        assert foreign_space.status_code == 201, foreign_space.text
        assert foreign_space.json()["appearance"] == "folder"
        forbidden = e2e_client.put(
            f"/api/chat/conversations/{test_conversation['id']}/space",
            headers=platform_admin.headers,
            json={"space_id": foreign_space.json()["id"]},
        )
        assert forbidden.status_code == 404

        deleted = e2e_client.delete(
            f"{spaces_path}/{space['id']}", headers=platform_admin.headers
        )
        assert deleted.status_code == 204, deleted.text
        preserved = e2e_client.get(
            f"/api/chat/conversations/{test_conversation['id']}",
            headers=platform_admin.headers,
        )
        assert preserved.status_code == 200, preserved.text
        assert preserved.json()["space_id"] is None


class TestChatWorkPreferences:
    """Personal Chat organization does not grant access to another user's chats."""

    def test_persists_next_up_order_and_snooze_for_owned_chats(
        self,
        e2e_client,
        platform_admin,
        org1_user,
        test_conversation,
        test_chat_agent,
    ):
        path = "/api/chat/work-preferences"
        empty = e2e_client.get(path, headers=platform_admin.headers)
        assert empty.status_code == 200, empty.text
        assert empty.json() == {"revision": 0, "state": {"marks": {}, "order": []}}

        own = e2e_client.post(
            "/api/chat/conversations",
            headers=platform_admin.headers,
            json={"agent_id": test_chat_agent["id"], "channel": "chat", "title": "Pinned"},
        )
        assert own.status_code == 201, own.text
        own_id = own.json()["id"]
        saved = e2e_client.put(
            path,
            headers=platform_admin.headers,
            json={
                "expected_revision": 0,
                "state": {
                    "marks": {
                        own_id: {
                            "next_up": True,
                            "label": "SDK",
                            "defer_until": "2030-01-02T03:04:05Z",
                        },
                        test_conversation["id"]: {"next_up": True},
                    },
                    "order": [test_conversation["id"], own_id],
                },
            },
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] == 1
        assert saved.json()["state"]["order"] == [test_conversation["id"], own_id]
        assert saved.json()["state"]["marks"][own_id]["defer_until"].startswith("2030-01-02T03:04:05")

        stale = e2e_client.put(
            path,
            headers=platform_admin.headers,
            json={"expected_revision": 0, "state": {"marks": {}, "order": []}},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"]["preference"] == saved.json()

        foreign = e2e_client.put(
            path,
            headers=org1_user.headers,
            json={
                "expected_revision": 0,
                "state": {"marks": {own_id: {"next_up": True}}, "order": [own_id]},
            },
        )
        assert foreign.status_code == 404


class TestConversationOrganizationListing:
    @pytest.mark.asyncio
    async def test_includes_marked_chats_beyond_the_recent_page_only_when_requested(
        self,
        e2e_client,
        db_session,
        platform_admin,
    ):
        owner_id = platform_admin.user_id
        now = datetime.now(timezone.utc)
        organized = Conversation(
            id=uuid4(),
            user_id=owner_id,
            channel="chat",
            title="Old but organized",
            created_at=now - timedelta(days=1),
            updated_at=now - timedelta(days=1),
        )
        recent = [
            Conversation(
                id=uuid4(),
                user_id=owner_id,
                channel="chat",
                title=f"Recent {index}",
                created_at=now + timedelta(seconds=index),
                updated_at=now + timedelta(seconds=index),
            )
            for index in range(51)
        ]
        chats = [organized, *recent]
        fixture_ids = [chat.id for chat in chats]
        db_session.add_all(chats)
        await db_session.commit()
        try:
            default_page = e2e_client.get(
                "/api/chat/conversations", headers=platform_admin.headers
            )
            assert default_page.status_code == 200, default_page.text
            assert str(organized.id) not in {chat["id"] for chat in default_page.json()}

            organized_page = e2e_client.get(
                "/api/chat/conversations",
                params=[("include_ids", str(organized.id))],
                headers=platform_admin.headers,
            )
            assert organized_page.status_code == 200, organized_page.text
            assert str(organized.id) in {chat["id"] for chat in organized_page.json()}
        finally:
            await db_session.execute(delete(Conversation).where(Conversation.id.in_(fixture_ids)))
            await db_session.commit()


class TestChatAttachments:
    """Files can be uploaded, previewed, downloaded, and remain owner-scoped."""

    def test_attachment_upload_and_content_access(
        self,
        e2e_client,
        platform_admin,
        org1_user,
        test_conversation,
    ):
        auth_headers = {"Authorization": platform_admin.headers["Authorization"]}
        upload = e2e_client.post(
            f"/api/chat/conversations/{test_conversation['id']}/attachments",
            files=[("files", ("notes.txt", b"attachment preview", "text/plain"))],
            headers=auth_headers,
        )
        assert upload.status_code == 200, upload.text
        attachment = upload.json()["attachments"][0]
        assert attachment["filename"] == "notes.txt"
        assert attachment["content_type"] == "text/plain"

        content_url = (
            f"/api/chat/conversations/{test_conversation['id']}"
            f"/attachments/{attachment['id']}/content"
        )
        preview = e2e_client.get(content_url, headers=platform_admin.headers)
        assert preview.status_code == 200
        assert preview.content == b"attachment preview"
        assert preview.headers["content-disposition"].startswith("inline;")

        download = e2e_client.get(
            f"{content_url}?download=true", headers=platform_admin.headers
        )
        assert download.status_code == 200
        assert download.headers["content-disposition"].startswith("attachment;")

        forbidden = e2e_client.get(content_url, headers=org1_user.headers)
        assert forbidden.status_code == 404

        discard = e2e_client.delete(
            f"/api/chat/conversations/{test_conversation['id']}"
            f"/attachments/{attachment['id']}",
            headers=platform_admin.headers,
        )
        assert discard.status_code == 204
        missing = e2e_client.get(content_url, headers=platform_admin.headers)
        assert missing.status_code == 404

    def test_sdk_artifacts_surface_keeps_attachments_owner_scoped(
        self,
        e2e_client,
        platform_admin,
        org1_user,
        org2_user,
    ):
        """A regular user's chat uploads are invisible to another regular
        user through the SDK artifacts surface (list and read by id), not
        just through the chat-specific attachment endpoints."""
        agent = e2e_client.post(
            "/api/agents",
            json={
                "name": f"Owner-scoped attachments agent {org1_user.user_id}",
                "description": "Agent for owner-scoped attachment E2E testing",
                "system_prompt": "You are a helpful test assistant.",
                "channels": ["chat"],
                "access_level": "private",
            },
            headers=org1_user.headers,
        )
        assert agent.status_code == 201, agent.text
        agent_id = agent.json()["id"]

        conversation = e2e_client.post(
            "/api/chat/conversations",
            json={
                "agent_id": agent_id,
                "channel": "chat",
                "title": "Owner-scoped attachments",
            },
            headers=org1_user.headers,
        )
        assert conversation.status_code == 201, conversation.text
        conversation_id = conversation.json()["id"]

        try:
            upload = e2e_client.post(
                f"/api/chat/conversations/{conversation_id}/attachments",
                files=[("files", ("owner-only.txt", b"owner-only content", "text/plain"))],
                headers={"Authorization": org1_user.headers["Authorization"]},
            )
            assert upload.status_code == 200, upload.text
            artifact_id = upload.json()["attachments"][0]["id"]

            # Owner can list and read via the SDK surface.
            owner_list = e2e_client.get(
                "/api/sdk/artifacts",
                params={"workspace_id": conversation_id},
                headers=org1_user.headers,
            )
            assert owner_list.status_code == 200, owner_list.text
            assert any(item["id"] == artifact_id for item in owner_list.json())

            owner_read = e2e_client.get(
                f"/api/sdk/artifacts/{artifact_id}/content",
                headers=org1_user.headers,
            )
            assert owner_read.status_code == 200, owner_read.text

            # A different regular user gets neither the listing nor the content.
            other_list = e2e_client.get(
                "/api/sdk/artifacts",
                params={"workspace_id": conversation_id},
                headers=org2_user.headers,
            )
            assert other_list.status_code == 200, other_list.text
            assert other_list.json() == []

            other_read = e2e_client.get(
                f"/api/sdk/artifacts/{artifact_id}/content",
                headers=org2_user.headers,
            )
            assert other_read.status_code == 404, other_read.text
        finally:
            e2e_client.delete(
                f"/api/chat/conversations/{conversation_id}",
                headers=org1_user.headers,
            )
            e2e_client.delete(f"/api/agents/{agent_id}", headers=org1_user.headers)

    def test_html_attachment_content_is_always_downloaded(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
    ):
        auth_headers = {"Authorization": platform_admin.headers["Authorization"]}
        upload = e2e_client.post(
            f"/api/chat/conversations/{test_conversation['id']}/attachments",
            files=[
                (
                    "files",
                    (
                        "unsafe.html",
                        b"<script>alert(1)</script>",
                        "text/html; charset=utf-8",
                    ),
                )
            ],
            headers=auth_headers,
        )
        assert upload.status_code == 200, upload.text
        attachment = upload.json()["attachments"][0]

        content = e2e_client.get(
            f"/api/chat/conversations/{test_conversation['id']}"
            f"/attachments/{attachment['id']}/content",
            headers=platform_admin.headers,
        )

        assert content.status_code == 200, content.text
        assert content.headers["content-type"] == "text/html; charset=utf-8"
        assert content.headers["content-disposition"].startswith("attachment;")

    def test_sdk_document_artifact_returns_readable_opaque_reference(
        self,
        e2e_client,
        platform_admin,
    ):
        response = e2e_client.post(
            "/api/sdk/artifacts/document",
            json={
                "filename": "e2e-brief",
                "format": "pdf",
                "title": "E2E brief",
                "sections": [
                    {
                        "heading": "Decision",
                        "paragraphs": ["Ship the artifact path."],
                    }
                ],
            },
            headers=platform_admin.headers,
        )

        assert response.status_code == 200, response.text
        artifact = response.json()
        assert artifact["type"] == "bifrost_artifact"
        assert artifact["id"]
        assert artifact["filename"] == "E2E Brief.pdf"
        assert artifact["content_type"] == "application/pdf"
        assert "path" not in artifact
        assert "location" not in artifact

        content = e2e_client.get(
            f"/api/sdk/artifacts/{artifact['id']}/content",
            headers=platform_admin.headers,
        )
        assert content.status_code == 200, content.text
        assert content.content.startswith(b"%PDF-")

        library = e2e_client.get("/api/chat/artifacts", headers=platform_admin.headers)
        listed = next(item for item in library.json() if item["id"] == artifact["id"])
        assert listed["conversation_id"] is None

    def test_sdk_can_store_and_read_workflow_produced_bytes(
        self,
        e2e_client,
        platform_admin,
    ):
        upload_headers = {
            key: value
            for key, value in platform_admin.headers.items()
            if key.lower() != "content-type"
        }
        workspace_id = uuid4()
        stored = e2e_client.post(
            f"/api/sdk/artifacts?workspace_id={workspace_id}",
            files={"file": ("Workflow Notes.md", b"# Ready", "text/markdown")},
            headers=upload_headers,
        )

        assert stored.status_code == 200, stored.text
        ref = stored.json()
        assert ref == {
            "type": "bifrost_artifact",
            "id": ref["id"],
            "filename": "Workflow Notes.md",
            "content_type": "text/markdown",
            "size_bytes": 7,
        }
        content = e2e_client.get(
            f"/api/sdk/artifacts/{ref['id']}/content",
            headers=platform_admin.headers,
        )
        assert content.content == b"# Ready"
        workspace = e2e_client.get(
            f"/api/sdk/artifacts?workspace_id={workspace_id}",
            headers=platform_admin.headers,
        )
        assert workspace.status_code == 200, workspace.text
        assert workspace.json() == [ref]

    def test_sdk_serves_html_artifacts_as_downloads(
        self,
        e2e_client,
        platform_admin,
    ):
        upload_headers = {
            key: value
            for key, value in platform_admin.headers.items()
            if key.lower() != "content-type"
        }
        stored = e2e_client.post(
            "/api/sdk/artifacts",
            files={
                "file": (
                    "Unsafe.html",
                    b"<script>window.parent.location='/settings'</script>",
                    "text/html; charset=utf-8",
                )
            },
            headers=upload_headers,
        )

        assert stored.status_code == 200, stored.text
        content = e2e_client.get(
            f"/api/sdk/artifacts/{stored.json()['id']}/content",
            headers=platform_admin.headers,
        )
        assert content.status_code == 200, content.text
        assert content.headers["content-type"] == "text/html; charset=utf-8"
        assert content.headers["content-disposition"] == "attachment"

        download = e2e_client.get(
            f"/api/sdk/artifacts/{stored.json()['id']}/download-url",
            headers=platform_admin.headers,
        )
        assert download.status_code == 200, download.text
        query = parse_qs(urlparse(download.json()["url"]).query)
        assert query["response-content-type"] == ["application/octet-stream"]
        assert query["response-content-disposition"] == ["attachment"]

    def test_sdk_serves_browser_active_xml_artifacts_as_downloads(
        self,
        e2e_client,
        platform_admin,
    ):
        upload_headers = {
            key: value
            for key, value in platform_admin.headers.items()
            if key.lower() != "content-type"
        }
        stored = e2e_client.post(
            "/api/sdk/artifacts",
            files={
                "file": (
                    "active.xml",
                    b"<svg></svg>",
                    "text/xml; charset=utf-8",
                )
            },
            headers=upload_headers,
        )

        assert stored.status_code == 200, stored.text
        content = e2e_client.get(
            f"/api/sdk/artifacts/{stored.json()['id']}/content",
            headers=platform_admin.headers,
        )
        assert content.status_code == 200, content.text
        assert content.headers["content-disposition"] == "attachment"

    @pytest.mark.asyncio
    async def test_artifact_library_lists_renames_and_deletes_owned_files(
        self,
        e2e_client,
        db_session,
        platform_admin,
        org1_user,
        test_conversation,
    ):
        conversation_id = UUID(test_conversation["id"])
        conversation = await db_session.get(Conversation, conversation_id)
        assert conversation is not None
        message = Message(
            conversation_id=conversation_id,
            role=MessageRole.TOOL_CALL,
            content=None,
            tool_name="create_text_artifact",
            tool_state="completed",
            sequence=1,
        )
        db_session.add(message)
        await db_session.flush()
        artifact = await ChatAttachmentService(db_session).store_generated(
            conversation_id=conversation_id,
            message_id=message.id,
            filename="Welcome Page.html",
            content_type="text/html",
            content=b"<!doctype html><title>Welcome</title>",
        )
        await db_session.commit()

        library = e2e_client.get("/api/chat/artifacts", headers=platform_admin.headers)
        assert library.status_code == 200, library.text
        listed = next(item for item in library.json() if item["id"] == str(artifact.id))
        assert listed["filename"] == "Welcome Page.html"
        assert listed["kind"] == "artifact"
        assert listed["conversation_id"] == test_conversation["id"]
        assert "created_at" in listed

        forbidden = e2e_client.patch(
            f"/api/chat/artifacts/{artifact.id}",
            json={"filename": "Not Yours.html"},
            headers=org1_user.headers,
        )
        assert forbidden.status_code == 404

        renamed = e2e_client.patch(
            f"/api/chat/artifacts/{artifact.id}",
            json={"filename": "Bifrost Welcome.html"},
            headers=platform_admin.headers,
        )
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["filename"] == "Bifrost Welcome.html"

        deleted = e2e_client.delete(
            f"/api/chat/artifacts/{artifact.id}", headers=platform_admin.headers
        )
        assert deleted.status_code == 204
        library_after = e2e_client.get(
            "/api/chat/artifacts", headers=platform_admin.headers
        )
        assert all(item["id"] != str(artifact.id) for item in library_after.json())


# =============================================================================
# Conversation Access Control Tests
# =============================================================================


class TestConversationsAccessControl:
    """Test conversation access control."""

    def test_custom_ai_and_agent_role_without_chat_cannot_use_chat(
        self,
        e2e_client,
        platform_admin,
        non_admin_user,
    ):
        """Chat requires its own grant; AI and agent execution do not imply it."""
        role_response = e2e_client.post(
            "/api/roles",
            headers=platform_admin.headers,
            json={"name": f"No Chat {uuid4().hex[:8]}"},
        )
        assert role_response.status_code == 201, role_response.text
        role = role_response.json()
        assignments_response = e2e_client.get(
            f"/api/users/{non_admin_user.user_id}/role-assignments",
            headers=platform_admin.headers,
        )
        assert assignments_response.status_code == 200, assignments_response.text
        original = assignments_response.json()
        additional = [
            {
                "role_id": assignment["role_id"],
                "boundaries": [
                    {
                        "kind": boundary["kind"],
                        "organization_id": boundary["organization_id"],
                    }
                    for boundary in assignment["boundaries"]
                ],
            }
            for assignment in original["additional"]
        ]

        try:
            permissions_response = e2e_client.put(
                f"/api/roles/{role['id']}/permissions",
                headers=platform_admin.headers,
                json={"permissions": [], "runtime_permissions": ["agents.execute", "ai.execute"]},
            )
            assert permissions_response.status_code == 200, permissions_response.text
            assignment_response = e2e_client.put(
                f"/api/users/{non_admin_user.user_id}/role-assignments",
                headers=platform_admin.headers,
                json={"base_role_id": role["id"], "additional": additional},
            )
            assert assignment_response.status_code == 200, assignment_response.text
            _login_user(non_admin_user)

            denied = e2e_client.get(
                "/api/chat/conversations", headers=non_admin_user.headers
            )
            assert denied.status_code == 403, denied.text
        finally:
            restored = e2e_client.put(
                f"/api/users/{non_admin_user.user_id}/role-assignments",
                headers=platform_admin.headers,
                json={
                    "base_role_id": original["base_role"]["id"],
                    "additional": additional,
                },
            )
            assert restored.status_code == 200, restored.text
            _login_user(non_admin_user)
            deleted = e2e_client.delete(
                f"/api/roles/{role['id']}", headers=platform_admin.headers
            )
            assert deleted.status_code == 204, deleted.text

    def test_user_can_only_see_own_conversations(
        self,
        e2e_client,
        platform_admin,
        org1_user,
        test_chat_agent,
    ):
        """Test that users can only see their own conversations."""
        # Create conversation as platform admin
        response = e2e_client.post(
            "/api/chat/conversations",
            json={
                "agent_id": test_chat_agent["id"],
                "channel": "chat",
            },
            headers=platform_admin.headers,
        )
        assert response.status_code == 201
        admin_conv_id = response.json()["id"]

        # Org user should not see admin's conversation
        response = e2e_client.get(
            "/api/chat/conversations",
            headers=org1_user.headers,
        )
        assert response.status_code == 200
        conv_ids = [c["id"] for c in response.json()]
        assert admin_conv_id not in conv_ids

        # Clean up
        e2e_client.delete(
            f"/api/chat/conversations/{admin_conv_id}",
            headers=platform_admin.headers,
        )

    def test_user_cannot_access_other_users_conversation(
        self,
        e2e_client,
        platform_admin,
        org1_user,
        test_conversation,
    ):
        """Test that users cannot access other users' conversations."""
        response = e2e_client.get(
            f"/api/chat/conversations/{test_conversation['id']}",
            headers=org1_user.headers,
        )
        assert response.status_code == 404

    def test_user_cannot_delete_other_users_conversation(
        self,
        e2e_client,
        org1_user,
        test_conversation,
    ):
        """Test that users cannot delete other users' conversations."""
        response = e2e_client.delete(
            f"/api/chat/conversations/{test_conversation['id']}",
            headers=org1_user.headers,
        )
        assert response.status_code == 404

    def test_user_cannot_create_conversation_with_cross_org_agent(
        self,
        e2e_client,
        platform_admin,
        org1,
        org2_user,
    ):
        """A user must not be able to chat with an agent in another org.

        Pins the cross-tenant rule: even if the agent is access_level=
        ``authenticated`` (which used to mean "any logged-in user can
        access"), the org boundary still applies. The agent is created in
        Org 1 by an admin. A user from Org 2 attempts to start a
        conversation with it. Must be rejected with 403.

        Before the chat ``_check_agent_access`` was rerouted through
        ``AgentRepository`` (commit f4184ef5+), this scenario succeeded
        because the helper checked access_level + roles but not
        organization_id.
        """
        # Admin creates an Org 1 agent that's "authenticated" (the most
        # permissive non-public access level).
        agent_resp = e2e_client.post(
            "/api/agents",
            json={
                "name": "Cross-Org Leak Test Agent",
                "description": "Should not be reachable from Org 2",
                "system_prompt": "Test only.",
                "channels": ["chat"],
                "access_level": "authenticated",
                "organization_id": org1["id"],
            },
            headers=platform_admin.headers,
        )
        assert agent_resp.status_code == 201, agent_resp.text
        agent = agent_resp.json()

        try:
            # Org 2 user attempts to create a conversation with this agent.
            resp = e2e_client.post(
                "/api/chat/conversations",
                json={
                    "agent_id": agent["id"],
                    "channel": "chat",
                    "title": "Should not work",
                },
                headers=org2_user.headers,
            )
            assert resp.status_code == 403, (
                f"CROSS-TENANT LEAK: Org 2 user was able to create a "
                f"conversation with an Org 1 'authenticated' agent. "
                f"Status: {resp.status_code}, body: {resp.text[:300]}"
            )
        finally:
            # Best-effort cleanup — never let teardown fail the test. The
            # state-reset between e2e runs will scrub anything left behind.
            try:
                e2e_client.delete(
                    f"/api/agents/{agent['id']}",
                    headers=platform_admin.headers,
                )
            except Exception as cleanup_exc:
                logger.debug(f"agent cleanup skipped: {cleanup_exc}")

    def test_provider_user_can_explicitly_chat_with_cross_org_agent(
        self,
        e2e_client,
        platform_admin,
        provider_org_user,
        org1,
        async_session_factory,
    ):
        """A provider user needs a scoped role grant before cross-org chat works."""
        role_resp = e2e_client.post(
            "/api/roles",
            headers=platform_admin.headers,
            json={"name": f"Contoso Cross-Org Chat {uuid4().hex[:8]}"},
        )
        assert role_resp.status_code == 201, role_resp.text
        role = role_resp.json()
        asyncio.run(
            _set_role_permissions(
                async_session_factory,
                role["id"],
                frozenset({"agents.readbasic", "agents.execute"}),
            )
        )
        agent_resp = e2e_client.post(
            "/api/agents",
            json={
                "name": f"Provider Explicit Target {uuid4().hex[:8]}",
                "system_prompt": "Test only.",
                "channels": ["chat"],
                "access_level": "role_based",
                "organization_id": org1["id"],
                "role_ids": [role["id"]],
            },
            headers=platform_admin.headers,
        )
        assert agent_resp.status_code == 201, agent_resp.text
        agent = agent_resp.json()

        try:
            refused = e2e_client.post(
                "/api/chat/conversations",
                json={
                    "agent_id": agent["id"],
                    "channel": "chat",
                    "title": "Cross-org chat without grant",
                },
                headers=provider_org_user.headers,
            )
            assert refused.status_code == 403, refused.text

            assignments = e2e_client.get(
                f"/api/users/{provider_org_user.user_id}/role-assignments",
                headers=platform_admin.headers,
            )
            assert assignments.status_code == 200, assignments.text
            current = assignments.json()
            replacement = e2e_client.put(
                f"/api/users/{provider_org_user.user_id}/role-assignments",
                headers=platform_admin.headers,
                json={
                    "base_role_id": current["base_role"]["id"],
                    "additional": [
                        {
                            "role_id": assignment["role_id"],
                            "boundaries": [
                                {
                                    "kind": boundary["kind"],
                                    "organization_id": boundary["organization_id"],
                                }
                                for boundary in assignment["boundaries"]
                            ],
                        }
                        for assignment in current["additional"]
                    ]
                    + [
                        {
                            "role_id": role["id"],
                            "boundaries": [
                                {"kind": "organization", "organization_id": org1["id"]}
                            ],
                        }
                    ],
                },
            )
            assert replacement.status_code == 200, replacement.text

            response = e2e_client.post(
                "/api/chat/conversations",
                json={
                    "agent_id": agent["id"],
                    "channel": "chat",
                    "title": "Cross-org chat with grant",
                },
                headers=provider_org_user.headers,
            )
            assert response.status_code == 201, response.text
            assert response.json()["agent_id"] == agent["id"]
        finally:
            e2e_client.delete(
                f"/api/agents/{agent['id']}",
                headers=platform_admin.headers,
            )
            e2e_client.delete(
                f"/api/roles/{role['id']}",
                headers=platform_admin.headers,
            )


# =============================================================================
# Durable Chat Run Tests
# =============================================================================


class TestDurableChatRuns:
    """Test the request/replay boundary used by the realtime chat client."""

    @pytest.mark.asyncio
    async def test_state_restores_latest_request_context_without_accumulating(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
        db_session,
    ):
        conversation_id = UUID(test_conversation["id"])
        conversation = await db_session.get(Conversation, conversation_id)
        assert conversation is not None
        conversation.extra_data = {"channel_marker": "preserved"}
        await db_session.commit()
        profile_id = uuid4()
        for input_tokens, cache_read_tokens in [(105_000, 78_750), (60_000, 45_000)]:
            await store_chat_context_usage(
                db_session,
                conversation_id,
                ChatContextUsage(
                    input_tokens=input_tokens,
                    context_window=475_000,
                    cache_read_tokens=cache_read_tokens,
                    model_profile_id=profile_id,
                ),
            )
            await db_session.commit()

        state = e2e_client.get(
            f"/api/chat/conversations/{conversation_id}/state",
            headers=platform_admin.headers,
        )
        assert state.status_code == 200, state.text
        assert state.json()["context_usage"] == {
            "input_tokens": 60_000,
            "context_window": 475_000,
            "cache_read_tokens": 45_000,
            "model_profile_id": str(profile_id),
        }
        await db_session.refresh(conversation)
        assert conversation.extra_data["channel_marker"] == "preserved"

    def test_submission_is_idempotent_and_state_replays_the_persisted_turn(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
    ):
        run_id = str(uuid4())
        message_id = str(uuid4())
        request = {
            "conversation_id": test_conversation["id"],
            "client_run_id": run_id,
            "user_message_id": message_id,
            "content": "Keep this turn durable while I reconnect.",
        }

        submitted = e2e_client.post(
            "/api/chat/runs",
            json=request,
            headers=platform_admin.headers,
        )
        assert submitted.status_code == 201, submitted.text
        assert submitted.json()["run_id"] == run_id
        assert submitted.json()["user_message"]["id"] == message_id
        assert submitted.json()["idempotent"] is False

        repeated = e2e_client.post(
            "/api/chat/runs",
            json=request,
            headers=platform_admin.headers,
        )
        assert repeated.status_code == 201, repeated.text
        assert repeated.json()["run_id"] == run_id
        assert repeated.json()["user_message"]["id"] == message_id
        assert repeated.json()["idempotent"] is True

        conflicting = e2e_client.post(
            "/api/chat/runs",
            json={**request, "content": "Reuse the id for a different turn."},
            headers=platform_admin.headers,
        )
        assert conflicting.status_code == 409, conflicting.text

        state = e2e_client.get(
            f"/api/chat/conversations/{test_conversation['id']}/state",
            headers=platform_admin.headers,
        )
        assert state.status_code == 200, state.text
        payload = state.json()
        assert any(message["id"] == message_id for message in payload["messages"])
        assert any(event["run_id"] == run_id for event in payload["events"])
        assert payload["latest_sequence"] >= 1


# =============================================================================
# Message Tests
# =============================================================================


class TestMessages:
    """Test message operations."""

    def test_get_messages_empty(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
    ):
        """Test getting messages from empty conversation."""
        response = e2e_client.get(
            f"/api/chat/conversations/{test_conversation['id']}/messages",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200

        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 0

    def test_get_messages_from_nonexistent_conversation(
        self,
        e2e_client,
        platform_admin,
    ):
        """Test getting messages from nonexistent conversation returns 404."""
        import uuid
        fake_id = str(uuid.uuid4())

        response = e2e_client.get(
            f"/api/chat/conversations/{fake_id}/messages",
            headers=platform_admin.headers,
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_get_messages_returns_the_latest_window_in_display_order(
        self,
        e2e_client,
        db_session,
        platform_admin,
        test_conversation,
    ):
        conversation_id = UUID(test_conversation["id"])
        for sequence in range(1, 106):
            db_session.add(
                Message(
                    conversation_id=conversation_id,
                    role=MessageRole.USER,
                    content=f"message {sequence}",
                    sequence=sequence,
                )
            )
        await db_session.commit()

        response = e2e_client.get(
            f"/api/chat/conversations/{conversation_id}/messages",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200, response.text
        assert [message["sequence"] for message in response.json()] == list(
            range(6, 106)
        )

    def test_send_message_without_llm_config(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
        llm_config_cleanup,
    ):
        """Test sending message fails gracefully without LLM config."""
        response = e2e_client.post(
            f"/api/chat/conversations/{test_conversation['id']}/messages",
            json={"message": "Hello, agent!"},
            headers=platform_admin.headers,
        )
        # Should fail with 500 because LLM is not configured
        assert response.status_code == 500

    def test_send_message_to_nonexistent_conversation(
        self,
        e2e_client,
        platform_admin,
    ):
        """Test sending message to nonexistent conversation returns 404."""
        import uuid
        fake_id = str(uuid.uuid4())

        response = e2e_client.post(
            f"/api/chat/conversations/{fake_id}/messages",
            json={"message": "Hello!"},
            headers=platform_admin.headers,
        )
        assert response.status_code == 404


class TestMessagesWithLLM:
    """Test message operations that require LLM configuration."""

    def test_send_message_and_get_response(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
        llm_anthropic_configured,
    ):
        """Test sending a message and receiving a response."""
        import time

        # Retry logic for transient API errors (rate limiting, overloaded, etc.)
        max_retries = 3
        for attempt in range(max_retries):
            response = e2e_client.post(
                f"/api/chat/conversations/{test_conversation['id']}/messages",
                json={"message": "Say 'Hello Test' and nothing else."},
                headers=platform_admin.headers,
                timeout=30.0,  # LLM calls can take a few seconds
            )

            if response.status_code == 200:
                break
            elif response.status_code == 500:
                error_text = response.text.lower()
                if "overloaded" in error_text or "rate" in error_text:
                    if attempt < max_retries - 1:
                        time.sleep(2 ** attempt)  # Exponential backoff
                        continue
            # For other errors, fail immediately
            break

        assert response.status_code == 200, f"Send message failed: {response.text}"

        data = response.json()
        assert "content" in data
        assert "message_id" in data
        # The response should contain something
        assert len(data["content"]) > 0

    def test_messages_are_persisted(
        self,
        e2e_client,
        platform_admin,
        test_conversation,
        llm_anthropic_configured,
    ):
        """Test that messages are persisted after sending."""
        import time

        # Retry logic for transient API errors (rate limiting, overloaded, etc.)
        max_retries = 3
        for attempt in range(max_retries):
            # Send a message
            response = e2e_client.post(
                f"/api/chat/conversations/{test_conversation['id']}/messages",
                json={"message": "Reply with the word 'test' only."},
                headers=platform_admin.headers,
                timeout=30.0,
            )

            if response.status_code == 200:
                break
            elif response.status_code == 500:
                error_text = response.text.lower()
                if "overloaded" in error_text or "rate" in error_text:
                    if attempt < max_retries - 1:
                        time.sleep(2 ** attempt)  # Exponential backoff
                        continue
            # For other errors, fail immediately
            break

        assert response.status_code == 200

        # Get messages - should have user message and assistant response
        response = e2e_client.get(
            f"/api/chat/conversations/{test_conversation['id']}/messages",
            headers=platform_admin.headers,
        )
        assert response.status_code == 200

        messages = response.json()
        assert len(messages) >= 2  # At least user message + assistant response

        # Find user and assistant messages
        roles = [m["role"] for m in messages]
        assert "user" in roles
        assert "assistant" in roles


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def test_chat_agent(e2e_client, platform_admin):
    """Create a test agent for chat tests."""
    response = e2e_client.post(
        "/api/agents",
        json={
            "name": "E2E Chat Test Agent",
            "description": "Agent for chat E2E testing",
            "system_prompt": "You are a helpful test assistant. Keep your responses brief.",
            "channels": ["chat"],
            "access_level": "authenticated",
        },
        headers=platform_admin.headers,
    )
    assert response.status_code == 201, f"Failed to create test agent: {response.text}"
    agent = response.json()

    yield agent

    # Cleanup - delete the agent
    try:
        e2e_client.delete(
            f"/api/agents/{agent['id']}",
            headers=platform_admin.headers,
        )
    except Exception as e:
        # Best-effort fixture cleanup; teardown shouldn't fail the test
        logger.debug(f"fixture cleanup error: {e}")


@pytest.fixture
def test_conversation(e2e_client, platform_admin, test_chat_agent):
    """Create a test conversation for use in tests."""
    response = e2e_client.post(
        "/api/chat/conversations",
        json={
            "agent_id": test_chat_agent["id"],
            "channel": "chat",
            "title": "E2E Test Conversation",
        },
        headers=platform_admin.headers,
    )
    assert response.status_code == 201, f"Failed to create test conversation: {response.text}"
    conversation = response.json()

    yield conversation

    # Cleanup - delete the conversation
    try:
        e2e_client.delete(
            f"/api/chat/conversations/{conversation['id']}",
            headers=platform_admin.headers,
        )
    except Exception as e:
        # Best-effort fixture cleanup; teardown shouldn't fail the test
        logger.debug(f"fixture cleanup error: {e}")
