"""Task 4: capture declares the integrations a solution's workflows reference.

Mirrors test_solution_capture.py's fixtures (db_session + an in-memory repo).
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from src.models.orm.applications import Application
from src.models.orm.external_mcp import MCPServer
from src.models.orm.integrations import Integration
from src.models.orm.oauth import OAuthProvider
from src.models.orm.solution_connection_schema import SolutionConnectionSchema
from src.models.orm.solution_file_location import SolutionFileLocation
from src.models.orm.solutions import Solution
from src.models.orm.workflows import Workflow
from src.services.solutions.capture import SolutionCaptureService


pytestmark = pytest.mark.e2e


class _FakeRepo:
    """In-memory stand-in for RepoStorage: maps repo paths to byte content."""

    def __init__(self, files: dict[str, bytes]):
        self._files = files

    async def list(self, prefix: str = "") -> list[str]:
        return [p for p in self._files if p.startswith(prefix)]

    async def read(self, path: str) -> bytes:
        try:
            return self._files[path]
        except KeyError as exc:
            raise FileNotFoundError(path) from exc


async def _make_solution(db, *, org_id=None) -> Solution:
    sol = Solution(
        id=uuid.uuid4(),
        slug=f"conn-{uuid.uuid4().hex[:8]}",
        name="Conn",
        organization_id=org_id,
    )
    db.add(sol)
    await db.flush()
    return sol


async def test_capture_declares_referenced_integration(db_session) -> None:
    db = db_session
    sol = await _make_solution(db)

    wf = Workflow(
        id=uuid.uuid4(),
        name=f"wf-{uuid.uuid4().hex[:8]}",
        function_name="main",
        path="workflows/sync.py",
        type="workflow",
        is_active=True,
        solution_id=sol.id,
    )
    db.add(wf)

    integ = Integration(id=uuid.uuid4(), name="HaloPSA")
    db.add(integ)
    await db.flush()
    # OAuth provider carries client_id — the template MUST scrub it.
    db.add(OAuthProvider(
        id=uuid.uuid4(),
        provider_name="halopsa",
        display_name="HaloPSA",
        client_id="super-secret-client-id",
        encrypted_client_secret=b"nope",
        integration_id=integ.id,
    ))
    await db.flush()

    repo = _FakeRepo({
        "workflows/sync.py": b'tickets = sdk.integrations.get("HaloPSA").list()\n',
    })

    svc = SolutionCaptureService(db, repo=repo)
    entries = await svc._connection_entries(sol.id)

    names = {e["integration_name"] for e in entries}
    assert "HaloPSA" in names
    halo = next(e for e in entries if e["integration_name"] == "HaloPSA")
    assert halo["template"]["name"] == "HaloPSA"
    # Secret-scrubbed: the carried OAuth shape never includes client_id.
    assert "client_id" not in (halo["template"].get("oauth") or {})

    # A SolutionConnectionSchema row was upserted for the install.
    rows = (
        await db.execute(
            select(SolutionConnectionSchema).where(
                SolutionConnectionSchema.solution_id == sol.id
            )
        )
    ).scalars().all()
    assert {r.integration_name for r in rows} == {"HaloPSA"}
    assert rows[0].template["name"] == "HaloPSA"
    assert "client_id" not in (rows[0].template.get("oauth") or {})


async def test_capture_uses_active_integration_when_name_was_reused(db_session) -> None:
    db = db_session
    sol = await _make_solution(db)
    name = f"capture-reused-{uuid.uuid4().hex[:8]}"
    db.add(
        Workflow(
            id=uuid.uuid4(),
            name=f"wf-{uuid.uuid4().hex[:8]}",
            function_name="main",
            path="workflows/sync.py",
            type="workflow",
            is_active=True,
            solution_id=sol.id,
        )
    )
    db.add_all([
        Integration(name=name, is_deleted=True, default_entity_id="retired"),
        Integration(name=name, default_entity_id="active"),
    ])
    await db.flush()

    entries = await SolutionCaptureService(
        db, repo=_FakeRepo({"workflows/sync.py": f'integrations.get("{name}")'.encode()})
    )._connection_entries(sol.id)

    assert len(entries) == 1
    assert entries[0]["integration_name"] == name
    assert entries[0]["position"] == 0
    assert "default_entity_id" not in entries[0]["template"]


async def test_capture_declares_standalone_app_connection_requirements(db_session) -> None:
    """Fresh capture keeps App-owned integration and MCP declarations distinct."""
    db = db_session
    sol = await _make_solution(db)
    name = f"shared-{uuid.uuid4().hex[:8]}"
    app = Application(
        id=uuid.uuid4(),
        name="Personal dashboard",
        slug=f"personal-{uuid.uuid4().hex[:8]}",
        app_model="standalone_v2",
        solution_id=sol.id,
        connection_requirements=[
            {"name": name, "kind": "integration"},
            {"name": name, "kind": "mcp_server"},
        ],
    )
    integration = Integration(
        name=name,
        connection_fields=[{
            "key": "tenant", "label": "Tenant", "managed": False,
            "source_integration": None,
        }],
        allow_personal_connections=True,
        default_entity_id="source-tenant",
    )
    server = MCPServer(
        name=name,
        server_url="https://mcp.example.test",
        connection_fields=[{
            "key": "region", "label": "Region", "managed": False,
            "source_integration": None,
        }],
        allow_personal_connections=True,
    )
    db.add_all([
        app,
        integration,
        server,
    ])
    await db.flush()
    server_provider = OAuthProvider(
        provider_name=f"mcp-{uuid.uuid4().hex[:8]}",
        client_id="capture-only-client-id",
        encrypted_client_secret=b"capture-only-secret",
        scopes=["tools.read"],
        token_url="https://auth.example.test/source-tenant/token",
    )
    db.add_all([
        OAuthProvider(
            provider_name=f"integration-{uuid.uuid4().hex[:8]}",
            client_id="capture-only-client-id",
            encrypted_client_secret=b"capture-only-secret",
            integration_id=integration.id,
            scopes=["profile.read"],
        ),
        server_provider,
    ])
    await db.flush()
    server.oauth_provider_id = server_provider.id
    await db.flush()

    entries = await SolutionCaptureService(db, repo=_FakeRepo({}))._connection_entries(sol.id)

    assert {(entry["kind"], entry["integration_name"]) for entry in entries} == {
        ("integration", name), ("mcp_server", name),
    }
    assert all(entry["app_ids"] == [str(app.id)] for entry in entries)
    integration = next(entry for entry in entries if entry["kind"] == "integration")
    assert integration["template"]["connection_fields"][0]["key"] == "tenant"
    assert integration["template"]["allow_personal_connections"] is True
    assert integration["template"]["oauth"]["scopes"] == ["profile.read"]
    assert "default_entity_id" not in integration["template"]
    mcp = next(entry for entry in entries if entry["kind"] == "mcp_server")
    assert mcp["template"]["connection_fields"][0]["key"] == "region"
    assert mcp["template"]["allow_personal_connections"] is True
    assert mcp["template"]["oauth"]["scopes"] == ["tools.read"]
    assert set(mcp["template"]["oauth"]) == {"scopes"}
    assert "server_url" not in mcp["template"]

    persisted = (
        await db.execute(
            select(SolutionConnectionSchema).where(
                SolutionConnectionSchema.solution_id == sol.id
            )
        )
    ).scalars().all()
    assert {(row.kind, row.integration_name) for row in persisted} == {
        ("integration", name), ("mcp_server", name),
    }


async def test_connection_preview_reports_scope_drift_without_changing_destination(
    db_session,
) -> None:
    """Both connection kinds show portable scope requirements without mutation."""
    from src.services.solutions.connection_requirements import (
        inspect_connection_requirements,
    )

    integration_name = f"integration-{uuid.uuid4().hex[:8]}"
    mcp_name = f"mcp-{uuid.uuid4().hex[:8]}"
    integration = Integration(name=integration_name)
    server = MCPServer(name=mcp_name, server_url="https://mcp.example.test")
    db_session.add_all([integration, server])
    await db_session.flush()

    integration_provider = OAuthProvider(
        provider_name=f"provider-{uuid.uuid4().hex[:8]}",
        client_id="preview-client-id",
        encrypted_client_secret=b"preview-secret",
        integration_id=integration.id,
        scopes=["profile.read"],
    )
    server_provider = OAuthProvider(
        provider_name=f"provider-{uuid.uuid4().hex[:8]}",
        client_id="preview-client-id",
        encrypted_client_secret=b"preview-secret",
        scopes=["tools.read", "destination.extra"],
    )
    db_session.add_all([integration_provider, server_provider])
    await db_session.flush()
    server.oauth_provider_id = server_provider.id
    await db_session.flush()

    requirements = await inspect_connection_requirements(
        db_session,
        [
            {
                "integration_name": integration_name,
                "kind": "integration",
                "template": {
                    "oauth": {
                        "scopes": [
                            "profile.read",
                            "api://{tenant_id}/tasks.read",
                        ],
                    },
                },
            },
            {
                "integration_name": mcp_name,
                "kind": "mcp_server",
                "template": {"oauth": {"scopes": ["tools.read"]}},
            },
        ],
        organization_id=None,
    )

    by_kind = {requirement.kind: requirement for requirement in requirements}
    integration_requirement = by_kind["integration"]
    assert integration_requirement.requested_scopes == [
        "profile.read",
        "api://{tenant_id}/tasks.read",
    ]
    assert integration_requirement.template_issues == [
        "Missing OAuth scopes: api://{tenant_id}/tasks.read",
    ]
    assert integration_requirement.needs_admin_setup is True

    mcp_requirement = by_kind["mcp_server"]
    assert mcp_requirement.requested_scopes == ["tools.read"]
    assert mcp_requirement.template_issues == [
        "Additional OAuth scopes: destination.extra",
    ]
    assert mcp_requirement.needs_admin_setup is True

    await db_session.refresh(integration_provider)
    await db_session.refresh(server_provider)
    assert integration_provider.scopes == ["profile.read"]
    assert server_provider.scopes == ["tools.read", "destination.extra"]


def test_scope_comparison_preserves_legacy_declarations_and_flags_explicit_empty_scope() -> None:
    from src.services.solutions.connection_requirements import (
        _declared_oauth_scopes,
        _oauth_scope_issues,
    )

    assert _declared_oauth_scopes({}) is None
    assert _oauth_scope_issues(None, ["destination.extra"]) == []
    assert _oauth_scope_issues([], ["destination.extra"]) == [
        "Additional OAuth scopes: destination.extra",
    ]


def test_export_retains_same_name_connection_kinds() -> None:
    """YAML keys cannot collapse Integration and MCP declarations sharing a name."""
    from src.services.solutions.deploy import SolutionBundle
    from src.services.solutions.export import build_workspace_zip
    from src.services.solutions.zip_install import preview_zip

    name = "Shared Connection"
    archive = build_workspace_zip(SolutionBundle(
        solution=Solution(slug="same-name", name="Same Name"),
        connection_schemas=[
            {
                "integration_name": name,
                "kind": "integration",
                "template": {
                    "name": name,
                    "default_entity_id": "source-tenant",
                    "oauth": {
                        "token_url": "https://token.example.test",
                        "token_url_defaults": {"tenant": "source-tenant"},
                        "redirect_uri": "https://source.example.test/callback",
                    },
                },
                "app_ids": ["aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"],
                "position": 0,
            },
            {
                "integration_name": name,
                "kind": "mcp_server",
                "template": {
                    "name": name,
                    "oauth": {
                        "scopes": ["tools.read", "api://{tenant_id}/tasks.read"],
                        "token_url": "https://auth.example.test/source-tenant/token",
                        "client_id": "must-not-travel",
                    },
                },
                "app_ids": ["aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"],
                "position": 1,
            },
        ],
    ))

    preview = preview_zip(archive)
    assert {(entry["kind"], entry["integration_name"]) for entry in preview.connection_schemas} == {
        ("integration", name), ("mcp_server", name),
    }
    integration = next(
        entry for entry in preview.connection_schemas if entry["kind"] == "integration"
    )
    assert "default_entity_id" not in integration["template"]
    assert "token_url_defaults" not in integration["template"]["oauth"]
    assert "redirect_uri" not in integration["template"]["oauth"]
    mcp = next(entry for entry in preview.connection_schemas if entry["kind"] == "mcp_server")
    assert mcp["template"]["oauth"]["scopes"] == [
        "tools.read",
        "api://{tenant_id}/tasks.read",
    ]
    assert set(mcp["template"]["oauth"]) == {"scopes"}


async def test_connection_entries_prefers_persisted_rows(db_session) -> None:
    """Drive F4: export/DR of an installed solution must read the persisted
    SolutionConnectionSchema rows, NOT re-scan workflow source.

    For a deployed install the source lives under _solutions/ (unreadable via
    repo.read of the _repo/ path), so the scan path would silently drop every
    declaration. With persisted rows present, _connection_entries returns them
    directly — carrying integration_name + template + position — without needing
    the repo at all.
    """
    db = db_session
    sol = await _make_solution(db)

    # A workflow whose source is NOT in the repo (simulating a deployed install).
    wf = Workflow(
        id=uuid.uuid4(),
        name=f"wf-{uuid.uuid4().hex[:8]}",
        function_name="main",
        path="workflows/sync.py",
        type="workflow",
        is_active=True,
        solution_id=sol.id,
    )
    db.add(wf)

    # Persisted rows created by deploy (out of order to prove position is carried).
    db.add(SolutionConnectionSchema(
        solution_id=sol.id,
        integration_name="Microsoft365",
        template={"name": "Microsoft365", "config_schema": [], "oauth": None},
        position=1,
    ))
    db.add(SolutionConnectionSchema(
        solution_id=sol.id,
        integration_name="HaloPSA",
        template={"name": "HaloPSA", "config_schema": [], "oauth": None},
        position=0,
    ))
    await db.flush()

    # Empty repo: a re-scan would find nothing. Persisted rows must win.
    repo = _FakeRepo({})
    svc = SolutionCaptureService(db, repo=repo)
    entries = await svc._connection_entries(sol.id)

    # Both declarations carried, ordered by position, with templates intact.
    assert [e["integration_name"] for e in entries] == ["HaloPSA", "Microsoft365"]
    assert [e["position"] for e in entries] == [0, 1]
    assert entries[0]["template"]["name"] == "HaloPSA"
    assert entries[1]["template"]["name"] == "Microsoft365"


async def test_connection_entries_idempotent_upsert(db_session) -> None:
    """Re-running capture updates the same row (no unique-constraint blowup)."""
    db = db_session
    sol = await _make_solution(db)
    wf = Workflow(
        id=uuid.uuid4(),
        name=f"wf-{uuid.uuid4().hex[:8]}",
        function_name="main",
        path="workflows/sync.py",
        type="workflow",
        is_active=True,
        solution_id=sol.id,
    )
    db.add(wf)
    db.add(Integration(id=uuid.uuid4(), name="HaloPSA"))
    await db.flush()

    repo = _FakeRepo({"workflows/sync.py": b'integrations.get("HaloPSA")\n'})
    svc = SolutionCaptureService(db, repo=repo)
    await svc._connection_entries(sol.id)
    await db.flush()
    await svc._connection_entries(sol.id)
    await db.flush()

    rows = (
        await db.execute(
            select(SolutionConnectionSchema).where(
                SolutionConnectionSchema.solution_id == sol.id
            )
        )
    ).scalars().all()
    assert len(rows) == 1


async def test_bundle_for_includes_persisted_file_locations(db_session) -> None:
    db = db_session
    sol = await _make_solution(db)
    db.add(SolutionFileLocation(solution_id=sol.id, location="invoices", position=1))
    db.add(SolutionFileLocation(solution_id=sol.id, location="reports", position=0))
    await db.flush()

    bundle = await SolutionCaptureService(db, repo=_FakeRepo({})).bundle_for(sol)

    assert bundle.file_locations == ["reports", "invoices"]
