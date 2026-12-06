"""Workload identity lifecycle contracts retain safe dependency metadata."""

from uuid import uuid4

from src.models.contracts.workload_identities import (
    MountedWorkloadIdentity,
    WorkloadIdentityDependency,
    WorkloadIdentityDependencies,
    WorkloadIdentityPublic,
    WorkloadIdentityUpdate,
)


def test_identity_update_is_sparse_so_name_remains_editable_while_bound():
    assert WorkloadIdentityUpdate(name="Renamed").model_dump(exclude_unset=True) == {
        "name": "Renamed",
    }


def test_identity_public_exposes_counts_and_only_authorized_dependency_links():
    dependency = WorkloadIdentityDependency(
        kind="mcp",
        id=uuid4(),
        name="Example MCP",
        href="/mcp-servers/server-1/connections/connection-1/edit",
    )
    identity = WorkloadIdentityPublic.model_validate({
        "id": "source-1",
        "name": "Example",
        "file": "assertion.jwt",
        "client_id": "client",
        "token_endpoint": "https://issuer.example.test/token",
        "scope": "",
        "resource_url": None,
        "allowed_targets": [{"organization_id": "GLOBAL", "kind": "integration"}],
        "dependencies": WorkloadIdentityDependencies(
            integration_connections=1,
            mcp_connections=1,
            links=[dependency],
        ),
    })

    assert identity.dependencies.integration_connections == 1
    assert identity.dependencies.mcp_connections == 1
    assert identity.dependencies.links == [dependency]


def test_mounted_identity_returns_safe_audience_claim_hint():
    mounted = MountedWorkloadIdentity(
        file="assertion.jwt",
        issuer="https://issuer.example.test",
        subject="subject",
        client_id_hint=None,
        token_endpoint_hint=None,
        audience=["api://first", "api://second"],
    )

    assert mounted.audience == ["api://first", "api://second"]
