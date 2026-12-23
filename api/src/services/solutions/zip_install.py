"""Drag-and-drop ZIP install for Solutions (success-criteria §3, Tasks 11+12).

A "zip" is a compressed Solution *workspace* — the same shape ``bifrost export``
produces: a ``bifrost.solution.yaml`` descriptor + ``.bifrost/*.yaml`` manifests
+ ``apps/`` and ``workflows/`` source. The server unzips it and runs the EXISTING
deploy pipeline (:class:`SolutionDeployer`) — it does NOT reinvent deploy.

Two phases:

* :func:`preview_zip` — unzip to a temp dir, PARSE manifests only (no build, no
  DB write, no S3). Returns what the install would create + its declared configs.
* :func:`install_zip` — unzip, resolve-or-create the install at the chosen scope,
  run the proven lock → deploy → commit → finalize_s3 section, and IN THE SAME
  LOCKED SECTION after finalize, apply any provided config VALUES. Atomic: the
  install never exists without its just-entered secrets.

The workspace parsers are the CLI collectors in ``bifrost.commands.solution`` —
imported and reused server-side (the ``bifrost`` package is on the api path; the
git-sync module already imports these collectors). Reuse, not replication.
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import tempfile
import zipfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from src.services.solutions.secrets_blob import SolutionContent

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.contracts.solutions import (
    SolutionConfigSchemaChange,
    SolutionConfigSchemaState,
    SolutionEntityDiff,
    SolutionUpgradeDiff,
)
from src.models.enums import ConfigType
from src.models.orm.solution_config_schema import SolutionConfigSchema
from src.models.orm.solutions import Solution
from src.services.solutions.deploy_authorization import BackupChanges
from src.services.solutions.deploy import (
    DeployResult,
    SolutionBundle,
    SolutionDeployer,
    solution_entity_id,
)

logger = logging.getLogger(__name__)


class GitConnectedInstallError(Exception):
    """Zip-install targeted an install whose only writer is git auto-pull.

    A git-connected install has exactly one writer (auto-pull from its repo); a
    zip install would full-replace it out of band and violate that invariant.
    Mapped to 409 by the endpoint, mirroring ``deploy_solution``'s refusal."""


class UnmetDependency(ValueError):
    """A bundle imports a ``modules.X`` that isn't present in the bundle.

    A missing module is otherwise a silent runtime ModuleNotFoundError once the
    install is live; raising here turns it into a clean pre-install refusal so
    NOTHING lands. Mapped to 422 by the endpoint, naming what's missing."""


class BadExportPassword(ValueError):
    """Wrong or missing password for a full-backup zip that carries secrets.enc.

    Mapped to 422 by the endpoint: the caller must supply the correct password
    before the import can proceed. Nothing is written on this path."""


class ContentCollision(ValueError):
    """Import would overwrite existing config values or table data.

    Raised when a full-backup zip contains values for keys that already have
    a Config row in the target org and the caller has not set replace_secrets
    (for config values) or replace_data (for table data).  Named so the caller
    can report exactly which keys collide.
    """

    def __init__(self, keys: list[str], tables: list[str] | None = None) -> None:
        self.keys = keys
        self.tables = tables or []
        parts: list[str] = []
        if keys:
            parts.append("config values: " + ", ".join(sorted(keys)))
        if self.tables:
            parts.append("table data: " + ", ".join(sorted(self.tables)))
        super().__init__(
            "Import would overwrite existing "
            + "; ".join(parts)
            + ". Re-run with replace to overwrite."
        )


class InactiveInstallExists(Exception):
    """A zip-install targeted a slug that matches an INACTIVE (uninstalled) install.

    Duplicate creation is refused while the inactive install exists — the caller
    must either reactivate the existing install (pass ``reactivate=True``) or
    hard-delete it first for a clean install.  Carries the install's id and slug
    so the endpoint can surface a structured 409 prompt to the UI/CLI.
    """

    def __init__(self, solution_id: UUID, slug: str) -> None:
        self.solution_id = solution_id
        self.slug = slug
        super().__init__(
            f"An inactive install of '{slug}' already exists (id={solution_id}). "
            "Pass reactivate=true to reactivate it, or delete the existing install first."
        )



@dataclass
class PreviewResult:
    """What a zip would create — parse-only, nothing persisted."""

    slug: str | None = None
    name: str | None = None
    scope: str | None = None
    version: str | None = None
    module_name: str | None = None
    sdk_export_paths: dict[str, str] = field(default_factory=dict)
    # Descriptor ``logo:`` path (workspace-relative); read by _build_bundle.
    logo: str | None = None
    workflows: list[dict[str, Any]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)
    apps: list[dict[str, Any]] = field(default_factory=list)
    forms: list[dict[str, Any]] = field(default_factory=list)
    agents: list[dict[str, Any]] = field(default_factory=list)
    claims: list[dict[str, Any]] = field(default_factory=list)
    config_schemas: list[dict[str, Any]] = field(default_factory=list)
    file_locations: list[str] = field(default_factory=list)
    # Solution-tier file policies read from .bifrost/file-policies.yaml. Each is a
    # ManifestFilePolicy-shaped {id, location, path, policies} dict; deploy
    # re-stamps solution_id and upserts by (solution_id, location, path).
    file_policies: list[dict[str, Any]] = field(default_factory=list)
    # Connection declarations read from .bifrost/connections.yaml (Task 14b).
    # Each: {integration_name, template, position}. Install pre-creates an empty
    # integration shell and persists a SolutionConnectionSchema row from each.
    connection_schemas: list[dict[str, Any]] = field(default_factory=list)
    # Event/schedule triggers read from .bifrost/events.yaml. Each is a
    # ManifestEventSource-shaped dict (source + schedule/webhook + subscriptions).
    events: list[dict[str, Any]] = field(default_factory=list)
    # Long-form README markdown read from the repo-root README.md (Task 6).
    readme: str | None = None
    # True when the zip contains .bifrost/secrets.enc (a full-backup export).
    # The install endpoint requires a password to decrypt it; the preview surface
    # this so the UI can prompt for the password BEFORE the install POST.
    requires_password: bool = False
    backup_changes: BackupChanges | None = None


