"""
Folder Operations Service for File Storage.

Handles folder creation and listing.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.config import Settings
from src.models.orm.file_index import FileIndex
from src.services.repo_storage import RepoStorage


@dataclass
class FileEntry:
    """Lightweight file/folder entry for listings (replaces WorkspaceFile)."""

    path: str
    content_hash: str = ""
    size_bytes: int = 0
    content_type: str = "text/plain"
    updated_at: datetime | None = None


class FolderOperationsService:
    """Service for folder creation and listing."""

    def __init__(self, db: AsyncSession, settings: Settings):
        """
        Initialize folder operations service.

        Args:
            db: Database session
            settings: Application settings
        """
        self.db = db
        self.settings = settings

    async def create_folder(
        self,
        path: str,
        updated_by: str = "system",
    ) -> None:
        """Create a folder by writing a .gitkeep placeholder in S3."""
        from src.services.file_index_service import FileIndexService
        from src.services.editor.file_filter import normalize_workspace_folder_path

        clean_path = normalize_workspace_folder_path(path)
        conflict_paths = [
            "/".join(clean_path.split("/")[:index])
            for index in range(1, len(clean_path.split("/")) + 1)
        ]
        indexed_conflict = await self.db.scalar(
            select(FileIndex.path).where(FileIndex.path.in_(conflict_paths)).limit(1)
        )
        if indexed_conflict is not None:
            raise ValueError(f"A file already exists at {indexed_conflict}")

        repo = RepoStorage(self.settings)
        for candidate in conflict_paths:
            if await repo.exists(candidate):
                raise ValueError(f"A file already exists at {candidate}")

        gitkeep_path = f"{clean_path}/.gitkeep"
        if await repo.exists(gitkeep_path):
            return
        await FileIndexService(self.db, repo_storage=repo).write(
            gitkeep_path, b"", updated_by=updated_by,
        )

    async def list_files(
        self,
        directory: str = "",
        recursive: bool = False,
    ) -> list[FileEntry]:
        """
        List files and folders in a directory.

        Queries file_index for code files and synthesizes folder entries.

        Args:
            directory: Directory path (empty for root)
            recursive: If True, return all files under directory

        Returns:
            List of FileEntry records (files and folders)
        """
        from src.services.editor.file_filter import is_excluded_path

        prefix = directory.rstrip("/") + "/" if directory else ""

        # Query file_index for all files under this prefix
        stmt = select(FileIndex).order_by(FileIndex.path)
        if prefix:
            stmt = stmt.where(FileIndex.path.startswith(prefix))

        result = await self.db.execute(stmt)
        all_entries = list(result.scalars().all())

        # Convert to FileEntry
        all_files = [
            FileEntry(
                path=fi.path,
                content_hash=fi.content_hash or "",
                size_bytes=len(fi.content.encode("utf-8")) if fi.content else 0,
                content_type="inode/directory" if fi.path.endswith("/") else "text/plain",
                updated_at=fi.updated_at,
            )
            for fi in all_entries
        ]

        if recursive:
            return [
                f for f in all_files
                if not is_excluded_path(f.path) and not f.path.endswith("/")
            ]

        # Synthesize direct children
        direct_children: dict[str, FileEntry] = {}
        seen_folders: set[str] = set()

        for file in all_files:
            if is_excluded_path(file.path):
                continue

            relative_path = file.path[len(prefix):] if prefix else file.path
            if not relative_path:
                continue

            slash_idx = relative_path.find("/")

            if slash_idx == -1:
                direct_children[file.path] = file
            elif slash_idx == len(relative_path) - 1:
                folder_name = relative_path.rstrip("/")
                direct_children[file.path] = file
                seen_folders.add(folder_name)
            else:
                folder_name = relative_path[:slash_idx]
                folder_path = f"{prefix}{folder_name}/"

                if folder_name not in seen_folders:
                    seen_folders.add(folder_name)
                    if folder_path not in direct_children:
                        direct_children[folder_path] = FileEntry(
                            path=folder_path,
                            content_type="inode/directory",
                        )

        return sorted(direct_children.values(), key=lambda f: f.path)
