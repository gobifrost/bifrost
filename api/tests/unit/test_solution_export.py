"""Unit tests for Solution export — ``build_workspace_zip`` must serialize a
bundle into the SAME workspace shape the zip-install preview consumes, so an
export is directly re-installable (round-trip proof, no DB/S3)."""
from __future__ import annotations

import base64
import io
import uuid
import zipfile
from pathlib import Path

import pytest

from shared.builtin_roles import PLATFORM_ADMIN_ROLE_ID, DECRYPTION_ROLE_ID
from src.models.orm.users import UserRole, UserRoleBoundary
from src.core.auth import ExecutionContext
from src.core.principal import UserPrincipal
from src.models.orm.solutions import Solution
from src.routers.solutions import export_solution
from src.services.solutions.deploy import SolutionBundle
from src.services.solutions.export import (
    add_encrypted_content_to_workspace_zip,
    add_live_content_to_workspace_zip_file,
    build_workspace_zip,
    copy_workspace_zip_with_readme,
)
from src.services.solutions.secrets_blob import SolutionContent, decode_secrets_blob
from src.services.solutions.source_artifact import SolutionSourceArtifactStorage
from src.services.solutions.zip_install import preview_zip

_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfakepng").decode("ascii")

WF_ID = "11111111-1111-1111-1111-111111111111"
TBL_ID = "22222222-2222-2222-2222-222222222222"
APP_ID = "33333333-3333-3333-3333-333333333333"
FORM_ID = "44444444-4444-4444-4444-444444444444"
AGENT_ID = "55555555-5555-5555-5555-555555555555"


def _bundle() -> SolutionBundle:
    solution = Solution(
        slug="exp-demo",
        name="Export Demo",
        organization_id=None,
        allow_outbound_access=True,
    )
    return SolutionBundle(
        solution=solution,
        version="1.2.3",
        logo_b64=_PNG,
        logo_content_type="image/png",
        python_files={
            "workflows/main.py": "def run(sdk):\n    return 'ok'\n",
            "modules/helper.py": "X = 1\n",
        },
        workflows=[
            {
                "id": WF_ID,
                "name": "main",
                "function_name": "run",
                "path": "workflows/main.py",
                "source": "def run(sdk):\n    return 'ok'\n",
                "endpoint_enabled": True,
                "timeout_seconds": 60,
                "requested_permissions": {
                    "mode": "restricted",
                    "grants": [{"permission": "tables.read"}],
                },
            }
        ],
        tables=[
            {
                "id": TBL_ID,
                "name": "things",
                "description": "demo rows",
                "schema": {"fields": [{"name": "title", "type": "string"}]},
                "policies": [{"name": "member_read", "actions": ["read"]}],
            }
        ],
        apps=[
            {
                "id": APP_ID,
                "slug": "dash",
                "name": "Dash",
                "description": "the app",
                "app_model": "standalone_v2",
                "dependencies": {"react": "^18.0.0"},
                "access_level": "role_based",
                "roles": [],
                "role_names": ["Staff"],
                "logo_b64": _PNG,
                "logo_content_type": "image/png",
                "src_files": {"src/App.tsx": "export default () => null;\n"},
                "bin_files": {"public/font.woff2": base64.b64encode(b"\x00\x01binary").decode("ascii")},
            }
        ],
        forms=[{
            "id": FORM_ID,
            "name": "Intake",
            "form_schema": {"fields": [{"key": "email"}]},
        }],
        agents=[{"id": AGENT_ID, "name": "Helper", "system_prompt": "be helpful"}],
        config_schemas=[
            {
                "id": "API_KEY",
                "key": "API_KEY",
                "type": "secret",
                "required": True,
                "description": "needed",
                "default": None,
                "position": 0,
            }
        ],
        file_locations=["reports", "invoices"],
    )


