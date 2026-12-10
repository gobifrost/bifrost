"""Issue and consume one-time credentials for ordinary Bifrost browser sessions."""

import re
from base64 import b64encode
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from shared.human_sessions import SessionTokens, prepare_human_session, stage_human_session
from shared.logo_processing import LOGO_THUMBNAIL_CONTENT_TYPE, LOGO_THUMBNAIL_MAX_BYTES
from shared.models import MagicLoginPresentation, MagicLoginSettings
from shared.resource_access import ResourceAccessResolver, ResourceKind
from src.config import get_settings
from src.core.database import get_db_context
from src.models.contracts.workflow_permissions import WorkflowPermissionMode
from src.models.orm.applications import Application
from src.models.orm.config import SystemConfig
from src.models.orm.magic_login import MagicLoginLink
from src.models.orm.organizations import Organization
from src.models.orm.users import User
from src.services.audit import emit_audit
from src.services.audit_context import ActorContext, current_actor
from src.services.authorization.enforce import Caller, privileged_user_ids, require_named_permission
from src.services.oauth_config_service import OAuthConfigService

ISSUE_LOGIN_LINKS = "users.issueloginlinks"
_SETTINGS_ID = UUID("c9337c84-ecbf-437f-acdc-593c819052e1")
_PATH = re.compile(r"/[A-Za-z0-9._~/-]*")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class MagicLoginUnavailable(ValueError):
    """The link or sign-in account is unavailable."""


@dataclass(frozen=True)
class IssuedMagicLogin:
    link: MagicLoginLink
    url: str


def magic_login_unavailable_reason() -> str | None:
    """Explain which deployment requirement prevents enabling direct sign-in."""
    settings = get_settings()
    origin = urlsplit(settings.public_url)
    valid_origin = (
        origin.hostname
        and origin.username is None
        and origin.path in {"", "/"}
        and not origin.query
        and not origin.fragment
    )
    if settings.environment in {"development", "testing"}:
        if valid_origin and origin.scheme in {"http", "https"} and origin.hostname in {"localhost", "127.0.0.1", "::1"}:
            return None
        return "Magic login links require a loopback origin in development and testing."
    if not valid_origin or origin.scheme != "https":
        return "Magic login links require an HTTPS public URL."
    if settings.mfa_enabled:
        return "This instance requires password MFA. Magic login links are unavailable."
    return None


async def get_magic_login_settings(db: AsyncSession) -> MagicLoginSettings:
    config = await db.get(SystemConfig, _SETTINGS_ID)
    return MagicLoginSettings(
        enabled=bool(config and config.value_json and config.value_json.get("enabled") is True),
        unavailable_reason=magic_login_unavailable_reason(),
    )


async def save_magic_login_settings(db: AsyncSession, enabled: bool, actor: str) -> None:
    statement = insert(SystemConfig).values(
        id=_SETTINGS_ID,
        category="authentication",
        key="magic_login",
        value_json={"enabled": enabled},
        created_by=actor,
        updated_by=actor,
    )
    await db.execute(statement.on_conflict_do_update(
        index_elements=[SystemConfig.id],
        set_={
            "value_json": statement.excluded.value_json,
            "updated_at": func.now(),
            "updated_by": actor,
        },
    ))


async def is_magic_login_enabled(db: AsyncSession) -> bool:
    policy = await get_magic_login_settings(db)
    return policy.enabled and policy.unavailable_reason is None


def validate_redirect_path(path: str) -> str:
    if (
        len(path) > 1024
        or not _PATH.fullmatch(path)
        or path.startswith("//")
        or any(segment in {".", ".."} for segment in path.split("/"))
        or path in {"/auth", "/api"}
        or path.startswith(("/auth/", "/api/"))
    ):
        raise ValueError("Use a Bifrost page path such as /apps/altus")
    return path


def require_issuer(caller: Caller, organization_id: UUID) -> Caller:
    principal = caller.principal
    runtime = principal.runtime_authority
    if principal.embed or principal.workload_credential_id or principal.impersonation_session_id:
        raise MagicLoginUnavailable("A signed-in user or explicitly approved workflow is required")

    if runtime is None:
        if principal.auth_session_id is None:
            raise MagicLoginUnavailable("A signed-in user is required")
    elif (
        runtime.kind != "workflow_execution"
        or not runtime.run_user.is_active
        or runtime.run_user.identity_kind not in {None, "custom"}
        or (runtime.run_user.identity_kind == "custom" and runtime.run_user.home != organization_id)
        or runtime.organization_id != organization_id
        or runtime.acting_user_id != runtime.run_user.user_id
        or runtime.powers is None
        or runtime.powers.mode != WorkflowPermissionMode.RESTRICTED
        or not any(grant.permission == ISSUE_LOGIN_LINKS for grant in runtime.powers.grants)
    ):
        raise MagicLoginUnavailable("The workflow needs explicit Issue Login Links approval in this organization")

    # Workflow powers can never substitute for the run user's own role.
    actor = Caller(replace(principal, runtime_authority=None), caller.ctx)
    require_named_permission(actor, ISSUE_LOGIN_LINKS, organization_id)
    return actor


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


async def _eligible(db: AsyncSession, user: User, organization_id: UUID) -> bool:
    org = await db.get(Organization, organization_id)
    return (
        user.is_active
        and user.is_verified
        and not user.is_system
        and user.identity_kind is None
        and not user.is_superuser
        and not user.mfa_enabled
        and user.mfa_enforced_at is None
        and user.organization_id == organization_id
        and org is not None
        and org.is_active
        and user.id not in await privileged_user_ids(db, [user.id])
        and await OAuthConfigService(db).is_password_allowed_for(user)
    )


