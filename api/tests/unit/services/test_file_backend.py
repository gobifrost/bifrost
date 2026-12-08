"""Unit tests for S3Backend path handling."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from shared.file_access import FileServiceError, content_version
from src.core.cache.keys import TTL_FILE_DIGEST, file_digest_key
from src.services.file_storage.models import PendingDeactivationInfo, WriteResult
from src.services.file_backend import LocalBackend, S3Backend


class _FakeRedis:
    """In-memory stand-in for the digest cache's GET/SET."""

    def __init__(self):
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value
        self.ttls[key] = ex


@pytest.fixture
def digest_cache(monkeypatch):
    redis = _FakeRedis()

    @asynccontextmanager
    async def get_redis():
        yield redis

    monkeypatch.setattr("src.services.file_backend.get_redis", get_redis)
    return redis


class TestS3BackendPathHandling:
    """Verify S3Backend passes correct path format to each downstream method."""

    def _make_backend(self):
        mock_db = MagicMock()
        with patch("src.services.file_backend.FileStorageService") as MockFSS:
            backend = S3Backend(mock_db)
            backend.storage = MockFSS.return_value
            return backend

    def _object(self, backend, chunks, *, size, modified_at=None, version="etag-1"):
        """Store one object version; HEAD and GET both report it."""
        async def iter_chunks():
            for chunk in chunks:
                yield chunk

        body = SimpleNamespace(iter_chunks=MagicMock(side_effect=iter_chunks))
        info = SimpleNamespace(size=size, modified_at=modified_at, version=version)

        @asynccontextmanager
        async def open_object(_path):
            yield SimpleNamespace(info=info, body=body)

        backend.storage.open_raw_s3 = MagicMock(side_effect=open_object)
        backend.storage.head_raw_s3 = AsyncMock(return_value=info)
        return body

    @pytest.mark.asyncio
    async def test_workspace_read_uses_durable_workspace_object(self):
        backend = self._make_backend()
        self._object(backend, (b"con", b"tent"), size=7)

        assert await backend.read("workflows/test.py", "workspace") == b"content"
        backend.storage.open_raw_s3.assert_called_once_with("_repo/workflows/test.py")

    @pytest.mark.asyncio
    async def test_stat_hashes_chunks_even_above_the_buffered_read_limit(self, monkeypatch, digest_cache):
        monkeypatch.setattr("src.services.file_backend.MAX_BUFFERED_FILE_BYTES", 4)
        backend = self._make_backend()
        modified = datetime.now(timezone.utc)
        self._object(backend, (b"con", b"tent"), size=7, modified_at=modified)

        stat = await backend.stat("test.txt", "workspace")

        assert stat.size == 7
        assert stat.version == content_version(b"content")
        assert stat.modified_at == modified

    @pytest.mark.asyncio
    async def test_stat_of_an_unchanged_object_reads_only_its_metadata(self, digest_cache):
        backend = self._make_backend()
        modified = datetime.now(timezone.utc)
        body = self._object(backend, (b"con", b"tent"), size=7, modified_at=modified)

        first = await backend.stat("test.txt", "workspace")
        second = await backend.stat("test.txt", "workspace")

        assert first == second
        assert second.version == content_version(b"content")
        assert second.size == 7 and second.modified_at == modified
        body.iter_chunks.assert_called_once()
        key = file_digest_key("_repo/test.txt", "etag-1", 7)
        assert digest_cache.ttls[key] == TTL_FILE_DIGEST

    @pytest.mark.asyncio
    async def test_stat_rehashes_a_new_object_version(self, digest_cache):
        backend = self._make_backend()
        self._object(backend, (b"content",), size=7, version="etag-1")
        assert (await backend.stat("test.txt", "workspace")).version == content_version(b"content")

        self._object(backend, (b"changed",), size=7, version="etag-2")
        assert (await backend.stat("test.txt", "workspace")).version == content_version(b"changed")

    @pytest.mark.asyncio
    async def test_stat_remembers_the_digest_under_the_version_it_hashed(self, digest_cache):
        """An object replaced between HEAD and GET is not cached under the HEAD version."""
        backend = self._make_backend()
        self._object(backend, (b"changed",), size=7, version="etag-2")
        backend.storage.head_raw_s3 = AsyncMock(return_value=SimpleNamespace(
            size=7, modified_at=None, version="etag-1",
        ))

        stat = await backend.stat("test.txt", "workspace")

        assert stat.version == content_version(b"changed")
        assert set(digest_cache.values) == {file_digest_key("_repo/test.txt", "etag-2", 7)}

    @pytest.mark.asyncio
    async def test_stat_of_a_missing_object_raises_without_a_read(self, digest_cache):
        backend = self._make_backend()
        backend.storage.head_raw_s3 = AsyncMock(return_value=None)
        backend.storage.open_raw_s3 = MagicMock()

        with pytest.raises(FileNotFoundError):
            await backend.stat("test.txt", "workspace")

        backend.storage.open_raw_s3.assert_not_called()
        assert digest_cache.values == {}

    @pytest.mark.asyncio
    async def test_large_read_is_rejected_before_consuming_the_body(self, monkeypatch):
        monkeypatch.setattr("src.services.file_backend.MAX_BUFFERED_FILE_BYTES", 4)
        backend = self._make_backend()
        body = self._object(backend, (), size=5)

        with pytest.raises(FileServiceError) as caught:
            await backend.read("test.txt", "workspace")

        assert caught.value.status_code == 413
        body.iter_chunks.assert_not_called()

    @pytest.mark.asyncio
    async def test_write_passes_workspace_relative_path(self):
        """write() should pass workspace-relative path, not _repo/ prefixed."""
        backend = self._make_backend()
        backend.storage.write_file = AsyncMock(return_value=WriteResult(None, b"content", False))

        await backend.write("workflows/test.py", b"content", "workspace", "user")

        backend.storage.write_file.assert_called_once_with(
            "workflows/test.py", b"content", "user"
        )

    @pytest.mark.asyncio
    async def test_write_reports_pending_workflow_deactivations(self):
        backend = self._make_backend()
        pending = PendingDeactivationInfo(
            id="workflow-id", name="Removed Workflow", function_name="removed",
            path="workflows/test.py", description=None, decorator_type="workflow",
            has_executions=False, last_execution_at=None, endpoint_enabled=False,
            affected_entities=[],
        )
        backend.storage.write_file = AsyncMock(return_value=WriteResult(
            None, b"content", False, pending_deactivations=[pending],
        ))
        with pytest.raises(FileServiceError) as caught:
            await backend.write("workflows/test.py", b"content", "workspace", "user")
        assert caught.value.status_code == 409
        detail = caught.value.detail
        assert detail["reason"] == "workflows_would_deactivate"
        assert detail["pending_deactivations"][0]["id"] == "workflow-id"
        assert "Removed Workflow" in detail["message"]
        assert "explicitly deactivate" in detail["message"]

    @pytest.mark.asyncio
    async def test_delete_passes_workspace_relative_path(self):
        """delete() should pass workspace-relative path, not _repo/ prefixed."""
        backend = self._make_backend()
        backend.storage.delete_file = AsyncMock()

        await backend.delete("workflows/test.py", "workspace")

        backend.storage.delete_file.assert_called_once_with("workflows/test.py")

    @pytest.mark.asyncio
    async def test_list_passes_workspace_relative_directory(self):
        """list() should pass workspace-relative directory, not _repo/ prefixed."""
        backend = self._make_backend()
        backend.storage.list_files = AsyncMock(return_value=[])

        await backend.list("workflows", "workspace")

        backend.storage.list_files.assert_called_once_with("workflows")

    @pytest.mark.asyncio
    async def test_exists_passes_full_s3_key(self):
        """exists() should pass _repo/ prefixed path (file_exists expects S3 key)."""
        backend = self._make_backend()
        backend.storage.file_exists = AsyncMock(return_value=True)

        await backend.exists("workflows/test.py", "workspace")

        backend.storage.file_exists.assert_called_once_with("_repo/workflows/test.py")


