"""Live API coverage for private-memory defaults and instruction delivery."""


class TestMemoryAPI:
    def test_memory_defaults_on_for_users_and_supports_opt_out(
        self,
        e2e_client,
        platform_admin,
        org1_user,
    ):
        disabled = e2e_client.put(
            "/api/admin/memory/settings",
            headers=platform_admin.headers,
            json={"enabled": False},
        )
        assert disabled.status_code == 200

        user_default = e2e_client.get(
            "/api/memory/settings",
            headers=org1_user.headers,
        )
        assert user_default.status_code == 200
        assert user_default.json() == {
            "platform_enabled": False,
            "user_enabled": True,
            "effective_enabled": False,
        }

        enabled = e2e_client.put(
            "/api/admin/memory/settings",
            headers=platform_admin.headers,
            json={"enabled": True},
        )
        assert enabled.status_code == 200

        user_enabled = e2e_client.get(
            "/api/memory/settings",
            headers=org1_user.headers,
        )
        assert user_enabled.status_code == 200
        assert user_enabled.json() == {
            "platform_enabled": True,
            "user_enabled": True,
            "effective_enabled": True,
        }

        instructions = e2e_client.get(
            "/api/required-instructions",
            headers=org1_user.headers,
        )
        assert instructions.status_code == 200
        assert instructions.json()["instructions"][0].startswith("# Memory")
        assert "do not save secrets" in instructions.json()["instructions"][0]

        memories = e2e_client.get("/api/memory", headers=org1_user.headers)
        assert memories.status_code == 200
        assert memories.json() == {"entries": [], "count": 0}

        opted_out = e2e_client.put(
            "/api/memory/settings",
            headers=org1_user.headers,
            json={"enabled": False},
        )
        assert opted_out.status_code == 200
        assert opted_out.json()["effective_enabled"] is False
        e2e_client.put(
            "/api/admin/memory/settings",
            headers=platform_admin.headers,
            json={"enabled": False},
        )

    def test_platform_setting_requires_admin(
        self,
        e2e_client,
        org1_user,
    ):
        response = e2e_client.put(
            "/api/admin/memory/settings",
            headers=org1_user.headers,
            json={"enabled": True},
        )
        assert response.status_code == 403

    def test_memory_endpoints_require_authentication(self, e2e_api_url):
        import httpx

        with httpx.Client(base_url=e2e_api_url, timeout=30.0) as client:
            assert client.get("/api/memory/settings").status_code == 401
            assert client.get("/api/memory").status_code == 401
            assert client.get("/api/required-instructions").status_code == 401

    def test_required_instructions_resolve_global_and_organization_sections(
        self,
        e2e_client,
        platform_admin,
        org1,
        org1_user,
        org2_user,
    ):
        global_update = e2e_client.put(
            "/api/admin/required-instructions",
            headers=platform_admin.headers,
            json={"instructions": "Confirm all destructive actions."},
        )
        assert global_update.status_code == 200

        organization_update = e2e_client.put(
            f"/api/admin/required-instructions/organizations/{org1['id']}",
            headers=platform_admin.headers,
            json={"instructions": "Use the Acme runbook."},
        )
        assert organization_update.status_code == 200

        try:
            org1_response = e2e_client.get(
                "/api/required-instructions",
                headers=org1_user.headers,
            )
            assert org1_response.status_code == 200
            org1_instructions = org1_response.json()["instructions"]
            assert "# Global Instructions\n\nConfirm all destructive actions." in org1_instructions
            assert "# Organization Instructions\n\nUse the Acme runbook." in org1_instructions

            org2_response = e2e_client.get(
                "/api/required-instructions",
                headers=org2_user.headers,
            )
            assert org2_response.status_code == 200
            org2_instructions = org2_response.json()["instructions"]
            assert "# Global Instructions\n\nConfirm all destructive actions." in org2_instructions
            assert not any(
                item.startswith("# Organization Instructions")
                for item in org2_instructions
            )
        finally:
            e2e_client.put(
                f"/api/admin/required-instructions/organizations/{org1['id']}",
                headers=platform_admin.headers,
                json={"instructions": ""},
            )
            e2e_client.put(
                "/api/admin/required-instructions",
                headers=platform_admin.headers,
                json={"instructions": ""},
            )

    def test_required_instruction_settings_require_platform_admin(
        self,
        e2e_client,
        org1,
        org1_user,
    ):
        global_response = e2e_client.put(
            "/api/admin/required-instructions",
            headers=org1_user.headers,
            json={"instructions": "Not allowed"},
        )
        organization_response = e2e_client.put(
            f"/api/admin/required-instructions/organizations/{org1['id']}",
            headers=org1_user.headers,
            json={"instructions": "Not allowed"},
        )
        assert global_response.status_code == 403
        assert organization_response.status_code == 403