async def _admin(db, seeded_user, *, secrets=False) -> tuple[ExecutionContext, UserPrincipal]:
    for role_id in [PLATFORM_ADMIN_ROLE_ID, *([DECRYPTION_ROLE_ID] if secrets else [])]:
        db.add_all([
            UserRole(user_id=seeded_user.id, role_id=role_id, assigned_by="test"),
            UserRoleBoundary(user_id=seeded_user.id, role_id=role_id, kind="platform"),
        ])
    await db.flush()
    user = UserPrincipal(
        user_id=seeded_user.id, email=seeded_user.email,
        organization_id=seeded_user.organization_id,
    )
    return ExecutionContext(user=user, org_id=None, db=db), user


def _response_bytes(response) -> bytes:  # noqa: ANN001
    path = Path(response.path)
    try:
        return path.read_bytes()
    finally:
        path.unlink(missing_ok=True)


def test_export_omits_instance_private_source_authority() -> None:
    bundle = _bundle()
    source_id = uuid.uuid4()
    bundle.solution.git_source_id = source_id
    with zipfile.ZipFile(io.BytesIO(build_workspace_zip(bundle))) as archive:
        exported = b"\n".join(archive.read(name) for name in archive.namelist())
    assert b"git_source_id" not in exported
    assert str(source_id).encode() not in exported


def test_export_round_trips_through_preview() -> None:
    data = build_workspace_zip(_bundle())
    result = preview_zip(data)

    assert result.slug == "exp-demo"
    assert result.name == "Export Demo"
    # The exported descriptor carries no install scope — kind is the installer's
    # deploy-time choice (--org/--global), derived from organization_id.
    assert result.scope is None
    assert result.version == "1.2.3"
    assert result.logo  # descriptor points at a real logo file in the zip

    assert [w["id"] for w in result.workflows] == [WF_ID]
    wf = result.workflows[0]
    assert wf["function_name"] == "run"
    assert wf["endpoint_enabled"] is True  # full body passthrough, not a subset
    assert wf["timeout_seconds"] == 60
    assert wf["source"] == "def run(sdk):\n    return 'ok'\n"
    assert wf["requested_permissions"] == {
        "mode": "restricted",
        "grants": [{"permission": "tables.read"}],
    }

    assert [t["id"] for t in result.tables] == [TBL_ID]
    tbl = result.tables[0]
    assert tbl["schema"] == {"fields": [{"name": "title", "type": "string"}]}
    assert tbl["policies"] == [{"name": "member_read", "actions": ["read"]}]

    assert [f["id"] for f in result.forms] == [FORM_ID]
    assert result.forms[0]["form_schema"] == {"fields": [{"key": "email"}]}
    assert [a["id"] for a in result.agents] == [AGENT_ID]
    assert result.agents[0]["system_prompt"] == "be helpful"

    assert [c["key"] for c in result.config_schemas] == ["API_KEY"]
    assert result.config_schemas[0]["required"] is True
    assert result.file_locations == ["reports", "invoices"]


def test_export_apps_round_trip_source_and_logo() -> None:
    bundle = _bundle()
    bundle.apps[0]["prebuilt_sdk_metadata"] = {
        "package_version": "9.9.9",
        "fingerprint": "sdk-built-by-cli",
        "contract_version": 42,
    }
    bundle.apps[0]["build_recipe"] = {"schema": 1}
    bundle.apps[0]["reuse_deployment_id"] = "deployment"
    data = build_workspace_zip(bundle)
    result = preview_zip(data)

    assert [a["id"] for a in result.apps] == [APP_ID]
    app = result.apps[0]
    assert app["slug"] == "dash"
    assert app["path"] == "apps/dash"  # exporter normalizes captured repo_path
    assert app["app_model"] == "standalone_v2"
    assert app["dependencies"] == {"react": "^18.0.0"}
    assert app["role_names"] == ["Staff"]
    # Source + binary assets survive the round trip (the preview collector
    # re-reads them from the zip's app dir).
    assert app["src_files"]["src/App.tsx"] == "export default () => null;\n"
    assert base64.b64decode(app["bin_files"]["public/font.woff2"]) == b"\x00\x01binary"
    # The app logo came back as a real file referenced by the manifest.
    assert app["logo_b64"] == _PNG
    assert app["logo_content_type"] == "image/png"
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = archive.read(".bifrost/apps.yaml").decode()
    assert "prebuilt_sdk_metadata" not in manifest
    assert "build_recipe" not in manifest
    assert "reuse_deployment_id" not in manifest


