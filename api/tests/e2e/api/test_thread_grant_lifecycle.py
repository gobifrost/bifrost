"""Thread grants are independent of display attribution, assignment, and run authority."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete

from src.models.orm import Conversation
from src.models.orm.users import Role, RoleInclusion, UserRole, UserRoleBoundary


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_thread_grants_require_reach_and_survive_independent_revocation(
    db_session, e2e_client, platform_admin, alice_user, org2_user, org1,
):
    parent, child = uuid4(), uuid4()
    headers = platform_admin.headers
    reader = str(alice_user.user_id)
    thread_id = None
    try:
        db_session.add_all([
            Role(id=rid, name=f"Thread grants {rid}", created_by="test")
            for rid in (parent, child)
        ])
        await db_session.flush()
        db_session.add(RoleInclusion(role_id=parent, included_role_id=child))
        db_session.add(UserRole(user_id=UUID(reader), role_id=parent, assigned_by="test"))
        await db_session.flush()
        db_session.add(UserRoleBoundary(
            user_id=UUID(reader), role_id=parent, kind="organization", organization_id=UUID(org1["id"]),
        ))
        await db_session.commit()
        payload = {
            "address": {"subject": "ticket.public", "tenant_id": "halo", "external_conversation_id": str(uuid4())},
            "external_message_id": "vendor-action", "author": reader,
            "content": "Checking delivery", "organization_id": org1["id"],
        }
        saved = e2e_client.post("/api/threads/append", headers=headers, json=payload)
        assert saved.status_code == 201, saved.text
        thread_id = UUID(saved.json()["thread_id"])
        url = f"/api/threads/{thread_id}"
        unseen = e2e_client.get(url, headers=alice_user.headers)
        assert unseen.status_code == 404
        wrong_org = e2e_client.post(f"{url}/share", headers=headers, json={"user_ids": [str(org2_user.user_id)]})
        assert wrong_org.status_code == 409, wrong_org.text
        assignment = {"assignee_user_id": reader}
        denied = e2e_client.patch(url, headers=headers, json=assignment)
        assert denied.status_code == 409
        grant = {"user_ids": [reader], "role_ids": [str(child)]}
        first = e2e_client.post(f"{url}/share", headers=headers, json=grant)
        assert first.status_code == 200, first.text
        repeated = e2e_client.post(f"{url}/share", headers=headers, json=grant)
        grants = repeated.json()["grants"]
        assert len(grants) == 2 and grants == first.json()["grants"]
        assigned = e2e_client.patch(url, headers=headers, json=assignment)
        assert assigned.status_code == 200, assigned.text
        waiting = e2e_client.patch(url, headers=headers, json={"status": "waiting"})
        assert waiting.json()["assignee_user_id"] == reader
        denied = e2e_client.patch(url, headers=alice_user.headers, json={"status": "done"})
        assert denied.status_code == 404
        # A read grant and assignment cannot claim the only execution slot.
        attempted = e2e_client.post(
            "/api/agent-runs/enqueue",
            headers=alice_user.headers,
            json={"message_id": saved.json()["message_id"]},
        )
        assert attempted.status_code == 404, attempted.text
        assert attempted.json()["detail"] == "Incoming message not found"
        direct = next(g for g in grants if g["user_id"])
        removed = e2e_client.delete(f"{url}/share/{direct['id']}", headers=headers)
        assert removed.status_code == 204
        inherited = e2e_client.get(url, headers=alice_user.headers)
        assert inherited.status_code == 200, inherited.text
        assert inherited.json()["grants"] == [] and inherited.json()["status"] == "waiting"
        await db_session.execute(delete(RoleInclusion).where(RoleInclusion.role_id == parent))
        await db_session.commit()
        revoked = e2e_client.get(url, headers=alice_user.headers)
        assert revoked.status_code == 404
    finally:
        await db_session.rollback()
        if thread_id:
            await db_session.execute(delete(Conversation).where(Conversation.id == thread_id))
        await db_session.execute(delete(RoleInclusion).where(RoleInclusion.role_id == parent))
        await db_session.execute(delete(UserRole).where(UserRole.role_id == parent))
        await db_session.execute(delete(Role).where(Role.id.in_([parent, child])))
        await db_session.commit()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_global_thread_is_owner_only_and_refuses_sharing(
    db_session, e2e_client, platform_admin, alice_user,
):
    from src.models.enums import ADDRESSED_CHANNEL
    from src.models.orm.agent_intake import AgentConversationAddress

    thread_id = uuid4()
    owner_id = UUID(str(platform_admin.user_id))
    db_session.add(Conversation(id=thread_id, user_id=owner_id, channel=ADDRESSED_CHANNEL))
    await db_session.flush()
    db_session.add(AgentConversationAddress(
        key=uuid4().hex, owner_id=owner_id, organization_id=None, conversation_id=thread_id,
        address={"tenant_id": "halo", "subject": "ticket.public", "external_conversation_id": str(thread_id)},
    ))
    await db_session.commit()
    try:
        url = f"/api/threads/{thread_id}"
        own = e2e_client.get(url, headers=platform_admin.headers)
        assert own.status_code == 200 and own.json()["organization_id"] is None
        refused = e2e_client.post(
            f"{url}/share", headers=platform_admin.headers, json={"user_ids": [str(alice_user.user_id)]},
        )
        assert refused.status_code == 409
        other = e2e_client.get(url, headers=alice_user.headers)
        assert other.status_code == 404
    finally:
        await db_session.execute(delete(Conversation).where(Conversation.id == thread_id))
        await db_session.commit()


@pytest.mark.e2e
@pytest.mark.asyncio
async def test_external_reader_with_same_role_only_sees_public_ticket(
    db_session, e2e_client, platform_admin, org1,
):
    from src.models.orm.users import User
    from src.services.authorization.callers import load_human_caller
    from src.services.thread_access import accessible_threads, require_thread_access, ThreadAccessUnavailable

    external, role = uuid4(), uuid4()
    org = UUID(org1["id"])
    ids = []
    try:
        db_session.add(User(
            id=external, email=f"{external}@example.test", organization_id=org,
            is_active=True, is_verified=True, is_external=True,
        ))
        db_session.add(Role(id=role, name=f"Mixed role {role}", created_by="test"))
        await db_session.flush()
        db_session.add(UserRole(user_id=external, role_id=role, assigned_by="test"))
        await db_session.flush()
        db_session.add(UserRoleBoundary(user_id=external, role_id=role, kind="organization", organization_id=org))
        await db_session.commit()
        headers = platform_admin.headers
        for subject in ("ticket.public", "ticket.private"):
            saved = e2e_client.post("/api/threads/append", headers=headers, json={
                "address": {"subject": subject, "tenant_id": "halo", "external_conversation_id": str(external)},
                "organization_id": str(org), "external_message_id": "1", "content": "Review", "author": "Vendor",
            })
            assert saved.status_code == 201, saved.text
            thread = UUID(saved.json()["thread_id"])
            ids.append(thread)
            shared = e2e_client.post(
                f"/api/threads/{thread}/share", headers=headers, json={"role_ids": [str(role)]},
            )
            assert shared.status_code == 200, shared.text
        refused = e2e_client.post(
            f"/api/threads/{ids[1]}/share", headers=headers, json={"user_ids": [str(external)]},
        )
        assert refused.status_code == 409
        caller = await load_human_caller(db_session, external)
        visible = await accessible_threads(db_session, caller, limit=10, include_ids=set(ids))
        assert [row.conversation.id for row in visible] == [ids[0]]
        await require_thread_access(db_session, caller, ids[0])
        with pytest.raises(ThreadAccessUnavailable):
            await require_thread_access(db_session, caller, ids[1])
    finally:
        await db_session.rollback()
        await db_session.execute(delete(Conversation).where(Conversation.id.in_(ids)))
        await db_session.execute(delete(UserRole).where(UserRole.role_id == role))
        await db_session.execute(delete(Role).where(Role.id == role))
        await db_session.execute(delete(User).where(User.id == external))
        await db_session.commit()