MAX_SOLUTION_ARCHIVE_BYTES = 512 * 1024 * 1024
MAX_SOLUTION_ARCHIVE_ENTRIES = 10_000
MAX_SOLUTION_ENTRY_BYTES = 128 * 1024 * 1024
MAX_SOLUTION_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024
MAX_SOLUTION_COMPRESSION_RATIO = 100
# Backup payloads stay inside the archive and are decrypted one chunk at a time.
# These budgets do not increase the source/metadata extraction limits above.
MAX_SOLUTION_BACKUP_ARCHIVE_BYTES = 32 * 1024 * 1024 * 1024
MAX_SOLUTION_BACKUP_ENTRY_BYTES = 32 * 1024 * 1024 * 1024
MAX_SOLUTION_BACKUP_UNCOMPRESSED_BYTES = 64 * 1024 * 1024 * 1024
_PAYLOAD_PREFIX = ".bifrost/file-payloads/"
_DUPLICATE_COMPARE_CHUNK_BYTES = 64 * 1024


def _zip_members_match(
    z: zipfile.ZipFile, first: zipfile.ZipInfo, duplicate: zipfile.ZipInfo
) -> bool:
    """Compare duplicate members without buffering their full contents."""
    if first.file_size != duplicate.file_size:
        return False
    with z.open(first) as first_file, z.open(duplicate) as duplicate_file:
        while True:
            first_chunk = first_file.read(_DUPLICATE_COMPARE_CHUNK_BYTES)
            duplicate_chunk = duplicate_file.read(_DUPLICATE_COMPARE_CHUNK_BYTES)
            if first_chunk != duplicate_chunk:
                return False
            if not first_chunk:
                return True