def test_export_uses_source_logo_member_when_it_matches_metadata_logo() -> None:
    bundle = _bundle()
    logo = base64.b64decode(_PNG)
    bundle.apps[0]["bin_files"]["app-logo.png"] = base64.b64encode(logo).decode()

    with zipfile.ZipFile(io.BytesIO(build_workspace_zip(bundle))) as archive:
        logo_path = "apps/dash/app-logo.png"
        assert archive.namelist().count(logo_path) == 1
        assert archive.read(logo_path) == logo
        manifest = archive.read(".bifrost/apps.yaml").decode()

    assert "logo: app-logo.png" in manifest


def test_export_preserves_different_source_logo_at_unique_metadata_path() -> None:
    bundle = _bundle()
    source_logo = b"user-authored logo bytes"
    metadata_logo = base64.b64decode(_PNG)
    bundle.apps[0]["bin_files"]["app-logo.png"] = base64.b64encode(source_logo).decode()

    with zipfile.ZipFile(io.BytesIO(build_workspace_zip(bundle))) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert archive.read("apps/dash/app-logo.png") == source_logo
        assert archive.read("apps/dash/app-logo-metadata.png") == metadata_logo
        manifest = archive.read(".bifrost/apps.yaml").decode()

    assert "logo: app-logo-metadata.png" in manifest


def test_export_uses_next_metadata_logo_path_when_first_is_user_source() -> None:
    bundle = _bundle()
    bundle.apps[0]["bin_files"].update({
        "app-logo.png": base64.b64encode(b"user app logo").decode(),
        "app-logo-metadata.png": base64.b64encode(b"user metadata logo").decode(),
    })

    with zipfile.ZipFile(io.BytesIO(build_workspace_zip(bundle))) as archive:
        assert archive.read("apps/dash/app-logo.png") == b"user app logo"
        assert archive.read("apps/dash/app-logo-metadata.png") == b"user metadata logo"
        assert archive.read("apps/dash/app-logo-metadata-2.png") == base64.b64decode(_PNG)
        manifest = archive.read(".bifrost/apps.yaml").decode()

    assert "logo: app-logo-metadata-2.png" in manifest


def test_export_reuses_identical_metadata_logo_path_after_preview_round_trip() -> None:
    bundle = _bundle()
    metadata_logo = base64.b64decode(_PNG)
    bundle.apps[0]["bin_files"].update({
        "app-logo.png": base64.b64encode(b"user app logo").decode(),
        "app-logo-metadata.png": base64.b64encode(metadata_logo).decode(),
    })
    first = build_workspace_zip(bundle)
    round_trip = _bundle()
    round_trip.apps = preview_zip(first).apps

    with zipfile.ZipFile(io.BytesIO(build_workspace_zip(round_trip))) as archive:
        names = archive.namelist()
        assert len(names) == len(set(names))
        assert archive.read("apps/dash/app-logo.png") == b"user app logo"
        assert archive.read("apps/dash/app-logo-metadata.png") == metadata_logo
        assert "apps/dash/app-logo-metadata-2.png" not in names
        manifest = archive.read(".bifrost/apps.yaml").decode()

    assert "logo: app-logo-metadata.png" in manifest


def test_export_python_source_verbatim() -> None:
    data = build_workspace_zip(_bundle())
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        assert "workflows/main.py" in names
        assert "modules/helper.py" in names
        assert z.read("workflows/main.py").decode() == "def run(sdk):\n    return 'ok'\n"
        # Solution logo file present at the descriptor's path.
        assert "solution-logo.png" in names


def test_export_is_deterministic() -> None:
    """Idempotent finalize retries must not churn bytes (fixed zip mtimes)."""
    assert build_workspace_zip(_bundle()) == build_workspace_zip(_bundle())


