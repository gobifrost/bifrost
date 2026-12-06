"""Unit coverage for workload identity lifecycle validation."""

from src.models.contracts.workload_identities import WorkloadIdentityPublic
from src.routers import workload_identities


def _profile() -> WorkloadIdentityPublic:
    return WorkloadIdentityPublic(
        id="source-1",
        name="Reports",
        file="projected.jwt",
        client_id="reports-client",
        token_endpoint="https://issuer.example.test/token",
        allowed_targets=[{"organization_id": "GLOBAL", "kind": "integration"}],
    )


def test_bound_rename_keeps_validating_shape_without_requiring_the_old_mount(
    monkeypatch,
):
    monkeypatch.setattr(
        workload_identities,
        "is_mounted_assertion",
        lambda _file: (_ for _ in ()).throw(AssertionError("old mount must not be read")),
    )

    workload_identities._validate_profile(_profile(), verify_mounted_file=False)