def test_shared_memory_scope_provenance_and_correction(
    e2e_client, platform_admin, alice_user, bob_user, org2_user, org1, org2,
):
    from contextlib import ExitStack
    from uuid import uuid4

    from shared.builtin_roles import USER_ROLE_ID

    admin = platform_admin.headers
    platform_settings = "/api/admin/memory/settings"
    embeddings = "/api/admin/llm/embedding-config"
    first_org = f"/api/memory/organizations/{org1['id']}"
    second_org = f"/api/memory/organizations/{org2['id']}"
    content = "Use the appointment checklist."
    subject = "contact:42"

    with ExitStack() as cleanup:
        connection = e2e_client.post("/api/admin/ai/connections", headers=admin, json={
            "name": f"Memory fixtures {uuid4().hex[:8]}",
            "provider": "openai_compatible",
            "api_key": "fixture-key",
            "endpoint": "http://scheduler-fixtures:8080/v1",
        })
        connection.raise_for_status()
        connection_id = connection.json()["id"]
        cleanup.callback(lambda: e2e_client.delete(f"/api/admin/ai/connections/{connection_id}", headers=admin).raise_for_status())
        e2e_client.post(embeddings, headers=admin, json={
            "connection_id": connection_id, "model": "fixture-embedding",
        }).raise_for_status()
        cleanup.callback(lambda: e2e_client.delete(embeddings, headers=admin).raise_for_status())
        e2e_client.put(platform_settings, headers=admin, json={"enabled": True}).raise_for_status()
        cleanup.callback(lambda: e2e_client.put(platform_settings, headers=admin, json={"enabled": False}).raise_for_status())

        private = e2e_client.post("/api/memory", headers=alice_user.headers, json={
            "content": "Personal briefing preference", "metadata": {"origin": "existing"},
        })
        private.raise_for_status()
        private_id = private.json()["id"]
        cleanup.callback(lambda: e2e_client.delete(f"/api/memory/{private_id}", headers=alice_user.headers).raise_for_status())

        assert e2e_client.get(first_org, headers=alice_user.headers).status_code == 403
        for user, permissions in [(alice_user, ["memory.read", "memory.readwrite"]), (bob_user, ["memory.read"])]:
            role = e2e_client.post("/api/roles", headers=admin, json={"name": f"Memory {uuid4().hex[:8]}"})
            role.raise_for_status()
            role_id = role.json()["id"]
            cleanup.callback(lambda role_id=role_id: e2e_client.delete(f"/api/roles/{role_id}", headers=admin).raise_for_status())
            e2e_client.put(f"/api/roles/{role_id}/permissions", headers=admin, json={
                "grants": permissions,
            }).raise_for_status()
            boundaries = [{"kind": "organization", "organization_id": org1["id"]}]
            if user is bob_user:
                boundaries.append({"kind": "organization", "organization_id": org2["id"]})
            e2e_client.put(f"/api/users/{user.user_id}/role-assignments", headers=admin, json={
                "base_role_id": str(USER_ROLE_ID),
                "additional": [{
                    "role_id": role_id,
                    "boundaries": boundaries,
                }],
            }).raise_for_status()

        payload = {"content": content, "subject": subject, "metadata": {
            "subject": "wrong", "provenance": {"created": {"user_id": str(bob_user.user_id)}},
        }}
        unauthorized_save = e2e_client.post(first_org, headers=bob_user.headers, json=payload)
        assert unauthorized_save.status_code == 403
        missing_subject = e2e_client.post(first_org, headers=alice_user.headers, json={"content": content})
        assert missing_subject.status_code == 422
        saved = e2e_client.post(first_org, headers=alice_user.headers, json=payload)
        assert saved.status_code == 201, saved.text
        saved_id = saved.json()["id"]
        cleanup.callback(e2e_client.delete, f"{first_org}/{saved_id}", headers=admin)
        assert saved.json()["metadata"] == {
            "subject": subject, "provenance": {"created": {"surface": "api", "user_id": str(alice_user.user_id)}},
        }
        other = e2e_client.post(second_org, headers=admin, json={"content": "Other tenant", "subject": subject})
        other.raise_for_status()
        cleanup.callback(lambda: e2e_client.delete(f"{second_org}/{other.json()['id']}", headers=admin).raise_for_status())

        def search(selected_subject):
            result = e2e_client.post(f"{first_org}/search", headers=bob_user.headers, json={
                "query": "appointment", "subject": selected_subject,
            })
            result.raise_for_status()
            return [entry["id"] for entry in result.json()["results"]]

        assert search(subject) == [saved_id]
        assert search("contact:43") == []
        reachable = e2e_client.get(second_org, headers=bob_user.headers)
        reachable.raise_for_status()
        assert [entry["id"] for entry in reachable.json()["entries"]] == [other.json()["id"]]
        assert e2e_client.get(first_org, headers=org2_user.headers).status_code == 403
        assert e2e_client.get(second_org, headers=alice_user.headers).status_code == 403
        private_delete = e2e_client.delete(f"{first_org}/{private_id}", headers=alice_user.headers)
        assert private_delete.status_code == 404
        cross_org_delete = e2e_client.delete(f"{first_org}/{other.json()['id']}", headers=alice_user.headers)
        assert cross_org_delete.status_code == 404

        update = {"content": "Use the updated appointment checklist."}
        unauthorized_edit = e2e_client.patch(f"{first_org}/{saved_id}", headers=bob_user.headers, json=update)
        assert unauthorized_edit.status_code == 403
        corrected = e2e_client.patch(f"{first_org}/{saved_id}", headers=admin, json=update)
        corrected.raise_for_status()
        assert corrected.json()["content"] == update["content"]
        assert corrected.json()["metadata"]["provenance"] == {
            "created": {"surface": "api", "user_id": str(alice_user.user_id)},
            "updated": {"surface": "api", "user_id": str(platform_admin.user_id)},
        }
        e2e_client.delete(f"{first_org}/{saved_id}", headers=alice_user.headers).raise_for_status()
        assert search(subject) == []
        private_list = e2e_client.get("/api/memory", headers=alice_user.headers)
        private_list.raise_for_status()
        assert private_list.json()["entries"] == [private.json()]
