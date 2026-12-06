"""CLI workload identity commands use the same API as Settings."""

from unittest.mock import AsyncMock, Mock, patch

from click.testing import CliRunner

from bifrost.commands.admin import admin_group


def test_create_sends_a_global_integration_target():
    client = AsyncMock()
    client.post.return_value = Mock()
    client.post.return_value.json.return_value = {"id": "source-1", "name": "Reports"}
    with patch("bifrost.client.BifrostClient.get_instance", return_value=client):
        result = CliRunner().invoke(admin_group, [
            "workload-identities", "create", "--name", "Reports", "--file", "reports.jwt",
            "--client-id", "reports-client", "--token-endpoint", "https://issuer.example.test/token",
        ])

    assert result.exit_code == 0, result.output
    client.post.assert_awaited_once_with("/api/admin/workload-identities", json={
        "name": "Reports",
        "file": "reports.jwt",
        "client_id": "reports-client",
        "token_endpoint": "https://issuer.example.test/token",
        "scope": "",
        "resource_url": None,
        "allowed_targets": [{"kind": "integration", "organization_id": "GLOBAL"}],
    })


def test_update_sends_only_requested_identity_fields():
    client = AsyncMock()
    client.patch.return_value = Mock()
    client.patch.return_value.json.return_value = {"id": "source-1", "name": "Renamed Reports"}
    with patch("bifrost.client.BifrostClient.get_instance", return_value=client):
        result = CliRunner().invoke(admin_group, [
            "workload-identities", "update", "source-1", "--name", "Renamed Reports",
        ])

    assert result.exit_code == 0, result.output
    client.patch.assert_awaited_once_with(
        "/api/admin/workload-identities/source-1", json={"name": "Renamed Reports"},
    )


def test_delete_removes_identity_by_source_id():
    client = AsyncMock()
    client.delete.return_value = Mock()
    with patch("bifrost.client.BifrostClient.get_instance", return_value=client):
        result = CliRunner().invoke(admin_group, [
            "workload-identities", "delete", "source-1",
        ])

    assert result.exit_code == 0, result.output
    client.delete.assert_awaited_once_with("/api/admin/workload-identities/source-1")


def test_update_global_target_clears_an_old_mcp_resource_url():
    client = AsyncMock()
    client.patch.return_value = Mock()
    client.patch.return_value.json.return_value = {"id": "source-1", "name": "Reports"}
    with patch("bifrost.client.BifrostClient.get_instance", return_value=client):
        result = CliRunner().invoke(admin_group, [
            "workload-identities", "update", "source-1", "--global-integration",
        ])

    assert result.exit_code == 0, result.output
    client.patch.assert_awaited_once_with(
        "/api/admin/workload-identities/source-1",
        json={
            "allowed_targets": [{"kind": "integration", "organization_id": "GLOBAL"}],
            "resource_url": None,
        },
    )