async def _resolve_branding_app(
    db: AsyncSession, caller: Caller, organization_id: UUID, slug: str,
) -> Application:
    app = await db.scalar(
        select(Application).where(
            Application.slug == slug,
            or_(Application.organization_id == organization_id, Application.organization_id.is_(None)),
        )
        .order_by(Application.organization_id.is_(None), Application.id)
        .limit(1)
        .with_for_update(read=True)
    )
    if app is None or not await ResourceAccessResolver(db, caller).can_read(
        ResourceKind.APP, app, selected_organization_id=organization_id,
    ):
        raise MagicLoginUnavailable("Branding app is unavailable")
    return app


async def issue_magic_login(
    db: AsyncSession, caller: Caller, user_id: UUID, redirect_path: str, expires_in: int,
    *, display_name: str | None = None, branding_app_slug: str | None = None,
) -> IssuedMagicLogin:
    target = await db.get(User, user_id, with_for_update=True)
    if target is None or target.organization_id is None:
        raise MagicLoginUnavailable("User is unavailable")
    actor = require_issuer(caller, target.organization_id)
    if not await _eligible(db, target, target.organization_id):
        raise MagicLoginUnavailable("User is unavailable")
    redirect_path = validate_redirect_path(redirect_path)
    branding_app = (
        await _resolve_branding_app(db, actor, target.organization_id, branding_app_slug)
        if branding_app_slug is not None else None
    )
    raw = token_urlsafe(32)
    link = MagicLoginLink(
        user_id=target.id,
        organization_id=target.organization_id,
        email=target.email,
        token_digest=_digest(raw),
        redirect_path=redirect_path,
        display_name=display_name,
        branding_app_id=branding_app.id if branding_app is not None else None,
        expires_at=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
    )
    db.add(link)
    await db.flush()
    await emit_audit(
        db, "auth.magic_link.issued", resource_type="user", resource_id=target.id,
        details={"link_id": str(link.id)},
    )
    url = f"{get_settings().public_url.rstrip('/')}/auth/magic-link#token={raw}"
    return IssuedMagicLogin(link, url)


async def read_magic_login_presentation(db: AsyncSession, raw: str) -> MagicLoginPresentation:
    """Read only the confirmation copy and safe logo for a live credential."""
    if not _TOKEN.fullmatch(raw):
        return MagicLoginPresentation()
    row = (
        await db.execute(
            select(
                MagicLoginLink.display_name, Application.name,
                Application.logo_thumbnail_data, Application.logo_thumbnail_content_type,
            )
            .outerjoin(
                Application,
                (MagicLoginLink.branding_app_id == Application.id)
                & or_(
                    Application.organization_id == MagicLoginLink.organization_id,
                    Application.organization_id.is_(None),
                ),
            )
            .where(
                MagicLoginLink.token_digest == _digest(raw),
                MagicLoginLink.revoked_at.is_(None),
                MagicLoginLink.consumed_at.is_(None),
                MagicLoginLink.expires_at > datetime.now(timezone.utc),
            )
        )
    ).one_or_none()
    if row is None:
        return MagicLoginPresentation()
    display_name, app_name, logo, content_type = row
    if app_name:
        app_name = "".join(character for character in app_name if character.isprintable()).strip()
    app_logo_webp = None
    if logo and len(logo) <= LOGO_THUMBNAIL_MAX_BYTES and content_type == LOGO_THUMBNAIL_CONTENT_TYPE:
        app_logo_webp = b64encode(logo).decode("ascii")
    return MagicLoginPresentation(display_name=display_name, app_name=app_name or None, app_logo_webp=app_logo_webp)


async def redeem_magic_login(db: AsyncSession, raw: str) -> tuple[SessionTokens, str, User]:
    if not _TOKEN.fullmatch(raw):
        raise MagicLoginUnavailable()

    digest = _digest(raw)
    async with get_db_context() as preflight:
        user_id = await preflight.scalar(
            select(MagicLoginLink.user_id).where(
                MagicLoginLink.token_digest == digest,
                MagicLoginLink.revoked_at.is_(None),
                MagicLoginLink.consumed_at.is_(None),
                MagicLoginLink.expires_at > datetime.now(timezone.utc),
            )
        )
    if user_id is None:
        raise MagicLoginUnavailable()
    candidate = await prepare_human_session(user_id)
    user = await db.get(User, user_id, with_for_update=True)
    link = await db.scalar(
        select(MagicLoginLink).where(MagicLoginLink.token_digest == digest).with_for_update()
    )
    now = datetime.now(timezone.utc)
    if (
        link is None or user is None or link.consumed_at is not None
        or link.revoked_at is not None or link.expires_at <= now or link.email != user.email
        or not await _eligible(db, user, link.organization_id)
    ):
        raise MagicLoginUnavailable()

    tokens = await stage_human_session(db, candidate)
    link.consumed_at = now
    user.last_login = now
    actor = current_actor() or ActorContext(user_id=None, organization_id=None)
    await emit_audit(
        db, "auth.magic_link.redeemed", resource_type="user", resource_id=user.id,
        details={"link_id": str(link.id)},
        actor_override=replace(
            actor, user_id=user.id, organization_id=user.organization_id, email=user.email, name=user.name,
        ),
    )
    return tokens, link.redirect_path, user


async def revoke_magic_login(db: AsyncSession, caller: Caller, link_id: UUID) -> None:
    link = await db.get(MagicLoginLink, link_id, with_for_update=True)
    if link is None:
        raise MagicLoginUnavailable("Link is unavailable")
    require_issuer(caller, link.organization_id)
    if link.consumed_at is None and link.revoked_at is None:
        link.revoked_at = datetime.now(timezone.utc)
        await emit_audit(
            db, "auth.magic_link.revoked", resource_type="user", resource_id=link.user_id,
            details={"link_id": str(link.id)},
        )