class TestLocalBackendSandbox:
    """Verify LocalBackend._resolve_path enforces a real containment check.

    Uses relative_to() rather than str.startswith() so a sibling-prefix path
    (base "/tmp/foo" vs "/tmp/foo_evil/x") cannot bypass the sandbox.
    """

    def _make_backend(self, tmp_path: Path) -> LocalBackend:
        """Build a LocalBackend rooted entirely under tmp_path."""
        backend = LocalBackend.__new__(LocalBackend)
        backend.workspace_root = tmp_path / "workspace"
        backend.temp_root = tmp_path / "temp"
        backend.uploads_root = tmp_path / "uploads"
        for d in (backend.workspace_root, backend.temp_root, backend.uploads_root):
            d.mkdir(parents=True, exist_ok=True)
        return backend

    def test_path_inside_sandbox_resolves(self, tmp_path: Path):
        backend = self._make_backend(tmp_path)

        resolved = backend._resolve_path("workflows/test.py", "workspace")

        assert resolved == (backend.workspace_root / "workflows/test.py").resolve()

    def test_parent_traversal_is_rejected(self, tmp_path: Path):
        backend = self._make_backend(tmp_path)

        with pytest.raises(ValueError, match="must be within workspace"):
            backend._resolve_path("../escape.txt", "workspace")

    def test_sibling_prefix_confusion_is_rejected(self, tmp_path: Path):
        """A path that resolves to a sibling directory sharing a string prefix
        with the sandbox base must be rejected — the old startswith() check
        accepted these (e.g., base /tmp/foo vs /tmp/foo_evil/x)."""
        backend = self._make_backend(tmp_path)
        # Create a real sibling whose name starts with the temp root's name.
        sibling = backend.temp_root.parent / (backend.temp_root.name + "_evil")
        sibling.mkdir()
        attack = sibling / "x"
        attack.write_text("nope")

        with pytest.raises(ValueError, match="must be within temp"):
            backend._resolve_path(str(attack), "temp")


    @pytest.mark.asyncio
    async def test_local_stat_keeps_the_read_version_above_the_buffer_limit(self, tmp_path, monkeypatch):
        monkeypatch.setattr("src.services.file_backend.MAX_BUFFERED_FILE_BYTES", 4)
        backend = self._make_backend(tmp_path)
        path = backend.workspace_root / "test.txt"
        path.write_bytes(b"content")

        stat = await backend.stat("test.txt", "workspace")
        assert stat.size == 7
        assert stat.version == content_version(b"content")

        with pytest.raises(FileServiceError) as caught:
            await backend.read("test.txt", "workspace")
        assert caught.value.status_code == 413