def _validate_zip_members(z: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """Validate archive budgets and return one canonical member per path.

    Legacy exports may contain duplicate paths. They are accepted only when
    their uncompressed bytes match, so all readers observe one logical file.
    Budget checks deliberately account for every physical member before any
    duplicate bytes are read.
    """
    infos = z.infolist()
    if len(infos) > MAX_SOLUTION_ARCHIVE_ENTRIES:
        raise ValueError("Solution archive has too many entries")
    backup = any(info.filename == ".bifrost/secrets.enc" for info in infos)
    total = 0
    source_total = 0
    for info in infos:
        payload = backup and info.filename.startswith(_PAYLOAD_PREFIX)
        entry_limit = MAX_SOLUTION_BACKUP_ENTRY_BYTES if payload else MAX_SOLUTION_ENTRY_BYTES
        if info.file_size > entry_limit:
            raise ValueError(f"Solution archive entry is too large: {info.filename}")
        if info.compress_size and info.file_size / info.compress_size > MAX_SOLUTION_COMPRESSION_RATIO:
            raise ValueError(f"Solution archive compression ratio is unsafe: {info.filename}")
        total += info.file_size
        if not payload:
            source_total += info.file_size
        if (
            source_total > MAX_SOLUTION_UNCOMPRESSED_BYTES
            or total > MAX_SOLUTION_BACKUP_UNCOMPRESSED_BYTES
        ):
            raise ValueError("Solution archive expands beyond the allowed size")

    canonical: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        first = canonical.get(info.filename)
        if first is None:
            canonical[info.filename] = info
        elif not _zip_members_match(z, first, info):
            raise ValueError(f"Solution archive has a conflicting duplicate member: {info.filename}")
    return list(canonical.values())


def _validate_archive_size(z: zipfile.ZipFile, size: int) -> None:
    limit = (
        MAX_SOLUTION_BACKUP_ARCHIVE_BYTES
        if ".bifrost/secrets.enc" in z.namelist()
        else MAX_SOLUTION_ARCHIVE_BYTES
    )
    if size > limit:
        raise ValueError("Solution archive exceeds the compressed upload limit")


def _extract_workspace(z: zipfile.ZipFile, dest: str) -> None:
    """Validate every member, then extract source/metadata without payload copies."""
    members = _validate_zip_members(z)
    dest_real = os.path.realpath(dest)
    for member in z.namelist():
        target = os.path.realpath(os.path.join(dest, member))
        if not (target == dest_real or target.startswith(dest_real + os.sep)):
            raise ValueError(f"unsafe path in zip: {member}")
    for info in members:
        if not info.filename.startswith(_PAYLOAD_PREFIX):
            z.extract(info, dest)


async def _validate_payload_integrity(z: zipfile.ZipFile) -> None:
    """Check skipped members' ZIP checksums before installation can write.

    Read bounded chunks without extracting another encrypted copy. Yield between
    chunks so the install job remains cancellable while scanning a large backup.
    """
    for info in z.infolist():
        if info.filename.startswith(_PAYLOAD_PREFIX):
            with z.open(info) as source:
                while source.read(8 * 1024 * 1024):
                    await asyncio.sleep(0)


def _safe_extract(data: bytes, dest: str) -> None:
    """Extract bounded workspace content; runtime payloads remain in the ZIP."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        _validate_archive_size(z, len(data))
        _extract_workspace(z, dest)


def _safe_extract_path(zip_path: Path, dest: str) -> None:
    """Extract bounded workspace content from a disk-backed archive."""
    if zip_path.stat().st_size > MAX_SOLUTION_BACKUP_ARCHIVE_BYTES:
        raise ValueError("Solution archive exceeds the compressed upload limit")
    with zipfile.ZipFile(zip_path) as z:
        _validate_archive_size(z, zip_path.stat().st_size)
        _extract_workspace(z, dest)


def _parse_workspace(
    workspace: Path, *, validate_python: bool = True, include_workflow_source: bool = True
) -> PreviewResult:
    """Parse a Solution workspace dir into a :class:`PreviewResult` (no DB/S3)."""
    # Imported lazily so a malformed/zip-slip zip fails before any CLI import.
    from bifrost.commands.solution import (
        _collect_agents,
        _collect_apps,
        _collect_claims,
        _collect_config_schemas,
        _collect_connection_schemas,
        _collect_events,
        _collect_file_locations,
        _collect_file_policies,
        _collect_forms,
        _collect_python_files,
        _collect_tables,
        _collect_workflows,
    )
    from bifrost.solution_definition import read_solution_definition

    slug: str | None = None
    name: str | None = None
    # The descriptor carries no install scope anymore — install kind is the
    # installer's deploy-time choice (organization_id), not a descriptor field.
    # Kept as a None preview field for response-shape stability.
    scope: str | None = None
    version: str | None = None
    module_name: str | None = None
    sdk_export_paths: dict[str, str] = {}
    logo: str | None = None
    definition = read_solution_definition(workspace)
    if validate_python:
        # Explicit previews also validate helpers outside the workflow manifest.
        _collect_python_files(workspace, definition=definition)
    if definition.descriptor is not None:
        descriptor = definition.descriptor
        slug, name = descriptor.slug, descriptor.name
        version = descriptor.version
        module_name = descriptor.module_name
        sdk_export_paths = dict(descriptor.exports)
        logo = descriptor.logo

    _ws = os.path.realpath(workspace)
    _secrets = os.path.realpath(os.path.join(_ws, ".bifrost", "secrets.enc"))
    requires_password = _secrets.startswith(_ws + os.sep) and os.path.exists(_secrets)

    return PreviewResult(
        slug=slug,
        name=name,
        scope=scope,
        version=version,
        module_name=module_name,
        sdk_export_paths=sdk_export_paths,
        logo=logo,
        workflows=_collect_workflows(
            workspace, definition=definition, include_source=include_workflow_source,
        ),
        tables=_collect_tables(workspace, definition=definition),
        apps=_collect_apps(workspace, definition=definition),
        forms=_collect_forms(workspace, definition=definition),
        agents=_collect_agents(workspace, definition=definition),
        claims=_collect_claims(workspace, definition=definition),
        config_schemas=_collect_config_schemas(workspace, definition=definition),
        file_locations=_collect_file_locations(workspace, definition=definition),
        file_policies=_collect_file_policies(workspace, definition=definition),
        connection_schemas=_collect_connection_schemas(workspace, definition=definition),
        events=_collect_events(workspace, definition=definition),
        readme=_read_readme(workspace),
        requires_password=requires_password,
    )


def _read_readme(workspace: Path) -> str | None:
    """Read the repo-root ``README.md`` as UTF-8 markdown, or None if absent."""
    root = os.path.realpath(workspace)
    target = os.path.realpath(os.path.join(root, "README.md"))
    if not target.startswith(root + os.sep):
        return None
    path = Path(target)
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8")


def preview_zip(data: bytes) -> PreviewResult:
    """Parse a Solution workspace zip — no DB write, no S3, no build.

    Raises ``ValueError`` on a zip-slip member, ``zipfile.BadZipFile`` on
    non-zip bytes (the endpoint maps both to 422).
    """
    with tempfile.TemporaryDirectory(prefix="bifrost-zip-preview-") as tmp:
        _safe_extract(data, tmp)
        return _parse_workspace(Path(tmp))


def preview_zip_path(zip_path: Path, *, enqueue: bool = False) -> PreviewResult:
    """Read a zip preview. Enqueueing defers Python validation to the job."""
    with tempfile.TemporaryDirectory(prefix="bifrost-zip-preview-") as tmp:
        _safe_extract_path(zip_path, tmp)
        return _parse_workspace(
            Path(tmp), validate_python=not enqueue, include_workflow_source=not enqueue,
        )


@dataclass(frozen=True)
class _AppEntriesDefinition:
    """Minimal definition shape consumed by the shared App source collector."""

    apps: list[dict[str, Any]]

    def entries(self, section: str) -> list[dict[str, Any]]:
        if section != "apps":
            raise ValueError(f"App-only definition cannot provide {section}")
        return self.apps


def extract_solution_app_sources_from_zip_path(
    zip_path: Path,
    *,
    matches: Callable[[dict[str, Any]], bool],
) -> list[dict[str, Any]]:
    """Extract only matching App sources without parsing sibling entities.

    The full preview/install path intentionally parses every Solution manifest.
    SDK-only App rebuilds instead retain the same archive and App-source safety
    gates while reading only the canonical ``apps.yaml`` section.
    """
    from bifrost.commands.solution import _collect_apps
    from bifrost.solution_definition import read_solution_apps

    with tempfile.TemporaryDirectory(prefix="bifrost-app-source-") as tmp:
        workspace = Path(tmp)
        _safe_extract_path(zip_path, tmp)
        apps = [app for app in read_solution_apps(workspace) if matches(app)]
        return _collect_apps(workspace, definition=_AppEntriesDefinition(apps))


# Preview entity types ↔ SolutionUpgradeDiff sections (same attribute names).
_DIFF_ENTITY_TYPES = ("workflows", "tables", "forms", "agents", "claims", "apps")


def compute_upgrade_diff(
    preview: PreviewResult,
    *,
    install_id: UUID,
    installed: Mapping[str, Sequence[tuple[UUID, str]]],
    installed_config_schemas: Sequence[tuple[str, str, bool]],
) -> SolutionUpgradeDiff:
    """Diff a parsed zip against an existing install's solution-owned rows.

    Pure function (no DB/S3) so it is unit-testable. Identity matching mirrors
    what deploy will actually do — the deployer rewrites every manifest id to
    ``uuid5(install_id, manifest_id)`` (:func:`solution_entity_id`), so:

    * manifest entry whose remapped id exists on the install → kept (unlisted)
    * manifest entry whose remapped id is absent → ``added``
    * install row whose id matches no remapped manifest id → ``removed``

    Reported by display name, falling back to the id. ``installed`` maps entity
    type (``workflows``/``tables``/``forms``/``agents``/``apps``) to the
    install's current ``(id, name)`` rows; ``installed_config_schemas`` is the
    install's ``(key, type, required)`` declarations, compared by key.
    """
    diff = SolutionUpgradeDiff()
    for etype in _DIFF_ENTITY_TYPES:
        entries: list[dict[str, Any]] = getattr(preview, etype)
        rows = installed.get(etype, ())
        remapped_names: dict[UUID, str] = {}
        for entry in entries:
            manifest_id = UUID(str(entry["id"]))
            name = str(entry.get("name") or entry["id"])
            remapped_names[solution_entity_id(install_id, manifest_id)] = name
        row_ids = {row_id for row_id, _ in rows}
        section: SolutionEntityDiff = getattr(diff, etype)
        section.added = [
            name for rid, name in remapped_names.items() if rid not in row_ids
        ]
        section.removed = [
            name or str(row_id)
            for row_id, name in rows
            if row_id not in remapped_names
        ]

    bundle_decls = {
        str(entry["key"]): SolutionConfigSchemaState(
            type=str(entry.get("type") or "string"),
            required=bool(entry.get("required", False)),
        )
        for entry in preview.config_schemas
    }
    installed_decls = {
        key: SolutionConfigSchemaState(type=type_, required=required)
        for key, type_, required in installed_config_schemas
    }
    cfg = diff.config_schemas
    cfg.added = [k for k in bundle_decls if k not in installed_decls]
    cfg.removed = [k for k in installed_decls if k not in bundle_decls]
    cfg.changed = [
        SolutionConfigSchemaChange(key=k, from_=installed_decls[k], to=bundle_decls[k])
        for k in bundle_decls
        if k in installed_decls and bundle_decls[k] != installed_decls[k]
    ]
    return diff


def _build_bundle(
    solution: Solution, preview: PreviewResult, workspace: Path, python_files: dict[str, str]
) -> SolutionBundle:
    """Build the bundle from manifest metadata and collected Python source."""
    import base64

    from bifrost.commands.solution import _LOGO_CONTENT_TYPES

    logo_b64: str | None = None
    logo_content_type: str | None = None
    if preview.logo:
        logo_file = workspace / preview.logo
        if not logo_file.is_file():
            raise ValueError(f"solution logo file not found in zip: {preview.logo}")
        logo_b64 = base64.b64encode(logo_file.read_bytes()).decode("ascii")
        logo_content_type = _LOGO_CONTENT_TYPES.get(logo_file.suffix.lower())

    return SolutionBundle(
        solution=solution,
        python_files=python_files,
        workflows=preview.workflows,
        tables=preview.tables,
        apps=preview.apps,
        forms=preview.forms,
        agents=preview.agents,
        claims=preview.claims,
        config_schemas=preview.config_schemas,
        file_locations=preview.file_locations,
        file_policies=preview.file_policies,
        connection_schemas=preview.connection_schemas,
        events=preview.events,
        version=preview.version,
        module_name=preview.module_name,
        sdk_export_paths=dict(preview.sdk_export_paths),
        logo_b64=logo_b64,
        logo_content_type=logo_content_type,
        readme=preview.readme,
    )


async def find_install(
    db: AsyncSession, *, slug: str, organization_id: UUID | None
) -> Solution | None:
    """Find the install for ``(slug, organization_id)`` — the EXACT match rule
    ``_resolve_or_create_solution`` uses (each org's install of a slug is
    independent, criterion 9; ``None`` org == global NULL scope). Read-only."""
    if organization_id is not None:
        q = select(Solution).where(
            Solution.slug == slug, Solution.organization_id == organization_id
        )
    else:
        q = select(Solution).where(
            Solution.slug == slug, Solution.organization_id.is_(None)
        )
    return (await db.execute(q)).scalars().first()


async def _resolve_or_create_solution(
    db: AsyncSession,
    *,
    slug: str,
    name: str,
    organization_id: UUID | None,
    reactivate: bool = False,
    allow_sdk_access: bool = True,
) -> Solution:
    """Find the install for ``(slug, organization_id)`` or create a fresh one.

    Exact-match resolve-or-create (a simplification of the CLI's
    ``_resolve_target_install``, which also guards cross-org ambiguity): each
    org's install of a slug is independent (criterion 9), so we match within the
    requested scope only and create when none exists.

    Inactive-install guard: when an INACTIVE install is found and ``reactivate``
    is False, raises ``InactiveInstallExists`` so the caller can surface a 409
    prompt.  When ``reactivate`` is True, the existing install is flipped back to
    ``"active"`` and returned — the normal deploy will upsert entities atop the
    retained frozen rows (non-destructive; no new install row is created).
    """
    existing = await find_install(db, slug=slug, organization_id=organization_id)
    if existing is not None:
        if existing.status == "inactive":
            if not reactivate:
                raise InactiveInstallExists(existing.id, existing.slug)
            # Reactivate: flip status back to active and let the deploy proceed.
            existing.status = "active"
            await db.flush()
        return existing

    row = Solution(
        slug=slug,
        name=name,
        organization_id=organization_id,
        allow_sdk_access=allow_sdk_access,
    )
    db.add(row)
    await db.flush()
    return row


async def install_zip(
    db: AsyncSession,
    data: bytes,
    *,
    organization_id: UUID | None,
    config_values: dict[str, Any],
    deployer_email: str,
    force: bool = False,
    password: str | None = None,
    replace_secrets: bool = False,
    replace_data: bool = False,
    reactivate: bool = False,
    allow_sdk_access: bool = True,
) -> Solution:
    """Atomically install a Solution zip: deploy the bundle, then apply config
    VALUES — all under the per-install write lock.

    Mirrors the proven ``deploy_solution`` shape: lock → deploy → commit →
    finalize_s3 (S3 only after the DB is durable; still inside the lock). The
    provided config values are written AFTER finalize but BEFORE the lock is
    released, so the install never exists without its just-entered secrets.

    Full-backup zips carry a ``.bifrost/secrets.enc`` blob.  Decryption and
    collision checking happen INSIDE the write lock, BEFORE deploy, so a bad
    password or collision refuses the import atomically — nothing lands.

    Raises:
        BadExportPassword: wrong/missing password for a secrets blob.
        ContentCollision: blob values collide with existing Config rows and the
            replace flag is not set.  Caller maps this to 409.
    Re-raises the deploy exceptions for the endpoint to map.
    """
    with (
        tempfile.TemporaryDirectory(prefix="bifrost-zip-install-") as tmp,
        zipfile.ZipFile(io.BytesIO(data)) as payload_archive,
    ):
        _validate_archive_size(payload_archive, len(data))
        _extract_workspace(payload_archive, tmp)
        await _validate_payload_integrity(payload_archive)
        return await _install_workspace(
            db,
            Path(tmp),
            organization_id=organization_id,
            config_values=config_values,
            deployer_email=deployer_email,
            force=force,
            password=password,
            replace_secrets=replace_secrets,
            replace_data=replace_data,
            reactivate=reactivate,
            allow_sdk_access=allow_sdk_access,
            payload_archive=payload_archive,
        )


async def install_zip_path(
    db: AsyncSession,
    zip_path: Path,
    *,
    organization_id: UUID | None,
    config_values: dict[str, Any],
    deployer_email: str,
    force: bool = False,
    password: str | None = None,
    replace_secrets: bool = False,
    replace_data: bool = False,
    reactivate: bool = False,
    allow_sdk_access: bool = True,
) -> Solution:
    """Install a Solution zip from disk without buffering the upload."""
    with (
        tempfile.TemporaryDirectory(prefix="bifrost-zip-install-") as tmp,
        zipfile.ZipFile(zip_path) as payload_archive,
    ):
        _validate_archive_size(payload_archive, zip_path.stat().st_size)
        _extract_workspace(payload_archive, tmp)
        await _validate_payload_integrity(payload_archive)
        return await _install_workspace(
            db,
            Path(tmp),
            organization_id=organization_id,
            config_values=config_values,
            deployer_email=deployer_email,
            force=force,
            password=password,
            replace_secrets=replace_secrets,
            replace_data=replace_data,
            reactivate=reactivate,
            allow_sdk_access=allow_sdk_access,
            payload_archive=payload_archive,
        )


def validate_install_zip(zip_path: Path, *, password: str | None) -> PreviewResult:
    """Fail-fast, synchronous validation of an install zip BEFORE enqueue.

    Runs the caller-input checks that must return a 4xx on the request itself —
    NOT as a failed background job. Raises before any job row exists:

    * ``ValueError`` / ``zipfile.BadZipFile`` — source/metadata is corrupt, zip-slips,
      or is not a Solution workspace (missing ``bifrost.solution.yaml`` slug/name).
    * ``BadExportPassword`` — the zip carries a ``.bifrost/secrets.enc`` blob and
      the password is missing or wrong. We decrypt-check here so a wrong password
      is a synchronous 422, mirroring the deploy endpoint's synchronous
      ``preview_zip_path`` guard. The install job decrypts again inside the write
      lock (idempotent) to apply the content.

    Returns the parsed :class:`PreviewResult` so the endpoint can run further
    synchronous conflict checks (e.g. the inactive-install 409 prompt needs the
    slug) without re-extracting the zip.

    Encrypted payload checksums are scanned in the install job before any writes,
    rather than reading the entire backup during request-time validation.
    The heavier build-time gates (unmet dependencies, content collisions,
    downgrade, git-connected) intentionally stay in the job — they require the
    built bundle / lock-held DB state and surface as a failed job, exactly as the
    deploy job surfaces its equivalents.
    """
    with tempfile.TemporaryDirectory(prefix="bifrost-zip-validate-") as tmp:
        _safe_extract_path(zip_path, tmp)
        workspace = Path(tmp)
        preview = _parse_workspace(
            workspace, validate_python=False, include_workflow_source=False,
        )
        if not preview.slug or not preview.name:
            raise ValueError(
                "zip is not a Solution workspace (missing bifrost.solution.yaml slug/name)"
            )
        secrets_path = workspace / ".bifrost" / "secrets.enc"
        if secrets_path.exists():
            if not password:
                raise BadExportPassword(
                    "this bundle carries secrets — a password is required"
                )
            from cryptography.fernet import InvalidToken

            from src.services.solutions.secrets_blob import decode_secrets_blob

            try:
                content = decode_secrets_blob(secrets_path.read_text(), password=password)
                preview.backup_changes = BackupChanges(
                    config=bool(content.config_values), tables=bool(content.table_data),
                    files=bool(content.solution_files),
                )
            except InvalidToken as exc:
                raise BadExportPassword("wrong password for this bundle") from exc
        return preview


async def _install_workspace(
    db: AsyncSession,
    workspace: Path,
    *,
    organization_id: UUID | None,
    config_values: dict[str, Any],
    deployer_email: str,
    force: bool,
    password: str | None,
    replace_secrets: bool,
    replace_data: bool,
    reactivate: bool,
    allow_sdk_access: bool,
    payload_archive: zipfile.ZipFile | None = None,
) -> Solution:
    from bifrost.commands.solution import _collect_python_files
    from src.services.solutions.write_lock import solution_write_lock

    preview = _parse_workspace(workspace, validate_python=False)
    if not preview.slug or not preview.name:
        raise ValueError(
            "zip is not a Solution workspace (missing bifrost.solution.yaml slug/name)"
        )

    from src.services.solutions.deploy_authorization import (
        deploy_job_caller,
        require_solution_permissions,
    )

    caller = await deploy_job_caller(db)
    if caller is not None:
        await require_solution_permissions(
            db, caller, preview,
            organization_id=organization_id,
            existing=await find_install(db, slug=preview.slug, organization_id=organization_id),
            writes_config=bool(config_values),
            restores_backup=preview.requires_password,
        )

    # Validate once before an install can create or reactivate a Solution row.
    python_files = _collect_python_files(workspace)
    solution = await _resolve_or_create_solution(
        db,
        slug=preview.slug,
        name=preview.name,
        organization_id=organization_id,
        reactivate=reactivate,
        allow_sdk_access=allow_sdk_access,
    )

    # One-writer invariant: a git-connected install is written ONLY by
    # auto-pull (sync). Refuse a zip install into it, exactly as
    # deploy_solution refuses a manual deploy — otherwise the zip would
    # full-replace the connected install out of band.
    if solution.git_connected:
        raise GitConnectedInstallError(
            "This install is git-connected; zip install is disabled "
            "(auto-pull is the only writer)."
        )

    # Build the bundle while the temp dir still exists (it reads Python +
    # app source fully into memory, so finalize_s3 is safe after teardown).
    bundle = _build_bundle(solution, preview, workspace, python_files)

    # Module-closure gate: every ``modules.X`` import in the bundle must
    # resolve to a file in the bundle. Run BEFORE the write lock / any DB or
    # S3 write, so an unmet dependency refuses the install atomically —
    # nothing lands (mirrors the wrong-password discipline). Otherwise a
    # missing module is a silent runtime ModuleNotFoundError post-install.
    from src.services.solutions.dependency_walker import check_install_needs

    needs = check_install_needs(
        bundle.python_files,
        allow_outbound_access=bool(solution.allow_outbound_access),
    )
    if needs:
        items = ", ".join(
            f"{n.ref} ({n.detail})" if n.detail else n.ref for n in needs
        )
        raise UnmetDependency(f"Solution has unmet dependencies: {items}")

    async with solution_write_lock(solution.id):
        # Decrypt + collision-check BEFORE deploy so a bad password or
        # collision refuses the entire import atomically — nothing lands.
        content = None
        secrets_path = workspace / ".bifrost" / "secrets.enc"
        if secrets_path.exists():
            if not password:
                raise BadExportPassword(
                    "this bundle carries secrets — a password is required"
                )
            from cryptography.fernet import InvalidToken

            from src.services.solutions.secrets_blob import decode_secrets_blob

            try:
                content = decode_secrets_blob(
                    secrets_path.read_text(), password=password
                )
            except InvalidToken as exc:
                raise BadExportPassword(
                    "wrong password for this bundle"
                ) from exc

            if caller is not None:
                await require_solution_permissions(
                    db, caller, bundle, organization_id=organization_id, existing=solution,
                    restores_backup=True,
                    backup_changes=BackupChanges(
                        config=bool(content.config_values), tables=bool(content.table_data),
                        files=bool(content.solution_files),
                    ),
                )

            # Reject malformed new-format row IDs before deploy can mutate the
            # target install. _apply_content repeats this for direct callers.
            _validate_table_document_ids(
                content.table_data, content.table_document_ids
            )
            await _assert_no_unforced_collisions(
                db,
                solution=solution,
                content=content,
                replace_secrets=replace_secrets,
                replace_data=replace_data,
            )

        deployer = SolutionDeployer(db)
        result = await deployer._deploy_validated_bundle(bundle, force=force)
        await db.commit()
        # S3 only after the DB is durable; still inside the lock so finalize
        # can't race another writer.
        await result.notify_policy_changes()
        await result.finalize_s3()
        await db.commit()  # source search index rows written by finalize

        # STILL INSIDE THE LOCK, after finalize: apply provided config
        # values atomically with the deploy. A missing required value does
        # NOT block (warn-not-block) — we only set what was provided.
        if config_values:
            await _apply_config_values(
                db,
                solution=solution,
                config_values=config_values,
                deployer_email=deployer_email,
            )
            await db.commit()

        # Apply the decrypted content from the secrets blob (config values
        # only — table data apply is Phase 4).
        if content is not None:
            await _apply_content(
                db,
                solution=solution,
                content=content,
                workspace=workspace,
                password=password,
                replace_secrets=replace_secrets,
                replace_data=replace_data,
                deployer_email=deployer_email,
                payload_archive=payload_archive,
            )
            await db.commit()

        # If this install applied ANY config values (form-supplied or from the
        # decrypted blob), invalidate the Redis config cache for the install's
        # org scope. set_config writes the DB row but does NOT touch the cache
        # (invalidation lives in the config router / delete_solution / deploy's
        # reattach), so without this merged_for_sdk keeps serving the OLD cached
        # value (for a SECRET, the old ciphertext) until TTL — workflows would
        # run against stale config right after a "successful" install. Mirrors
        # delete_solution's invalidation (routers/solutions.py).
        applied_config = bool(config_values) or (
            content is not None and bool(content.config_values)
        )
        if applied_config:
            from src.core.cache import invalidate_all_config

            await invalidate_all_config(
                str(solution.organization_id)
                if solution.organization_id is not None
                else None
            )

        # Recompute and persist setup_complete after every install so the
        # column reflects whether all required configs have values — even
        # when no config_values were provided (empty install of a solution
        # with required declarations must be marked incomplete).
        from src.services.solutions.setup_status import compute_setup_status

        status_now = await compute_setup_status(db, solution)
        solution.setup_complete = status_now.setup_complete
        await db.commit()

    await db.refresh(solution)
    return solution


async def deploy_zip_to_solution(
    db: AsyncSession,
    solution: Solution,
    data: bytes,
    *,
    force: bool = False,
) -> DeployResult:
    """Deploy an existing install from a workspace zip.

    This is the deploy half of ``install_zip`` without install resolution,
    config-value application, commits, or S3 finalize. Callers own the write
    lock, transaction commit, and ``DeployResult.finalize_s3()`` timing.
    """
    with tempfile.TemporaryDirectory(prefix="bifrost-zip-deploy-") as tmp:
        _safe_extract(data, tmp)
        return await _deploy_workspace_to_solution(
            db,
            solution,
            Path(tmp),
            force=force,
        )


async def deploy_zip_to_solution_path(
    db: AsyncSession,
    solution: Solution,
    zip_path: Path,
    *,
    force: bool = False,
) -> DeployResult:
    """Deploy an existing install from a workspace zip on disk."""
    with tempfile.TemporaryDirectory(prefix="bifrost-zip-deploy-") as tmp:
        _safe_extract_path(zip_path, tmp)
        return await _deploy_workspace_to_solution(
            db,
            solution,
            Path(tmp),
            force=force,
        )


async def _deploy_workspace_to_solution(
    db: AsyncSession,
    solution: Solution,
    workspace: Path,
    *,
    force: bool,
) -> DeployResult:
    from bifrost.commands.solution import _read_python_files

    preview = _parse_workspace(workspace, validate_python=False)
    if not preview.slug or not preview.name:
        raise ValueError(
            "zip is not a Solution workspace (missing bifrost.solution.yaml slug/name)"
        )
    bundle = _build_bundle(solution, preview, workspace, _read_python_files(workspace))

    from src.services.solutions.dependency_walker import check_install_needs

    needs = check_install_needs(
        bundle.python_files,
        allow_outbound_access=bool(solution.allow_outbound_access),
    )
    if needs:
        items = ", ".join(
            f"{n.ref} ({n.detail})" if n.detail else n.ref for n in needs
        )
        raise UnmetDependency(f"Solution has unmet dependencies: {items}")

    return await SolutionDeployer(db).deploy(bundle, force=force)


async def _assert_no_unforced_collisions(
    db: AsyncSession,
    *,
    solution: Solution,
    content: SolutionContent,
    replace_secrets: bool,
    replace_data: bool,
) -> None:
    """Pure collision check — no writes.

    For config values: a key that ALREADY has a Config row in the solution's
    org scope is a collision.  If any collide and replace_secrets is False,
    raise ContentCollision naming all of them so the caller can report them.

    For table data: a table that ALREADY has Document rows in the target org
    is a collision.  Checked BEFORE deploy so a first-install (tables don't
    exist yet) is always clear.  On re-install the tables exist with rows →
    collision.  If any collide and replace_data is False, raise ContentCollision
    naming all colliding table names.
    """
    from src.models.orm.config import Config
    from src.models.orm.tables import Document, Table

    colliding_keys: list[str] = []

    if content.config_values and not replace_secrets:
        org_pred = (
            Config.organization_id == solution.organization_id
            if solution.organization_id is not None
            else Config.organization_id.is_(None)
        )
        existing_q = (
            select(Config.key)
            .where(org_pred)
            .where(Config.key.in_(content.config_values.keys()))
            # Solution config VALUES live in the integration_id IS NULL partition
            # (the same space set_config writes to). An integration-owned Config
            # row sharing this key is a DIFFERENT row that never collides — so
            # restrict the check to the NULL partition or we 409 a valid import.
            .where(Config.integration_id.is_(None))
        )
        existing_keys = set((await db.execute(existing_q)).scalars().all())
        colliding_keys = [k for k in content.config_values if k in existing_keys]

    colliding_tables: list[str] = []

    if content.table_data and not replace_data:
        # For each table name in the blob, find the Table row that DEPLOY will end
        # up owning, then check whether it already has Document rows.
        org_pred_tbl = (
            Table.organization_id == solution.organization_id
            if solution.organization_id is not None
            else Table.organization_id.is_(None)
        )
        for table_name in content.table_data:
            tbl_q = select(Table.id).where(
                Table.name == table_name,
                Table.solution_id == solution.id,
                org_pred_tbl,
            )
            tbl_id = (await db.execute(tbl_q)).scalar_one_or_none()

            if tbl_id is None:
                # Neither owned nor reattachable (first install) — no collision.
                continue
            # Check if any Document rows exist for this table.
            has_rows_q = select(Document.id).where(Document.table_id == tbl_id).limit(1)
            has_rows = (await db.execute(has_rows_q)).scalar_one_or_none()
            if has_rows is not None:
                colliding_tables.append(table_name)

    if colliding_keys or colliding_tables:
        raise ContentCollision(keys=colliding_keys, tables=colliding_tables)


async def _apply_content(
    db: AsyncSession,
    *,
    solution: Solution,
    content: SolutionContent,
    workspace: Path,
    password: str | None,
    replace_secrets: bool,
    replace_data: bool,
    deployer_email: str,
    payload_archive: zipfile.ZipFile | None = None,
) -> None:
    """Apply decrypted content (config values + table rows) from a full-backup zip.

    Config values arrive as DECRYPTED plaintext from the blob; _apply_config_values
    will re-encrypt secrets at rest when the declaration type is SECRET.

    Collision contract: _assert_no_unforced_collisions already ran and passed.
    With replace_secrets=True, existing values are overwritten (set_config upserts).
    With replace_secrets=False, only empty slots are filled — but that check
    already passed in _assert_no_unforced_collisions, so all keys are safe.

    Table data: per-table WHOLESALE replace.
    - If the table is empty, rows are inserted silently.
    - If the table has rows and replace_data=True (collision check already
      passed), existing rows are DELETED then the blob rows are inserted fresh.
    - Tables that aren't in content.table_data are untouched.
    This runs AFTER deploy so the tables exist (deploy created/upserted them).
    """
    _validate_table_document_ids(content.table_data, content.table_document_ids)

    if content.config_values:
        # All values in content.config_values are either new (no existing row)
        # or allowed to overwrite (replace_secrets=True).  _apply_config_values
        # upserts unconditionally, which is correct for both cases.
        await _apply_config_values(
            db,
            solution=solution,
            config_values=dict(content.config_values),
            deployer_email=deployer_email,
        )

    if content.table_data:
        await _apply_table_data(
            db,
            solution=solution,
            table_data=content.table_data,
            table_document_ids=content.table_document_ids,
            replace_data=replace_data,
            deployer_email=deployer_email,
        )

    if content.solution_files:
        await _apply_solution_files(
            db,
            solution=solution,
            solution_files=content.solution_files,
            workspace=workspace,
            password=password,
            payload_archive=payload_archive,
        )


async def _apply_solution_files(
    db: AsyncSession,
    *,
    solution: Solution,
    solution_files: list[Any],
    workspace: Path,
    password: str | None,
    payload_archive: zipfile.ZipFile | None = None,
) -> None:
    """Restore solution-owned file sidecars from the decrypted secrets blob.

    New exports carry encrypted payload member refs. Legacy exports may still
    carry ``content_b64`` in the JSON blob; keep that import path for old zips.
    Files are written in ``replace`` mode so a reinstall refreshes the bytes.
    """
    import base64 as _b64
    import hashlib
    from collections.abc import AsyncIterator

    from src.services.solution_files import (
        write_solution_file,
        write_solution_file_from_chunks,
    )
    from src.services.solutions.file_payloads import (
        iter_encrypted_payload_file,
        iter_encrypted_payload_stream,
    )

    def _safe_payload_path(raw: str) -> Path:
        root = os.path.realpath(workspace)
        target = os.path.realpath(workspace / raw)
        if not (target == root or target.startswith(root + os.sep)):
            raise ValueError(f"unsafe solution file payload path: {raw}")
        path = Path(target)
        if not path.is_file():
            raise FileNotFoundError(f"solution file payload not found: {raw}")
        return path

    async def _validated_chunks(
        chunks: AsyncIterator[bytes],
        *,
        expected_sha256: str | None,
        expected_size: int | None,
    ) -> AsyncIterator[bytes]:
        digest = hashlib.sha256()
        total = 0
        async for chunk in chunks:
            digest.update(chunk)
            total += len(chunk)
            yield chunk
        if expected_sha256 and digest.hexdigest() != expected_sha256:
            raise ValueError("solution file payload sha256 mismatch")
        if expected_size is not None and total != expected_size:
            raise ValueError("solution file payload size mismatch")

    for sf in solution_files:
        location = sf["location"]
        path = sf["path"]
        payload = sf.get("payload")
        if payload:
            if not password:
                raise BadExportPassword(
                    "this bundle carries file payloads — a password is required"
                )
            if payload_archive is not None:
                member = PurePosixPath(payload)
                if (
                    not payload.startswith(_PAYLOAD_PREFIX)
                    or member.is_absolute()
                    or ".." in member.parts
                    or str(member) != payload
                    or "\\" in payload
                ):
                    raise ValueError(f"unsafe solution file payload path: {payload}")

                async def archive_chunks(member_name: str) -> AsyncIterator[bytes]:
                    try:
                        source = payload_archive.open(member_name)
                    except KeyError as exc:
                        raise FileNotFoundError(
                            f"solution file payload not found: {member_name}"
                        ) from exc
                    with source:
                        async for chunk in iter_encrypted_payload_stream(source, password=password):
                            yield chunk

                chunks = archive_chunks(payload)
            else:
                chunks = iter_encrypted_payload_file(
                    _safe_payload_path(payload), password=password,
                )
            await write_solution_file_from_chunks(
                db,
                solution.id,
                location,
                path,
                _validated_chunks(
                    chunks,
                    expected_sha256=sf.get("sha256"),
                    expected_size=sf.get("size"),
                ),
                mode="replace",
            )
            continue

        b64 = sf.get("content_b64")
        if b64:
            content_bytes = _b64.b64decode(b64)
            await write_solution_file(
                db, solution.id, location, path, content_bytes, mode="replace"
            )


async def _apply_table_data(
    db: AsyncSession,
    *,
    solution: Solution,
    table_data: dict[str, list[dict]],
    table_document_ids: dict[str, list[str]],
    replace_data: bool,
    deployer_email: str,
) -> None:
    """Write table rows from the decrypted blob.

    This runs AFTER deploy, so solution-owned tables exist.  For each table
    name in ``table_data``:
    1. Find the just-deployed Table row (by name + solution_id).
    2. If replace_data, DELETE all existing Document rows for that table first.
    3. Insert the blob rows using DocumentRepository.insert(). New backups pass
       a validated parallel document-ID list; older backups omit it and retain
       the legacy fresh-ID behavior.

    Tables in the solution that are NOT in table_data are untouched.
    """
    from sqlalchemy import delete as sa_delete

    from src.models.orm.tables import Document, Table
    from shared.table_documents import DocumentRepository

    org_pred = (
        Table.organization_id == solution.organization_id
        if solution.organization_id is not None
        else Table.organization_id.is_(None)
    )

    for table_name, rows in table_data.items():
        # Look up the solution-owned Table row by name.
        tbl_q = select(Table).where(
            Table.name == table_name,
            Table.solution_id == solution.id,
            org_pred,
        )
        tbl = (await db.execute(tbl_q)).scalar_one_or_none()
        if tbl is None:
            logger.warning(
                "_apply_table_data: table %r not found in solution %s after deploy; skipping",
                table_name,
                solution.id,
            )
            continue

        if replace_data:
            # Wholesale clear: delete all existing rows before inserting.
            await db.execute(sa_delete(Document).where(Document.table_id == tbl.id))

        # IDs are absent only for legacy exports. Alignment and duplicates were
        # validated before any target table was cleared.
        document_ids = table_document_ids.get(table_name)
        repo = DocumentRepository(db, tbl)
        for index, row_data in enumerate(rows):
            await repo.insert(
                data=row_data,
                created_by=deployer_email,
                doc_id=document_ids[index] if document_ids is not None else None,
            )


def _validate_table_document_ids(
    table_data: dict[str, list[dict]],
    table_document_ids: dict[str, list[str]],
) -> None:
    """Validate new full-backup IDs before a replacement can delete rows.

    An absent map identifies a legacy archive and preserves its fresh-ID
    restore behavior. New maps must cover precisely the same tables and every
    list must align positionally with its row data.
    """
    if not table_document_ids:
        return
    if set(table_document_ids) != set(table_data):
        raise ValueError("table_document_ids keys must align with table_data")
    for table_name, rows in table_data.items():
        document_ids = table_document_ids[table_name]
        if not isinstance(document_ids, list) or len(document_ids) != len(rows):
            raise ValueError(
                f"table_document_ids alignment failed for table {table_name!r}"
            )
        if any(not isinstance(document_id, str) or not document_id for document_id in document_ids):
            raise ValueError(f"table_document_ids contains an invalid ID for table {table_name!r}")
        if len(set(document_ids)) != len(document_ids):
            raise ValueError(f"table_document_ids contains duplicate IDs for table {table_name!r}")


async def _apply_config_values(
    db: AsyncSession,
    *,
    solution: Solution,
    config_values: dict[str, Any],
    deployer_email: str,
) -> None:
    """Set instance Config values for ``solution``'s scope, typed from the just-
    deployed config DECLARATIONS (so a ``secret`` declaration is encrypted)."""
    from src.models.contracts.config import SetConfigRequest
    from src.repositories.config import ConfigRepository

    # Declaration type per key → the right ConfigType (secret → encrypted).
    decls = (
        await db.execute(
            select(SolutionConfigSchema.key, SolutionConfigSchema.type).where(
                SolutionConfigSchema.solution_id == solution.id
            )
        )
    ).all()
    type_by_key = {key: _config_type(type_, key=key) for key, type_ in decls}

    repo = ConfigRepository(db, org_id=solution.organization_id, is_superuser=True)
    for key, value in config_values.items():
        await repo.set_config(
            SetConfigRequest(
                key=key,
                value=str(value),
                type=type_by_key.get(key, ConfigType.STRING),
                organization_id=solution.organization_id,
            ),
            updated_by=deployer_email,
        )


def _config_type(raw: str | None, *, key: str) -> ConfigType:
    """Map a declaration's stored type string to a :class:`ConfigType`.

    An absent type defaults to STRING silently. An UNRECOGNIZED non-empty type
    is also downgraded to STRING — but logged, because a mistyped ``secret``
    would otherwise store its value as PLAINTEXT with no signal."""
    if not raw:
        return ConfigType.STRING
    try:
        return ConfigType(raw.lower())
    except ValueError:
        logger.warning(
            "Config declaration %r has unrecognized type %r; storing its value "
            "as STRING (a mistyped 'secret' would NOT be encrypted).",
            key,
            raw,
        )
        return ConfigType.STRING
