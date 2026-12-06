"""Deployment-owned OAuth workload assertion source registry.

The registry and assertion files are deliberately outside Bifrost storage.  This
module is for trusted API/runtime processes that mount the deployment-owned
directory; workflow containers must not mount it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import stat
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import httpx


ASSERTION_DIRECTORY_ENV = "BIFROST_OAUTH_ASSERTION_DIRECTORY"
_REGISTRY_FILENAME = "registry.json"
_GLOBAL_TARGET = "GLOBAL"
_MAX_REGISTRY_BYTES = 256 * 1024
_MAX_ASSERTION_BYTES = 64 * 1024
_MAX_TOKEN_TTL_SECONDS = 24 * 60 * 60
_SOURCE_ID = re.compile(r"[a-z][a-z0-9-]{0,63}")
_TARGET_KIND = re.compile(r"[a-z][a-z0-9_]{0,63}")
_SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5B\x5D-\x7E]+")


class AssertionSourceError(ValueError):
    """A safe error that may cross an OAuth connection boundary."""


class _RegistryError(ValueError):
    """Internal validation failure; never expose deployment configuration."""


class _CredentialFileError(ValueError):
    """Internal assertion-file failure; never expose the mounted path."""


@dataclass(frozen=True, slots=True)
class AssertionSource:
    """The safe, connection-facing metadata for a registered assertion source."""

    id: str
    name: str
    client_id: str
    token_endpoint: str
    scope: str
    resource_url: str | None
    _assertion_file: str = field(repr=False)
    _allowed_targets: frozenset[tuple[str, str]] = field(repr=False)

    def allows(self, organization_id: object | None, kind: str) -> bool:
        """Return whether this source is explicitly eligible for this consumer."""
        if not isinstance(kind, str):
            return False
        target_organization = _GLOBAL_TARGET if organization_id is None else str(organization_id)
        if target_organization.casefold() == _GLOBAL_TARGET.casefold():
            target_organization = _GLOBAL_TARGET
        return (target_organization, kind) in self._allowed_targets


def load_sources() -> dict[str, AssertionSource]:
    """Read and validate the deployment-owned ``registry.json`` on every call."""
    if not os.environ.get(ASSERTION_DIRECTORY_ENV):
        return {}
    try:
        root = _credential_root()
        payload = _read_regular_file(root, _REGISTRY_FILENAME, _MAX_REGISTRY_BYTES)
        parsed = json.loads(payload.decode("utf-8"))
        return _parse_registry(parsed)
    except _RegistryError:
        raise AssertionSourceError("Assertion source registry is invalid") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, _CredentialFileError):
        raise AssertionSourceError("Assertion source registry is unavailable") from None


async def exchange_assertion(source: AssertionSource) -> dict[str, Any]:
    """Exchange the currently projected assertion for a token at its approved URL.

    The source is reloaded by ID before each exchange so deployment changes and
    removals take effect without process restart.  Errors intentionally omit
    provider bodies, endpoints, assertion values, and mounted filesystem paths.
    """
    current = load_sources().get(source.id)
    if current is None or current != source:
        raise AssertionSourceError("Assertion source is unavailable")

    try:
        assertion = _read_regular_file(
            _credential_root(), current._assertion_file, _MAX_ASSERTION_BYTES,
        ).decode("utf-8").strip()
    except (OSError, UnicodeDecodeError, _CredentialFileError):
        raise AssertionSourceError("Assertion credential is unavailable") from None
    if not assertion or any(char.isspace() or ord(char) < 32 for char in assertion):
        raise AssertionSourceError("Assertion credential is unavailable")

    form = {
        "grant_type": "client_credentials",
        "client_id": current.client_id,
        "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        "client_assertion": assertion,
    }
    if current.scope:
        form["scope"] = current.scope
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=10.0) as client:
            response = await client.post(current.token_endpoint, data=form)
    except httpx.HTTPError:
        raise AssertionSourceError("Identity provider token request failed") from None

    if response.is_redirect:
        raise AssertionSourceError("Identity provider token request was redirected")
    if 400 <= response.status_code < 500:
        raise AssertionSourceError("Identity provider rejected the assertion")
    if response.status_code < 200 or response.status_code >= 300:
        raise AssertionSourceError("Identity provider token request failed")

    try:
        token_data = response.json()
    except (ValueError, UnicodeDecodeError):
        raise AssertionSourceError("Identity provider token response is invalid") from None
    if not isinstance(token_data, dict):
        raise AssertionSourceError("Identity provider token response is invalid")

    access_token = token_data.get("access_token")
    expires_in = token_data.get("expires_in")
    if (
        not isinstance(access_token, str)
        or not access_token
        or not isinstance(expires_in, int)
        or isinstance(expires_in, bool)
        or not 1 <= expires_in <= _MAX_TOKEN_TTL_SECONDS
    ):
        raise AssertionSourceError("Identity provider token response is invalid")

    return {
        "access_token": access_token,
        "expires_at": datetime.now(timezone.utc) + timedelta(seconds=expires_in),
    }


def _credential_root() -> Path:
    directory = os.environ.get(ASSERTION_DIRECTORY_ENV)
    if not directory:
        raise _CredentialFileError
    configured_root = Path(directory)
    if not configured_root.is_absolute():
        raise _CredentialFileError
    try:
        root = configured_root.resolve(strict=True)
    except OSError as exc:
        raise _CredentialFileError from exc
    if not root.is_dir():
        raise _CredentialFileError
    return root


def _read_regular_file(root: Path, relative_path: str, maximum_bytes: int) -> bytes:
    """Read a bounded regular file after resolving projected-volume symlinks."""
    try:
        relative = Path(relative_path)
    except (TypeError, ValueError) as exc:
        raise _CredentialFileError from exc
    if (
        not relative_path
        or not relative.parts
        or relative.is_absolute()
        or any(part in {"", ".", ".."} for part in relative.parts)
    ):
        raise _CredentialFileError

    try:
        resolved = (root / relative).resolve(strict=True)
        resolved.relative_to(root)
        descriptor = os.open(resolved, os.O_RDONLY | os.O_CLOEXEC)
    except (OSError, ValueError) as exc:
        raise _CredentialFileError from exc
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > maximum_bytes:
            raise _CredentialFileError
        content = os.read(descriptor, maximum_bytes + 1)
    except OSError as exc:
        raise _CredentialFileError from exc
    finally:
        os.close(descriptor)
    if len(content) > maximum_bytes:
        raise _CredentialFileError
    return content


def _parse_registry(payload: object) -> dict[str, AssertionSource]:
    if not isinstance(payload, dict) or set(payload) != {"sources"}:
        raise _RegistryError
    entries = payload.get("sources")
    if not isinstance(entries, list):
        raise _RegistryError

    sources: dict[str, AssertionSource] = {}
    for entry in entries:
        source = _parse_source(entry)
        if source.id in sources:
            raise _RegistryError
        sources[source.id] = source
    return sources


def _parse_source(entry: object) -> AssertionSource:
    required_keys = {
        "id", "name", "file", "client_id", "token_endpoint", "allowed_targets",
    }
    optional_keys = {"resource_url", "scope"}
    if (
        not isinstance(entry, dict)
        or not required_keys <= set(entry) <= required_keys | optional_keys
    ):
        raise _RegistryError
    source_id = _required_string(entry, "id")
    if not _SOURCE_ID.fullmatch(source_id):
        raise _RegistryError
    name = _required_string(entry, "name")
    if len(name) > 128 or any(ord(char) < 32 for char in name):
        raise _RegistryError
    assertion_file = _required_string(entry, "file")
    _validate_relative_file(assertion_file)
    client_id = _required_string(entry, "client_id")
    if (
        len(client_id) > 255
        or not client_id.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in client_id)
    ):
        raise _RegistryError
    token_endpoint = _https_url(_required_string(entry, "token_endpoint"))
    if len(token_endpoint) > 500:
        raise _RegistryError
    scope = _oauth_scope(entry.get("scope", ""))
    targets = _parse_targets(entry.get("allowed_targets"))
    resource_url = _resource_url(entry.get("resource_url"))
    if any(kind == "mcp" for _, kind in targets) and resource_url is None:
        raise _RegistryError
    return AssertionSource(
        id=source_id,
        name=name,
        client_id=client_id,
        token_endpoint=token_endpoint,
        scope=scope,
        resource_url=resource_url,
        _assertion_file=assertion_file,
        _allowed_targets=targets,
    )


def _required_string(entry: dict[str, object], key: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value:
        raise _RegistryError
    return value


def _validate_relative_file(value: str) -> None:
    try:
        path = Path(value)
    except ValueError as exc:
        raise _RegistryError from exc
    if (
        not path.parts
        or path.is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise _RegistryError


def _canonical_uuid(value: str) -> str:
    try:
        parsed = UUID(value)
    except (TypeError, ValueError, AttributeError) as exc:
        raise _RegistryError from exc
    if str(parsed) != value:
        raise _RegistryError
    return value


def _oauth_scope(value: object) -> str:
    if not isinstance(value, str) or len(value) > 1024:
        raise _RegistryError
    if value and not all(_SCOPE_TOKEN.fullmatch(token) for token in value.split(" ")):
        raise _RegistryError
    return value


def _resource_url(value: object) -> str | None:
    return None if value is None else _https_url(value)


def _https_url(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value)
        or "\\" in value
        or "#" in value
    ):
        raise _RegistryError
    try:
        parsed = urlsplit(value)
        port = parsed.port
        transport_url = httpx.URL(value)
    except (ValueError, httpx.InvalidURL) as exc:
        raise _RegistryError from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or port == 0
        or not transport_url.host
    ):
        raise _RegistryError
    return value


def _parse_targets(value: object) -> frozenset[tuple[str, str]]:
    if not isinstance(value, list) or not value:
        raise _RegistryError
    targets: set[tuple[str, str]] = set()
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {"organization_id", "kind"}:
            raise _RegistryError
        organization_id = entry.get("organization_id")
        kind = entry.get("kind")
        if not isinstance(organization_id, str) or not isinstance(kind, str):
            raise _RegistryError
        canonical_organization = (
            _GLOBAL_TARGET
            if organization_id == _GLOBAL_TARGET
            else _canonical_uuid(organization_id)
        )
        if not _TARGET_KIND.fullmatch(kind):
            raise _RegistryError
        target = (canonical_organization, kind)
        if target in targets:
            raise _RegistryError
        targets.add(target)
    return frozenset(targets)
