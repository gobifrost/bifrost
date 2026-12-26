"""Shared business service for SDK ``config`` operations.

Single implementation used by both entry points:

- the HTTP handlers (``api/src/routers/cli.py::cli_*_config``) serving
  external SDK/CLI callers, and
- the same handlers reached by workflow and ``@service`` children over
  the worker-local engine socket
  (``api/src/services/execution/worker_sdk_http.py``).

Both paths share scope resolution input (an already-resolved ``org_id``),
the global+org cascade, external-user behavior, secret handling, type
coercion, audit attribution, and commit/cache ordering — so HTTP and
worker-local results are identical by construction.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared import access_checks
from src.services.authorization.enforce import external_credential_restrictions
from src.core.log_safety import log_safe
from src.models.contracts.cli import CLIConfigValue
from shared.scope_resolver import (
    RequestedScope,
    ScopeNotAllowed,
    UNSET,
    resolve_effective_scope,
)
from src.services.authorization.enforce import Caller, allows_permission, require_permission

import src.repositories.config as config_repo_module

logger = logging.getLogger(__name__)


class ScopeResolutionError(Exception):
    """SDK scope grammar/authorization failure with an HTTP-style status.

    Raised by :func:`resolve_sdk_scope` so the HTTP handler (422/403
    ``HTTPException``) and callers reached over the worker-local engine socket read the same status/detail.
    """

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


async def resolve_sdk_scope(
    scope: str | None,
    *,
    caller: Caller,
) -> UUID | None:
    """Shared scope grammar + authorization for SDK config reads.

    The caller's verified organization reach decides which target can be
    selected. ``None``/``""`` is UNSET, ``"global"`` is an explicit Global
    target, and a UUID selects that organization when it is in reach.

    Args:
        scope: Requested scope string from the request body / child frame.
        caller: Verified principal plus original-user authorization context.

    Returns:
        Organization UUID, or None for global scope.

    Raises:
        ScopeResolutionError: 422 for a malformed scope, 403 for a scope
            the caller may not use. Details match the historical messages.
    """
    if scope is None or scope == "":
        # Empty string preserved as "unset" for backwards compat with
        # CLI clients that pass `--scope ''` to mean "use my default."
        requested: RequestedScope = UNSET
    elif scope == "global":
        requested = None
    elif isinstance(scope, str):
        try:
            requested = UUID(scope)
        except ValueError:
            raise ScopeResolutionError(
                422,
                f"scope must be 'global', a UUID, or null; got {scope!r}",
            ) from None
    else:
        # Only reachable from a non-str, non-None scope (HTTP pydantic
        # coerces scope to str | None first, 422ing anything else).
        raise ScopeResolutionError(
            422,
            f"scope must be 'global', a UUID, or null; got {scope!r}",
        ) from None

    try:
        return resolve_effective_scope(
            caller=caller,
            requested_scope=requested,
        )
    except ScopeNotAllowed as e:
        raise ScopeResolutionError(403, str(e)) from None


async def get_sdk_config_value(
    session: AsyncSession,
    *,
    key: str,
    org_id: UUID | None,
    caller: Caller,
) -> CLIConfigValue | None:
    """Resolve one config value for an SDK caller.

    Args:
        session: Short-lived parent/HTTP database session.
        key: Configuration key to look up.
        org_id: Already-resolved effective scope (None for global).
        caller: Verified current authority. Direct external callers receive
            only organization values; runtime credentials retain the shared
            cascade, with named permission and Secrets checks below.

    Returns:
        The config value with its type, or None when the key is not set
        (the caller maps None to its default).
    """
    # Canonical SDK config load: one keyed read with the same global+org
    # cascade used by listing. This keeps hot ``config.get`` calls from
    # deserializing every configuration value in the organization.
    # An EXTERNAL portal caller gets org-only — no global tier — so a global
    # secret value is never returned (and never decrypted below). EXT-1 NEW-1.
    # NOTE: attribute access at call time (not a top-level from-import) keeps
    # the `src.repositories.config.ConfigRepository` seam patchable for both
    # entry points.
    require_permission(caller, "configs.read", org_id)
    repo = config_repo_module.ConfigRepository(
        session, org_id=org_id, is_superuser=True
    )
    entry = await repo.get_for_sdk(
        key, external=external_credential_restrictions(caller)
    )

    if entry is None:
        return None
    raw_value = entry.get("value")
    config_type = entry.get("type", "string")

    if config_type == "secret" and raw_value:
        from src.core.security import SECRET_PLACEHOLDER

        if not allows_permission(caller, "secrets.read", org_id):
            return CLIConfigValue(
                key=key,
                value=SECRET_PLACEHOLDER,
                config_type=config_type,
            )
        from src.core.security import decrypt_secret

        # ``allows_permission`` is the authorization gate for plaintext.
        # Record its successful decision without ever retaining the value.
        access_checks.note("secret", org_id, kind="config", name=key, enforced=True)

        try:
            raw_value = decrypt_secret(raw_value)
        except Exception:
            raw_value = None
    elif config_type == "json" and isinstance(raw_value, str):
        try:
            raw_value = json.loads(raw_value)
        except json.JSONDecodeError as e:
            # Stored value is not valid JSON — return raw string as fallback
            logger.debug(
                f"config {log_safe(key)} stored as json but failed to parse, returning raw: {log_safe(e)}"
            )
    elif config_type == "bool":
        raw_value = (
            str(raw_value).lower() == "true"
            if isinstance(raw_value, str)
            else bool(raw_value)
        )
    elif config_type == "int":
        try:
            raw_value = int(raw_value)
        except (ValueError, TypeError) as e:
            # Stored value isn't coercible to int — return raw value
            logger.debug(
                f"config {log_safe(key)} stored as int but failed to coerce, returning raw: {log_safe(e)}"
            )

    return CLIConfigValue(
        key=key,
        value=raw_value,
        config_type=config_type,
    )


async def get_sdk_config_dict(
    session: AsyncSession,
    *,
    key: str,
    org_id: UUID | None,
    caller: Caller,
) -> dict[str, Any] | None:
    """JSON-serializable form of :func:`get_sdk_config_value` for transports."""
    value = await get_sdk_config_value(
        session, key=key, org_id=org_id, caller=caller
    )
    if value is None:
        return None
    return value.model_dump()


def _classify_set_value(value: Any):
    """Split a set payload into (config_type, stored_value).

    Mirrors the historical HTTP handler exactly: dicts/lists become JSON;
    bools precede ints because ``bool`` subclasses ``int``. Secret values
    are handled before this helper and encrypted in the async service.
    """
    from src.models.enums import ConfigType as ConfigTypeEnum

    if isinstance(value, dict) or isinstance(value, list):
        return ConfigTypeEnum.JSON, value
    if isinstance(value, bool):
        return ConfigTypeEnum.BOOL, value
    if isinstance(value, int):
        return ConfigTypeEnum.INT, value
    return ConfigTypeEnum.STRING, value


async def set_sdk_config_value(
    session: AsyncSession,
    *,
    key: str,
    value: Any,
    is_secret: bool,
    org_id: UUID | None,
    caller: Caller,
) -> None:
    """Upsert one config value (HTTP handler and worker-local calls share this).

    Args:
        session: Short-lived parent/HTTP database session.
        key: Configuration key.
        value: JSON-serializable value (already JSON-decoded on the local
            path; validated by pydantic on the HTTP path).
        is_secret: Encrypt the stringified value before storage.
        org_id: Already-resolved effective scope (None for global).
        actor_email: Parent-derived actor email for the ``updated_by`` audit
            column (``Config.updated_by`` is non-nullable).

    Ordering matches the historical handler: DB commit first, then the
    best-effort cache upsert (org writes drop the merged hash; global
    writes HSET plus bump the global version).
    """
    require_permission(caller, "configs.readwrite", org_id)
    actor_email = caller.principal.email
    from src.models import Config as ConfigModel

    from src.services.config_values import new_config_row, unwrap, write_config_value

    now = datetime.now(timezone.utc)

    if is_secret:
        from src.models.enums import ConfigType as ConfigTypeEnum

        config_type, new_value = ConfigTypeEnum.SECRET, str(value)
    else:
        config_type, new_value = _classify_set_value(value)

    # Plain config keys only: integration config values belong to their
    # integration and are set through its mappings and defaults.
    stmt = select(ConfigModel).where(
        ConfigModel.key == key,
        ConfigModel.organization_id == org_id,
        ConfigModel.integration_id.is_(None),
    )
    result = await session.execute(stmt)
    existing = result.scalar_one_or_none()

    if existing:
        await write_config_value(session, existing, config_type=config_type, value=new_value)
        existing.updated_at = now
        existing.updated_by = actor_email
        row = existing
    else:
        row = await new_config_row(
            session,
            key=key,
            config_type=config_type,
            value=new_value,
            organization_id=org_id,
            created_at=now,
            updated_at=now,
            updated_by=actor_email,
        )
    stored_value = unwrap(row.value)

    await session.commit()

    try:
        from src.core.cache import upsert_config

        config_type_str = config_type.value
        await upsert_config(str(org_id) if org_id else None, key, stored_value, config_type_str)
    except ImportError as e:
        # cache module is optional in some deploys; DB write already committed
        logger.debug(f"cache module unavailable, skipping config cache upsert: {e}")

    logger.info("CLI set config %s", log_safe(key), extra={"user_id": caller.principal.user_id})


async def list_sdk_config_values(
    session: AsyncSession,
    *,
    org_id: UUID | None,
    caller: Caller,
) -> dict[str, Any]:
    """List merged config values with secrets redacted (shared by both paths).

    An EXTERNAL portal caller gets org-only (no global tier). Secret values
    are never decrypted here — they surface as ``"[SECRET]"`` exactly as
    the historical handler returned. JSON/bool/int coercion matches
    ``get_sdk_config_value`` (raw fallback when the stored value does not
    parse).
    """
    require_permission(caller, "configs.read", org_id)
    repo = config_repo_module.ConfigRepository(
        session, org_id=org_id, is_superuser=True
    )
    all_config = await repo.merged_for_sdk(external=external_credential_restrictions(caller))

    if not all_config:
        return {}

    config_dict: dict[str, Any] = {}
    for config_key, entry in all_config.items():
        raw_value = entry.get("value")
        config_type = entry.get("type", "string")

        if config_type == "secret":
            from src.core.security import SECRET_PLACEHOLDER

            config_dict[config_key] = SECRET_PLACEHOLDER
        elif config_type == "json" and isinstance(raw_value, str):
            try:
                config_dict[config_key] = json.loads(raw_value)
            except json.JSONDecodeError:
                config_dict[config_key] = raw_value
        elif config_type == "bool":
            config_dict[config_key] = (
                str(raw_value).lower() == "true"
                if isinstance(raw_value, str)
                else bool(raw_value)
            )
        elif config_type == "int":
            try:
                config_dict[config_key] = int(raw_value)
            except (ValueError, TypeError):
                config_dict[config_key] = raw_value
        else:
            config_dict[config_key] = raw_value

    return config_dict


async def delete_sdk_config_value(
    session: AsyncSession,
    *,
    key: str,
    org_id: UUID | None,
    caller: Caller,
) -> bool:
    """Delete one config value (shared by both paths).

    Returns False when the key is not set (both transports surface that as
    data, not an error). DB commit precedes the best-effort cache
    invalidation, matching the historical handler.
    """
    require_permission(caller, "configs.readwrite", org_id)
    from src.models import Config as ConfigModel

    stmt = select(ConfigModel).where(
        ConfigModel.key == key,
        ConfigModel.organization_id == org_id,
        ConfigModel.integration_id.is_(None),
    )
    result = await session.execute(stmt)
    config = result.scalar_one_or_none()

    if not config:
        return False

    await session.delete(config)
    await session.commit()

    try:
        from src.core.cache import invalidate_config

        await invalidate_config(str(org_id) if org_id else None, key)
    except ImportError as e:
        # cache module is optional; DB delete already committed
        logger.debug(f"cache module unavailable, skipping config cache invalidate: {e}")

    logger.info("CLI deleted config %s", log_safe(key), extra={"user_id": caller.principal.user_id})
    return True
