"""
File Backend Abstraction

Provides unified interface for file operations with two backends:
- LocalBackend: Local filesystem (for CLI mode)
- S3Backend: S3 storage (for cloud/platform mode)

S3 key resolution is delegated to `shared.file_paths.resolve_s3_key`.
"""

import asyncio
import hashlib
import os
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from shared.file_access import FileServiceError
from shared.file_paths import resolve_s3_key
from src.core.cache.keys import TTL_FILE_DIGEST, file_digest_key
from src.core.cache.redis_client import get_redis
from src.core.paths import TEMP_PATH, UPLOADS_PATH
from src.services.file_storage import FileStorageService

# Location is now a free string validated by `shared.file_paths`. Keep the type
# alias for callers that want documentation, but allow any string at runtime.
Location = str


MAX_BUFFERED_FILE_BYTES = 32 * 1024**2


def _check_buffered_size(size: int) -> None:
    if size > MAX_BUFFERED_FILE_BYTES:
        raise FileServiceError(
            413,
            "File exceeds the 32 MiB buffered read limit. Use a signed download URL for large files.",
        )


@dataclass(frozen=True)
class BackendFileStat:
    size: int
    version: str
    modified_at: datetime | None


class FileBackend(ABC):
    """Abstract backend for file operations."""

    @abstractmethod
    async def read(self, path: str, location: Location, scope: str | None = None) -> bytes:
        """Read file content."""

    @abstractmethod
    async def stat(self, path: str, location: Location, scope: str | None = None) -> BackendFileStat:
        """Report metadata and the SHA-256 version of the file."""

    @abstractmethod
    async def write(self, path: str, content: bytes, location: Location, updated_by: str = "system", scope: str | None = None) -> None:
        """Write file content."""

    @abstractmethod
    async def delete(self, path: str, location: Location, scope: str | None = None) -> None:
        """Delete a file."""

    @abstractmethod
    async def list(self, directory: str, location: Location, scope: str | None = None) -> list[str]:
        """List files in a directory."""

    @abstractmethod
    async def exists(self, path: str, location: Location, scope: str | None = None) -> bool:
        """Check if a file exists."""


class LocalBackend(FileBackend):
    """Local filesystem backend for local CLI mode."""

    def __init__(self):
        # Use CWD for workspace - this is where the user's workflow files are
        self.workspace_root = Path.cwd()
        self.temp_root = TEMP_PATH
        self.uploads_root = UPLOADS_PATH

        # Ensure temp directories exist
        self.temp_root.mkdir(parents=True, exist_ok=True)
        self.uploads_root.mkdir(parents=True, exist_ok=True)

    def _resolve_path(self, path: str, location: Location) -> Path:
        """Resolve path to absolute filesystem path with sandboxing.

        Local mode is unscoped — used for CLI development without multi-tenancy.
        """
        if location == "temp":
            base_dir = self.temp_root
        elif location == "uploads":
            base_dir = self.uploads_root
        elif location == "workspace":
            base_dir = self.workspace_root
        else:
            # Freeform local locations are siblings of workspace_root.
            base_dir = self.workspace_root.parent / location

        # Resolve + sandbox the (possibly attacker-controlled) path against
        # base_dir. Implemented with os.path.realpath + a startswith prefix
        # check (the barrier static analysis recognizes for path traversal);
        # the trailing os.sep prevents sibling-prefix confusion (base
        # "/tmp/foo" must not accept "/tmp/foo_evil/x").
        try:
            base_real = os.path.realpath(base_dir)
            resolved = os.path.realpath(os.path.join(base_real, path))
        except Exception as e:
            raise ValueError(f"Invalid path: {path}") from e

        # Pure startswith barrier (the form static analysis recognizes), with a
        # trailing os.sep on BOTH sides so it accepts base_dir itself (the
        # empty-path/list("") case) and real descendants, but not a sibling
        # sharing a string prefix ("/tmp/foo" must reject "/tmp/foo_evil/x").
        if not (resolved + os.sep).startswith(base_real + os.sep):
            raise ValueError(f"Path must be within {location} directory: {path}")

        return Path(resolved)

    async def read(self, path: str, location: Location, scope: str | None = None) -> bytes:
        """Read file from local filesystem. Scope is ignored in local mode."""
        resolved = self._resolve_path(path, location)

        def read_file() -> bytes:
            with resolved.open("rb") as file:
                _check_buffered_size(os.fstat(file.fileno()).st_size)
                content = bytearray()
                while chunk := file.read(1024**2):
                    _check_buffered_size(len(content) + len(chunk))
                    content.extend(chunk)
                return bytes(content)

        return await asyncio.to_thread(read_file)

    async def stat(self, path: str, location: Location, scope: str | None = None) -> BackendFileStat:
        resolved = self._resolve_path(path, location)

        def stat_file() -> BackendFileStat:
            with resolved.open("rb") as file:
                metadata = os.fstat(file.fileno())
                digest = hashlib.file_digest(file, "sha256")
                return BackendFileStat(
                    size=metadata.st_size,
                    version=f"sha256:{digest.hexdigest()}",
                    modified_at=datetime.fromtimestamp(metadata.st_mtime, tz=timezone.utc),
                )

        return await asyncio.to_thread(stat_file)

    async def write(self, path: str, content: bytes, location: Location, updated_by: str = "system", scope: str | None = None) -> None:
        """Write file to local filesystem. Scope is ignored in local mode."""
        resolved = self._resolve_path(path, location)
        resolved.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(resolved.write_bytes, content)

    async def delete(self, path: str, location: Location, scope: str | None = None) -> None:
        """Delete file from local filesystem. Scope is ignored in local mode."""
        resolved = self._resolve_path(path, location)
        if resolved.exists():
            await asyncio.to_thread(resolved.unlink)

    async def list(self, directory: str, location: Location, scope: str | None = None) -> list[str]:
        """List files in a local directory. Scope is ignored in local mode."""
        resolved = self._resolve_path(directory, location)
        if not resolved.exists():
            return []

        def _list_dir():
            items = []
            for item in resolved.iterdir():
                rel_path = str(item.relative_to(self._resolve_path("", location)))
                if item.is_dir():
                    rel_path += "/"
                items.append(rel_path)
            return sorted(items)

        return await asyncio.to_thread(_list_dir)

    async def exists(self, path: str, location: Location, scope: str | None = None) -> bool:
        """Check if file exists on local filesystem. Scope is ignored in local mode."""
        try:
            resolved = self._resolve_path(path, location)
            return await asyncio.to_thread(resolved.exists)
        except ValueError:
            return False