def test_export_writes_files_yaml_top_level_locations() -> None:
    with zipfile.ZipFile(io.BytesIO(build_workspace_zip(_bundle()))) as z:
        payload = z.read(".bifrost/files.yaml").decode()

    assert payload == "locations:\n- reports\n- invoices\n"


def test_export_descriptor_omits_scope_regardless_of_org() -> None:
    """The exported descriptor never carries scope — not for an org install nor
    a global one. Install kind is the installer's deploy-time choice, derived
    from organization_id, so it must not be baked into the portable definition."""
    import uuid

    b = _bundle()
    b.solution.organization_id = uuid.uuid4()
    b.solution.allow_outbound_access = False
    result = preview_zip(build_workspace_zip(b))
    assert result.scope is None
    # And the raw descriptor in the zip has no scope: key.
    import yaml

    with zipfile.ZipFile(io.BytesIO(build_workspace_zip(b))) as z:
        descriptor = yaml.safe_load(z.read("bifrost.solution.yaml"))
    assert "scope" not in descriptor


def test_full_export_overlays_encrypted_content_without_rebuilding_source() -> None:
    source_zip = build_workspace_zip(_bundle())

    data = add_encrypted_content_to_workspace_zip(
        source_zip,
        SolutionContent(
            config_values={"API_KEY": "secret-value"},
            table_data={"things": [{"title": "stored row"}]},
        ),
        password="pw",
    )

    assert data != source_zip
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        assert "apps/dash/src/App.tsx" in names
        assert "workflows/main.py" in names
        blob = z.read(".bifrost/secrets.enc").decode()

    content = decode_secrets_blob(blob, password="pw")
    assert content.config_values == {"API_KEY": "secret-value"}
    assert content.table_data == {"things": [{"title": "stored row"}]}


def test_full_export_replaces_any_existing_encrypted_content() -> None:
    source_zip = add_encrypted_content_to_workspace_zip(
        build_workspace_zip(_bundle()),
        SolutionContent(config_values={"OLD": "value"}),
        password="old",
    )

    data = add_encrypted_content_to_workspace_zip(
        source_zip,
        SolutionContent(config_values={"NEW": "value"}),
        password="new",
    )

    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert z.namelist().count(".bifrost/secrets.enc") == 1
        blob = z.read(".bifrost/secrets.enc").decode()
    content = decode_secrets_blob(blob, password="new")
    assert content.config_values == {"NEW": "value"}


@pytest.mark.parametrize("current_readme", ["# Updated\n", None])
def test_stored_source_export_uses_current_readme(tmp_path: Path, current_readme: str | None) -> None:
    bundle = _bundle()
    bundle.readme = "# Deploy-time\n"
    source = tmp_path / "source.zip"
    dest = tmp_path / "export.zip"
    source.write_bytes(build_workspace_zip(bundle))

    copy_workspace_zip_with_readme(source, dest, current_readme)

    with zipfile.ZipFile(dest) as exported:
        assert exported.read("workflows/main.py") == bundle.python_files["workflows/main.py"].encode()
        if current_readme is None:
            assert "README.md" not in exported.namelist()
        else:
            assert exported.namelist().count("README.md") == 1
            assert exported.read("README.md") == current_readme.encode()


async def test_full_stored_source_export_overlays_readme_and_runtime(tmp_path: Path) -> None:
    bundle = _bundle()
    bundle.readme = "# Updated\n"
    bundle.config_values = {"API_KEY": "secret-value"}
    source = tmp_path / "source.zip"
    dest = tmp_path / "export.zip"
    source_bundle = _bundle()
    source_bundle.readme = "# Deploy-time\n"
    source.write_bytes(build_workspace_zip(source_bundle))

    await add_live_content_to_workspace_zip_file(source, bundle, None, dest, password="pw")

    with zipfile.ZipFile(dest) as exported:
        assert exported.namelist().count("README.md") == 1
        assert exported.read("README.md") == b"# Updated\n"
        content = decode_secrets_blob(exported.read(".bifrost/secrets.enc").decode(), password="pw")
        assert content.config_values == {"API_KEY": "secret-value"}


