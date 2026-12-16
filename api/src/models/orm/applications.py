"""
Application ORM model.

Represents applications with:
- applications: metadata, access control, published_snapshot
- Files stored in S3 via file_index (not in database tables)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, JSON, LargeBinary, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from src.models.enums import AppAccessLevel
from src.models.orm.base import Base

if TYPE_CHECKING:
    from src.models.orm.app_embed_secrets import AppEmbedSecret
    from src.models.orm.app_roles import AppRole
    from src.models.orm.organizations import Organization


# Execution-resolution entity — access via ApplicationRepository (OrgScopedRepository).
# See api/src/repositories/README.md.
class Application(Base):
    """Application entity for App Builder.

    Applications hold app metadata. Files are stored in S3 at
    _repo/{repo_path}/ paths, indexed in file_index table.

    - organization_id = NULL: Global application (platform-wide)
    - organization_id = UUID: Organization-scoped application
    """

    __tablename__ = "applications"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), nullable=False)
    # Legacy inline apps and Solution-owned apps have source in the workspace.
    # Independently deployed v2 apps deliberately do not: their source only
    # exists on the developer's machine and as transient deploy input.
    repo_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    organization_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), default=None
    )

    # Solution scoping - NULL means ad-hoc _repo/ entity. NOT NULL = solution-
    # managed (read-only on platform). See solutions.py / success-criteria §3.2.
    solution_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("solutions.id", ondelete="CASCADE"),
        nullable=True,
        default=None,
        index=True,
    )

    # Publish history
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)

    # Published snapshot: {path: content_hash} mapping from file_index
    # NULL = never published, empty dict = published with no files
    published_snapshot: Mapped[dict | None] = mapped_column(
        JSON, default=None, nullable=True
    )

    # Independent v2 deployments are immutable, versioned artifacts. Switching
    # this pointer after a complete upload makes activation atomic and leaves
    # the previous deployment live if a build or upload fails.
    active_deployment_id: Mapped[UUID | None] = mapped_column(nullable=True)
    deployed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None, nullable=True
    )
    sdk_package_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sdk_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sdk_contract_version: Mapped[int | None] = mapped_column(nullable=True)
    # Null identifies SDK code compiled into the App. Hosted bindings select a
    # public SDK API major; the implementation itself follows the instance.
    sdk_binding_api_major: Mapped[int | None] = mapped_column(nullable=True)
    sdk_built_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Access control (follows same pattern as forms)
    access_level: Mapped[str] = mapped_column(
        String(20), default=AppAccessLevel.AUTHENTICATED, server_default="'authenticated'"
    )

    # Render model: 'inline_v1' (legacy — app renders inline inside the platform
    # React tree, SDK via globalThis) | 'standalone_v2' (own createRoot + router +
    # the bifrost SDK as a real import). See the v2 app model spec.
    app_model: Mapped[str] = mapped_column(
        String(20), default="inline_v1", server_default="inline_v1"
    )

    # Metadata
    description: Mapped[str | None] = mapped_column(Text, default=None)
    dependencies: Mapped[dict | None] = mapped_column(JSON, default=None, nullable=True)
    # Explicit local templates a standalone App may use for personal connections.
    # Solution-owned Apps derive their requirements from the portable Solution
    # declarations instead, keyed by the persisted portable app IDs.
    connection_requirements: Mapped[list[dict]] = mapped_column(
        JSON, default=list, server_default="[]", nullable=False
    )
    icon: Mapped[str | None] = mapped_column(String(50), default=None)
    logo_data: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    logo_content_type: Mapped[str | None] = mapped_column(String(50), default=None)
    logo_thumbnail_data: Mapped[bytes | None] = mapped_column(LargeBinary, default=None)
    logo_thumbnail_content_type: Mapped[str | None] = mapped_column(String(50), default=None)
    logo_thumbnail_version: Mapped[str | None] = mapped_column(String(64), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), server_default=text("NOW()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=text("NOW()"),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    created_by: Mapped[str | None] = mapped_column(String(255), default=None)

    # Relationships
    organization: Mapped["Organization | None"] = relationship(
        "Organization", back_populates="applications"
    )
    roles: Mapped[list["AppRole"]] = relationship(
        "AppRole", cascade="all, delete-orphan", passive_deletes=True
    )
    embed_secrets: Mapped[list["AppEmbedSecret"]] = relationship(
        "AppEmbedSecret", back_populates="application", cascade="all, delete-orphan", passive_deletes=True
    )

    __table_args__ = (
        Index("ix_applications_organization_id", "organization_id"),
        # Global unique index on slug handled in migration
    )

    @property
    def is_published(self) -> bool:
        """Whether the app is live/openable.

        standalone_v2 apps have no publish concept: Solution-owned apps are
        launchable after their Solution deploy, while independently managed
        apps are launchable after their first App deploy. ``is_published`` is a
        compatibility field for existing launch gates. For inline_v1 it still
        means "published at least once" (a published_snapshot exists).
        """
        if self.app_model == "standalone_v2":
            # Solution deployments still use the original unversioned artifact
            # path. Detached apps become launchable only after app deploy.
            return self.solution_id is not None or self.active_deployment_id is not None
        return self.published_snapshot is not None

    @property
    def has_unpublished_changes(self) -> bool:
        """Check if there are unpublished changes in the draft.

        TODO: Compare current file_index state vs published_snapshot to detect
        actual changes. For now, always return True if published (conservative).
        """
        # v2 has no draft/publish duality → never "unpublished changes".
        if self.app_model == "standalone_v2":
            return False
        if self.published_snapshot is None:
            return True  # Never published, so there are "unpublished" changes
        # Conservative: assume changes exist. A more precise check would
        # compare file_index entries for apps/{slug}/ against the snapshot.
        return True

    @property
    def repo_prefix(self) -> str:
        """Return the repo path prefix for this app, with trailing slash."""
        if self.repo_path is None:
            raise ValueError("This app has no server-side source path")
        return f"{self.repo_path.rstrip('/')}/"