async def _cached_digest(object_key: str, version: str, size: int) -> str | None:
    async with get_redis() as redis:
        return await redis.get(file_digest_key(object_key, version, size))


async def _remember_digest(object_key: str, version: str, size: int, digest: str) -> None:
    async with get_redis() as redis:
        await redis.set(file_digest_key(object_key, version, size), digest, ex=TTL_FILE_DIGEST)


class S3Backend(FileBackend):
    """S3-based file storage for cloud/platform mode.

    ``stat`` reports the SHA-256 of the content. A stored object's provider
    version identifies its content, so the digest is cached per version and
    an unchanged object is stat'ed from its metadata alone.
    """

    def __init__(self, db: AsyncSession):
        self.db = db
        self.storage = FileStorageService(db)

    async def read(self, path: str, location: Location, scope: str | None = None) -> bytes:
        """Read the durable object with a limit on buffered bytes."""
        key = resolve_s3_key(location, scope, path)
        async with self.storage.open_raw_s3(key) as read:
            _check_buffered_size(read.info.size)
            content = bytearray()
            async for chunk in read.body.iter_chunks():
                _check_buffered_size(len(content) + len(chunk))
                content.extend(chunk)
            return bytes(content)

    async def stat(self, path: str, location: Location, scope: str | None = None) -> BackendFileStat:
        key = resolve_s3_key(location, scope, path)
        info = await self.storage.head_raw_s3(key)
        if info is None:
            raise FileNotFoundError(f"File not found: {key}")
        digest = await _cached_digest(key, info.version, info.size)
        if digest is not None:
            return BackendFileStat(
                size=info.size,
                version=f"sha256:{digest}",
                modified_at=info.modified_at,
            )
        async with self.storage.open_raw_s3(key) as read:
            # The provider's version is opaque. Hash the same object
            # response that supplied the size and modification time, and
            # remember the digest under that response's version.
            hasher = hashlib.sha256()
            async for chunk in read.body.iter_chunks():
                hasher.update(chunk)
            digest = hasher.hexdigest()
            await _remember_digest(key, read.info.version, read.info.size, digest)
            return BackendFileStat(
                size=read.info.size,
                version=f"sha256:{digest}",
                modified_at=read.info.modified_at,
            )

    async def write(self, path: str, content: bytes, location: Location, updated_by: str = "system", scope: str | None = None) -> None:
        """Write file to S3."""
        if location == "workspace":
            result = await self.storage.write_file(path, content, updated_by)
            if result.pending_deactivations:
                names = ", ".join(item.name for item in result.pending_deactivations)
                raise FileServiceError(409, {
                    "reason": "workflows_would_deactivate",
                    "path": path,
                    "message": (
                        f"File was not written: registered workflows would be deactivated: {names}. "
                        "Restore the removed functions, explicitly deactivate the affected workflows, "
                        "or resolve their replacements in the code editor before retrying."
                    ),
                    "pending_deactivations": [asdict(item) for item in result.pending_deactivations],
                    "available_replacements": [asdict(item) for item in (result.available_replacements or [])],
                })
            return
        s3_path = resolve_s3_key(location, scope, path)
        await self.storage.write_raw_to_s3(s3_path, content)

    async def delete(self, path: str, location: Location, scope: str | None = None) -> None:
        """Delete file from S3."""
        if location == "workspace":
            await self.storage.delete_file(path)
            return
        s3_path = resolve_s3_key(location, scope, path)
        await self.storage.delete_raw_from_s3(s3_path)

    async def list(self, directory: str, location: Location, scope: str | None = None) -> list[str]:
        """List files in S3 directory."""
        if location == "workspace":
            files = await self.storage.list_files(directory)
            return [f.path for f in files]
        clean_directory = directory.strip("/")
        list_prefix = f"{clean_directory}/" if clean_directory else ""
        s3_dir = resolve_s3_key(location, scope, list_prefix)
        location_root = resolve_s3_key(location, scope, "")
        files = await self.storage.list_raw_s3(s3_dir)
        return [f[len(location_root):] if f.startswith(location_root) else f for f in files]

    async def exists(self, path: str, location: Location, scope: str | None = None) -> bool:
        """Check if file exists in S3."""
        if location == "workspace":
            from src.services.repo_storage import REPO_PREFIX
            s3_path = f"{REPO_PREFIX}{path.lstrip('/')}"
        else:
            s3_path = resolve_s3_key(location, scope, path)
        return await self.storage.file_exists(s3_path)


def get_backend(mode: str, db: AsyncSession | None = None) -> FileBackend:
    """Get the appropriate file backend based on mode."""
    if mode == "local":
        return LocalBackend()
    if db is None:
        raise ValueError("Database session required for cloud mode")
    return S3Backend(db)
