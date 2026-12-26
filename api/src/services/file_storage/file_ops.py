"""
File Operations Service for File Storage.

Handles read, write, delete, and move operations for individual files.
"""

import hashlib
import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Callable

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import Settings
from .object_storage import FileObjectStorage
from src.core.log_safety import log_safe
from src.core.storage.contracts import (
    ContentProperties, CopyConditionFailed, CopyOptions, ObjectInfo,
    StorageError, WriteOptions,
)
from src.models import Workflow
from src.models.orm.file_index import FileIndex
from src.services.file_index_service import FileIndexService
from src.core.module_cache import invalidate_module, set_module
from src.services.repo_storage import REPO_PREFIX
from .models import WriteResult
from .entity_detector import detect_platform_entity_type

if TYPE_CHECKING:
    from src.models.orm.applications import Application
    from src.services.app_bundler import BundleResult
    from .diagnostics import DiagnosticsService
    from .deactivation import DeactivationProtectionService

logger = logging.getLogger(__name__)

MOVE_PATHS = "bifrost_editor_move_paths"
MOVE_VERSION = "bifrost_editor_move_version"


def compute_git_blob_sha(content: bytes) -> str:
    """
    Compute Git blob SHA (how Git identifies file content).

    Git blob SHA = SHA1("blob <size>\\0<content>")

    This is stored in github_sha to enable fast sync comparison
    without reading file content from S3.
    """
    header = f"blob {len(content)}\0".encode()
    return hashlib.sha1(header + content).hexdigest()