@pytest.mark.e2e
async def test_shareable_export_returns_stored_source_artifact(db_session, seed_user) -> None:
    sol = Solution(
        id=uuid.uuid4(),
        slug=f"stored-{uuid.uuid4().hex[:8]}",
        name="Stored Source",
        organization_id=None,
    )
    db_session.add(sol)
    await db_session.flush()
    source_bundle = _bundle()
    source_bundle.python_files["workflows/main.py"] = "def run():\n    return 'artifact'\n"
    source_zip = build_workspace_zip(source_bundle)
    await SolutionSourceArtifactStorage(sol.id).write(source_zip)

    ctx, user = await _admin(db_session, seed_user)
    response = await export_solution(sol.id, ctx, user, mode="shareable")

    assert _response_bytes(response) == source_zip


@pytest.mark.e2e
async def test_full_export_overlays_live_payload_on_stored_source(
    db_session,
    monkeypatch,
    seed_user,
) -> None:
    from src.services.solutions.capture import SolutionCaptureService

    sol = Solution(
        id=uuid.uuid4(),
        slug=f"full-{uuid.uuid4().hex[:8]}",
        name="Full Source",
        organization_id=None,
    )
    db_session.add(sol)
    await db_session.flush()
    source_bundle = _bundle()
    source_bundle.python_files["workflows/main.py"] = "def run():\n    return 'artifact'\n"
    await SolutionSourceArtifactStorage(sol.id).write(build_workspace_zip(source_bundle))

    async def _fake_bundle_for(self, *_args, **_kwargs):  # noqa: ANN001
        live_bundle = _bundle()
        live_bundle.python_files["workflows/main.py"] = "def run():\n    return 'live-db'\n"
        live_bundle.config_values = {"API_KEY": "secret-value"}
        live_bundle.table_data = {"things": [{"title": "row"}]}
        return live_bundle

    monkeypatch.setattr(SolutionCaptureService, "bundle_for", _fake_bundle_for)

    ctx, user = await _admin(db_session, seed_user, secrets=True)
    response = await export_solution(
        sol.id,
        ctx,
        user,
        mode="full",
        include_data=True,
        password="pw",
    )

    with zipfile.ZipFile(io.BytesIO(_response_bytes(response))) as z:
        assert z.read("workflows/main.py").decode() == "def run():\n    return 'artifact'\n"
        blob = z.read(".bifrost/secrets.enc").decode()
    content = decode_secrets_blob(blob, password="pw")
    assert content.config_values == {"API_KEY": "secret-value"}
    assert content.table_data == {"things": [{"title": "row"}]}


def test_export_round_trips_integration_static_choices() -> None:
    bundle = _bundle()
    bundle.connection_schemas = [{
        "integration_name": "Region Demo",
        "template": {
            "name": "Region Demo",
            "config_schema": [{
                "key": "region", "type": "string", "required": True,
                "options": ["us", "eu", "apac"],
                "option_labels": {"us": "United States", "eu": "Europe"},
            }],
            "oauth": None,
        },
        "position": 0,
    }]
    result = preview_zip(build_workspace_zip(bundle))
    assert result.connection_schemas[0]["template"]["config_schema"][0]["option_labels"]["eu"] == "Europe"
    assert result.connection_schemas[0]["template"]["config_schema"][0]["options"] == [
        "us", "eu", "apac",
    ]


def test_sdk_definition_round_trips_without_the_install_access_switch():
    bundle = _bundle()
    bundle.module_name = "docs_api"
    bundle.sdk_export_paths = {"records": "modules/api/records.py"}
    bundle.python_files["modules/api/records.py"] = (
        "from bifrost import export\n@export\nasync def upsert(rows): return len(rows)\n"
    )
    bundle.solution.allow_sdk_access = False
    archive = build_workspace_zip(bundle)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        assert b"allow_sdk_access" not in z.read("bifrost.solution.yaml")
    preview = preview_zip(archive)
    assert preview.module_name == "docs_api"
    assert preview.sdk_export_paths == bundle.sdk_export_paths