class FileOperationsService:
    """Service for individual file operations (read, write, delete, move)."""

    def __init__(
        self,
        db: AsyncSession,
        settings: Settings,
        object_storage: FileObjectStorage,
        diagnostics: "DiagnosticsService",
        deactivation: "DeactivationProtectionService",
        file_hash_fn: Callable[[bytes], str],
        content_type_fn: Callable[[str], str],
        platform_entity_detector_fn: Callable[[str, bytes], str | None],
        extract_metadata_fn,
        remove_metadata_fn,
    ):
        """
        Initialize file operations service.

        Args:
            db: Database session
            settings: Application settings
            object_storage: Provider-backed workspace storage
            diagnostics: DiagnosticsService instance
            deactivation: DeactivationProtectionService instance
            file_hash_fn: Function to compute content hash
            content_type_fn: Function to guess content type
            platform_entity_detector_fn: Function to detect platform entity type
            extract_metadata_fn: Function to extract metadata
            remove_metadata_fn: Function to remove metadata
        """
        self.db = db
        self.settings = settings
        self._object_storage = object_storage
        self._diagnostics = diagnostics
        self._deactivation = deactivation
        self._compute_hash = file_hash_fn
        self._guess_content_type = content_type_fn
        self._detect_platform_entity_type = platform_entity_detector_fn
        self._extract_metadata = extract_metadata_fn
        self._remove_metadata = remove_metadata_fn

    async def read_file(self, path: str) -> tuple[bytes, None]:
        """
        Read file content.

        Python modules go through the Redis cache first (workers import via the
        cache), then fall back to S3 ``_repo/``. Everything else reads directly
        from S3.

        Args:
            path: Relative path within workspace

        Returns:
            Tuple of (content bytes, None)

        Raises:
            FileNotFoundError: If file doesn't exist
        """
        # Python modules: Redis cache → S3 fallback (for fast worker imports)
        if path.endswith(".py"):
            from src.core.module_cache import get_module
            cached = await get_module(path)
            if cached:
                return cached["content"].encode("utf-8"), None

        # Fallback to S3 _repo/ prefix
        s3_key = f"{REPO_PREFIX}{path}"
        return await self._object_storage.read_uploaded_file(s3_key), None

    async def write_file(
        self,
        path: str,
        content: bytes,
        updated_by: str = "system",
        force_deactivation: bool = False,
        replacements: dict[str, str] | None = None,
        workflows_to_deactivate: list[str] | None = None,
        skip_dirty_flag: bool = False,
        *,
        create_only: bool = False,
    ) -> WriteResult:
        """
        Write file content to storage and update index.

        Also extracts workflow/form metadata at write time.
        For platform entities (workflows, forms, apps, agents), content is stored
        in the database. For regular files, content is stored in S3.

        Args:
            path: Relative path within workspace
            content: File content as bytes
            updated_by: User who made the change
            force_deactivation: Skip deactivation protection for Python files
            replacements: Map of workflow_id -> new_function_name for identity transfer

        Returns:
            WriteResult containing file record, final content, modification flag,
            diagnostics, and pending deactivations if any.

        Raises:
            ValueError: If path is excluded (system files, caches, etc.)
        """
        from src.services.editor.file_filter import normalize_workspace_file_path

        path = normalize_workspace_file_path(path)

        # New Python source must be accepted before any durable write or side
        # effect.  Runtime decorators keep their historical ``**kwargs``
        # compatibility for source that was already deployed.
        if path.endswith(".py"):
            from bifrost.decorator_validation import validate_python_decorators
            from bifrost.definition_validation import DefinitionIssue, DefinitionValidationError

            try:
                source = content.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise DefinitionValidationError([
                    DefinitionIssue(
                        path=path,
                        location=(),
                        code="invalid_python",
                        message="Python source must be valid UTF-8.",
                    )
                ]) from exc
            validate_python_decorators(source, path=path)

        content_hash = self._compute_hash(content)
        content_type = self._guess_content_type(path)
        size_bytes = len(content)

        # For Python files, use AST detection to cache the tree and decoded string.
        # The cached AST avoids re-parsing in _extract_metadata.
        cached_ast = None
        cached_content_str = None
        if path.endswith(".py"):
            from src.services.file_storage.entity_detector import (
                detect_python_entity_type_with_ast,
            )
            detection_result = detect_python_entity_type_with_ast(content)
            cached_ast = detection_result.ast_tree
            # Syntax failures must reach the full metadata path, which emits
            # diagnostics. Passing cached content with no AST would instead
            # take the decorator-free fast path and silently skip it.
            cached_content_str = (
                None
                if detection_result.syntax_error is not None
                else detection_result.content_str
            )

        # Validate an app source file before its first durable write. The
        # lookup also gives the later preview refresh the same owning app.
        app = await self._find_app_by_path(path)
        if app is not None:
            from src.services.app_resource_limits import validate_app_source_write

            validate_app_source_write(path, content)

        content_str = cached_content_str or content.decode("utf-8", errors="replace")

        # Extract metadata for workflows/forms/agents
        # Pass cached AST and content_str to avoid re-parsing large Python files
        (
            final_content,
            content_modified,
            needs_indexing,
            workflow_id_conflicts,
            diagnostics,
            pending_deactivations,
            available_replacements,
        ) = await self._extract_metadata(
            path, content, force_deactivation, replacements,
            cached_ast=cached_ast, cached_content_str=cached_content_str,
            workflows_to_deactivate=workflows_to_deactivate,
        )

        # Release cached AST and content string to free memory
        del cached_ast
        del cached_content_str

        # If there are pending deactivations, return early (caller should raise 409)
        if pending_deactivations:
            return WriteResult(
                file_record=None,
                final_content=final_content,
                content_modified=content_modified,
                needs_indexing=needs_indexing,
                workflow_id_conflicts=workflow_id_conflicts,
                diagnostics=diagnostics if diagnostics else None,
                pending_deactivations=pending_deactivations,
                available_replacements=available_replacements,
            )

        # Only publish after deactivation protection accepts the write. Object
        # storage and Redis cannot roll back when a caller returns a conflict.
        # Write ALL files to S3 under _repo/ prefix — this is the durable store.
        # Platform entities also go to S3 so the Redis→S3 fallback works for workers.
        s3_key = f"{REPO_PREFIX}{path}"
        async with self._object_storage.get_store() as store:
            try:
                await store.write(s3_key, content, options=WriteOptions(
                    properties=ContentProperties(content_type=content_type),
                    create_only=create_only,
                ))
            except StorageError as exc:
                if create_only and exc.kind in ("precondition_failed", "conflict"):
                    raise FileExistsError(f"File already exists: {path}") from exc
                raise

        # Update module cache in Redis for immediate availability in virtual imports.
        # Both workflows and modules need caching — workers load code via Redis→S3.
        if path.endswith(".py"):
            await set_module(path, content_str, content_hash)

        await FileIndexService(self.db).index(path, content, content_hash, updated_by)
        await self.db.flush()

        # Scan Python files for missing SDK references
        if path.endswith(".py"):
            try:
                await self._diagnostics.scan_for_sdk_issues(path, final_content)
            except Exception as e:
                logger.warning(
                    f"Failed to scan for SDK issues in {log_safe(path)}: "
                    f"{log_safe(e)}"
                )

        # Create or clear system notification based on diagnostic errors
        has_errors = diagnostics and any(d.severity == "error" for d in diagnostics)
        if has_errors:
            try:
                await self._diagnostics.create_diagnostic_notification(path, diagnostics)
            except Exception as e:
                logger.warning(
                    "Failed to create diagnostic notification for "
                    f"{log_safe(path)}: {log_safe(e)}"
                )
        else:
            try:
                await self._diagnostics.clear_diagnostic_notification(path)
            except Exception as e:
                logger.warning(
                    "Failed to clear diagnostic notification for "
                    f"{log_safe(path)}: {log_safe(e)}"
                )

        # App files: rebuild bundle + fire pubsub for real-time preview
        if not app and path.startswith("apps/"):
            logger.info(
                f"No Application matched path {log_safe(path)!r} — preview refresh skipped. "
                f"Check Application.repo_path."
            )
        if app:
            await self._rebuild_app_bundle(app, path, content_str, updated_by)

        # Mark repo as having uncommitted changes (skip for CLI pushes)
        if not skip_dirty_flag:
            from src.core.repo_dirty import mark_repo_dirty
            try:
                await mark_repo_dirty()
            except Exception as e:
                logger.warning(f"Failed to mark repo dirty: {e}")

        # Broadcast file_push event for watch mode sync
        from src.core.request_context import get_request_user, get_request_session_id

        req_user = get_request_user()
        try:
            from src.core.pubsub import publish_file_activity

            await publish_file_activity(
                user_id=req_user.user_id if req_user else updated_by,
                user_name=req_user.user_name if req_user else updated_by,
                activity_type="file_push",
                paths=[path],
                session_id=get_request_session_id(),
            )
        except Exception as e:
            logger.warning(
                f"Failed to publish file_push for {log_safe(path)}: {log_safe(e)}"
            )

        logger.info(
            "File written: %s (%s bytes)", log_safe(path), size_bytes,
            extra={"user_id": req_user.user_id if req_user else None},
        )
        return WriteResult(
            file_record=None,
            final_content=final_content,
            content_modified=content_modified,
            needs_indexing=needs_indexing,
            workflow_id_conflicts=workflow_id_conflicts,
            diagnostics=diagnostics if diagnostics else None,
        )

    async def delete_file(self, path: str) -> None:
        """
        Delete a file from storage.

        Source removal, cache invalidation and executable retirement must all
        succeed. The caller commits database changes before reporting success;
        a failure after source removal is a partial deletion, not a rollback of
        object storage. Preview and activity cleanup remain best effort.
        """
        # === S3: Source of truth (must succeed) ===
        await self._delete_from_s3(path)

        # A completed source deletion must never leave a virtual-import cache
        # entry behind. Unlike search and app-preview maintenance this affects
        # executable source, so let a cache failure reach the caller.
        await self._invalidate_module_cache_if_python(path)

        # Retiring executable authority is required, not presentation cleanup.
        # Do it before search maintenance so an index error cannot skip it.
        await self._remove_metadata(path)
        await self._remove_from_search_index(path)

        try:
            await self._handle_app_file_cleanup(path)
        except Exception as e:
            logger.warning(
                f"Delete preview cleanup failed for {log_safe(path)}: {log_safe(e)}"
            )

        # Broadcast file_delete event for watch mode sync
        try:
            from src.core.pubsub import publish_file_activity
            from src.core.request_context import get_request_user, get_request_session_id
            req_user = get_request_user()
            await publish_file_activity(
                user_id=req_user.user_id if req_user else "system",
                user_name=req_user.user_name if req_user else "system",
                activity_type="file_delete",
                paths=[path],
                session_id=get_request_session_id(),
            )
        except Exception as e:
            logger.warning(
                f"Failed to publish file_delete for {log_safe(path)}: {log_safe(e)}"
            )

        logger.info(f"File deleted: {log_safe(path)}")

    async def _delete_from_s3(self, path: str) -> None:
        """Delete from S3 _repo/ — source-of-truth operation."""
        s3_key = f"{REPO_PREFIX}{path}"
        await self._object_storage.delete_object_strict(s3_key)

    async def _remove_from_search_index(self, path: str) -> None:
        """Remove from the source search index if present."""
        await FileIndexService(self.db).unindex(path)

    async def _find_app_by_path(self, path: str) -> "Application | None":
        """Find the Application that owns a file path via repo_path prefix match.

        Uses a DB query to find apps whose repo_path is a prefix of the given
        path, selecting the longest (most specific) match. This supports apps
        at any repo_path, not just apps/{slug}.
        """
        from sqlalchemy import func, text

        from src.models.orm.applications import Application

        # Find the app whose repo_path is the longest prefix of this path.
        # e.g. path="custom/deep/app/pages/index.tsx" matches repo_path="custom/deep/app"
        # We append "/" to repo_path so "apps/my" doesn't match "apps/myapp/file.tsx"
        # Uses starts_with() instead of LIKE to avoid wildcard chars (_, %) in repo_path.
        stmt = (
            select(Application)
            .where(text("starts_with(:path, repo_path || '/')").bindparams(path=path))
            .order_by(func.length(Application.repo_path).desc())
            .limit(1)
        )
        result = await self.db.execute(stmt)
        return result.scalar_one_or_none()

    async def _handle_app_file_cleanup(self, path: str) -> None:
        """If this file belongs to an app, clean up preview and notify clients."""
        app = await self._find_app_by_path(path)
        if not app:
            return

        app_prefix = app.repo_prefix
        relative_path = path[len(app_prefix):] if path.startswith(app_prefix) else path

        from src.core.pubsub import publish_app_code_file_update
        await publish_app_code_file_update(
            app_id=str(app.id),
            user_id="system",
            user_name="system",
            path=relative_path,
            source=None,
            compiled=None,
            action="delete",
        )

        from src.services.app_storage import AppStorageService
        app_storage = AppStorageService()
        await app_storage.delete_preview_file(str(app.id), relative_path)

    async def _invalidate_module_cache_if_python(self, path: str) -> None:
        """Invalidate Redis module cache for Python files."""
        platform_entity_type = detect_platform_entity_type(path, b"")
        if platform_entity_type == "module" or path.endswith(".py"):
            await invalidate_module(path)

    async def _rebuild_app_bundle(
        self,
        app: "Application",
        path: str,
        content_str: str,
        updated_by: str,
    ) -> None:
        """Rebuild the whole app bundle after a file write and broadcast the result.

        On success: manifest.json + hashed chunks are written to S3; clients
        receive a `bundle` signal with the new entry name and reload.

        On failure: S3 is unchanged — last good bundle stays live. Clients
        receive an `error` signal with structured esbuild messages (file,
        line, column, text) so the UI can render a banner over the last-good
        render. A system diagnostic notification is also created.
        """
        from src.services.app_bundler import BundleMessage, BundleResult, build_with_migrate

        app_prefix = app.repo_prefix
        relative_path = path[len(app_prefix):] if path.startswith(app_prefix) else path
        app_id = str(app.id)

        try:
            result, _migrated = await build_with_migrate(
                app_id=app_id,
                repo_prefix=app_prefix,
                mode="preview",
                dependencies=app.dependencies or {},
                db=self.db,
            )
        except Exception as e:
            # Bundler should surface esbuild failures via BundleResult.errors
            # rather than raising. If it raises anyway (subprocess blew up,
            # S3 upload mid-build, etc.) synthesize a failure result and
            # route through the same reporting path so the file write
            # itself does not fail.
            logger.exception(f"Bundler crashed for app={app_id}: {e}")
            result = BundleResult(
                success=False,
                errors=[BundleMessage(text=f"Bundler crashed: {e}")],
            )

        await self._report_bundle_result(
            result,
            app_id=app_id,
            app_prefix=app_prefix,
            path=path,
            relative_path=relative_path,
            content_str=content_str,
            updated_by=updated_by,
        )

    async def _report_bundle_result(
        self,
        result: "BundleResult",
        *,
        app_id: str,
        app_prefix: str,
        path: str,
        relative_path: str,
        content_str: str,
        updated_by: str,
    ) -> None:
        """Surface a bundle outcome uniformly: pubsub + diagnostics + logging.

        Called for every build attempt — successful or not — so there is one
        code path that decides what gets published, what diagnostic state is
        updated, and what gets logged. Failures here are logged and swallowed
        so the enclosing file write still succeeds.
        """
        from src.core.pubsub import publish_app_code_file_update
        from .diagnostics import FileDiagnosticInfo

        bundle_payload: dict | None = None
        error_payload: dict | None = None

        if result.success and result.manifest is not None:
            m = result.manifest
            bundle_payload = {
                "entry": m.entry,
                "css": m.css,
                "duration_ms": m.duration_ms,
            }
            try:
                await self._diagnostics.clear_diagnostic_notification(path)
            except Exception as e:
                logger.warning(
                    "Failed to clear bundler diagnostic for "
                    f"{log_safe(path)}: {log_safe(e)}"
                )
            logger.info(
                f"App bundle rebuilt: app={log_safe(app_id)} "
                f"path={log_safe(relative_path)} entry={log_safe(m.entry)} "
                f"duration_ms={m.duration_ms}"
            )
        else:
            errors = result.errors or []
            error_payload = {
                "messages": [
                    {
                        "text": e.text,
                        "file": e.file,
                        "line": e.line,
                        "column": e.column,
                        "line_text": e.line_text,
                    }
                    for e in errors
                ],
            }
            try:
                diagnostics = [
                    FileDiagnosticInfo(
                        severity="error",
                        message=e.text,
                        line=e.line,
                        column=e.column,
                        source="bundler",
                    )
                    for e in errors
                ]
                # Prefer the first error's file path for the notification
                # target so "view file" jumps to the right place. esbuild
                # file paths are already app-relative.
                target_path = path
                if errors and errors[0].file:
                    target_path = app_prefix + errors[0].file
                await self._diagnostics.create_diagnostic_notification(
                    target_path, diagnostics
                )
            except Exception as e:
                logger.warning(
                    "Failed to create bundler diagnostic for "
                    f"{log_safe(path)}: {log_safe(e)}"
                )
            first = errors[0] if errors else None
            first_file = first.file if first else None
            first_line = first.line if first else None
            first_col = first.column if first else None
            first_msg = first.text if first else ""
            logger.warning(
                f"App bundle BUILD FAILED: app={log_safe(app_id)} "
                f"path={log_safe(relative_path)} "
                f"errors={len(errors)} "
                f"first_file={log_safe(first_file)!r} "
                f"first_line={first_line} "
                f"first_col={first_col} "
                f"first_msg={log_safe(first_msg)!r}"
            )

        try:
            await publish_app_code_file_update(
                app_id=app_id,
                user_id=updated_by,
                user_name=updated_by,
                path=relative_path,
                source=content_str,
                action="update",
                bundle=bundle_payload,
                error=error_payload,
            )
        except Exception as pub_err:
            logger.warning(f"Failed to publish app file update: {pub_err}")

    async def move_file(self, old_path: str, new_path: str) -> None:
        """
        Move/rename a file, preserving platform entity associations.

        Args:
            old_path: Current relative path within workspace
            new_path: New relative path within workspace

        Raises:
            FileNotFoundError: If old_path doesn't exist
            FileExistsError: If new_path already exists
        """
        now = datetime.now(timezone.utc)

        # A retry after source deletion can already have re-keyed the index.
        # In that state the marked destination is the only safe witness that
        # this request owns; an ordinary destination is never adopted.
        fi_stmt = select(FileIndex).where(FileIndex.path == old_path)
        fi_result = await self.db.execute(fi_stmt)
        old_record = fi_result.scalar_one_or_none()
        fi_stmt2 = select(FileIndex).where(FileIndex.path == new_path)
        fi_result2 = await self.db.execute(fi_stmt2)
        destination_record = fi_result2.scalar_one_or_none()
        if not old_record and not destination_record:
            raise FileNotFoundError(f"File not found: {old_path}")
        if old_record and destination_record:
            raise FileExistsError(f"File already exists: {new_path}")

        # Copy first with a destination precondition. The caller holds both
        # file-mutation locks, so API writes cannot replace either path during
        # the move; create_only also protects against storage clients that do
        # not participate in those locks.
        old_s3_key = f"{REPO_PREFIX}{old_path}"
        new_s3_key = f"{REPO_PREFIX}{new_path}"
        paths_marker = hashlib.sha256(f"{old_s3_key}\0{new_s3_key}".encode()).hexdigest()
        source_info = None
        move_completed = False
        try:
            async with self._object_storage.get_store() as store:
                try:
                    source_info = await store.stat(old_s3_key)
                except StorageError as exc:
                    if exc.kind != "not_found":
                        raise
                    # The object delete can finish before the index transaction
                    # commits. Adopt only this move's marked destination.
                    try:
                        landed = await store.stat(new_s3_key)
                    except StorageError as missing:
                        if missing.kind != "not_found":
                            raise
                        raise FileNotFoundError(f"File not found: {old_path}") from missing
                    if not self._is_our_move(landed, paths_marker, None):
                        raise FileExistsError(f"File already exists: {new_path}")
                    destination_version = landed.version
                else:
                    if destination_record:
                        raise FileExistsError(f"File already exists: {new_path}")
                    source_version = store.serialize_version(source_info.version)
                    markers = {
                        **source_info.metadata,
                        MOVE_PATHS: paths_marker,
                        MOVE_VERSION: source_version,
                    }
                    try:
                        copied = await store.copy(source_info, new_s3_key, options=CopyOptions(metadata=markers, create_only=True))
                        destination_version = copied.version
                    except CopyConditionFailed as exc:
                        if exc.side != "destination":
                            raise FileExistsError(f"Source changed during move: {old_path}") from exc
                        landed = await store.stat(new_s3_key)
                        if not self._is_our_move(landed, paths_marker, source_version):
                            raise FileExistsError(f"File already exists: {new_path}") from exc
                        destination_version = landed.version

            # Update entity table paths for Python files. Scope to _repo/ rows
            # (solution_id IS NULL): renaming a WORKSPACE file must never rewrite the
            # path of a solution-managed workflow at the same path — deploy owns those
            # rows and their paths are install-relative, not workspace-relative.
            if old_record and old_path.endswith(".py"):
                stmt = update(Workflow).where(
                    Workflow.path == old_path,
                    Workflow.solution_id.is_(None),
                ).values(
                    path=new_path,
                    updated_at=now,
                )
                await self.db.execute(stmt)

            if old_record:
                await FileIndexService(self.db).move_index(old_path, new_path)

            # Stage metadata before removing the source. If the database work
            # fails, the source remains authoritative and the destination copy is
            # harmlessly visible rather than losing the only bytes.
            await self.db.flush()
            if source_info is not None:
                async with self._object_storage.get_store() as store:
                    if (await store.stat(new_s3_key)).version != destination_version:
                        raise FileExistsError(f"Destination changed during move: {new_path}")
                    try:
                        await store.delete(old_s3_key, expected_version=source_info.version)
                    except StorageError as exc:
                        if exc.kind == "precondition_failed":
                            raise FileExistsError(f"Source changed during move: {old_path}") from exc
                        raise
            move_completed = True
        finally:
            # The old path can be read until the source is deleted. Evict it
            # after the delete so an in-flight read cannot repopulate stale
            # code, and also evict both paths after partial failures.
            try:
                if old_path.endswith(".py"):
                    await invalidate_module(old_path)
                if new_path.endswith(".py"):
                    await invalidate_module(new_path)
            except Exception:
                if move_completed:
                    raise
                logger.exception(
                    "Module cache invalidation failed after storage move failure: %s -> %s",
                    log_safe(old_path), log_safe(new_path),
                )

        logger.info(
            f"File moved: {log_safe(old_path)} -> {log_safe(new_path)}"
        )

    @staticmethod
    def _is_our_move(landed: ObjectInfo, paths_marker: str, version: str | None) -> bool:
        source_version = landed.metadata.get(MOVE_VERSION)
        return (landed.metadata.get(MOVE_PATHS) == paths_marker
                and bool(source_version)
                and (version is None or source_version == version))
