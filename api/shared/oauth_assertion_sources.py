"""Read and exchange OAuth workload JWTs mounted on the trusted API."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from itertools import islice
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
_GLOBAL_TARGET = "GLOBAL"
_MAX_ASSERTION_BYTES = 64 * 1024
_MAX_TOKEN_TTL_SECONDS = 24 * 60 * 60
_SOURCE_ID = re.compile(r"[a-z][a-z0-9-]{0,63}")
_JWT = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_SCOPE_TOKEN = re.compile(r"[\x21\x23-\x5B\x5D-\x7E]+")


class AssertionSourceError(ValueError):
    """A safe error that may cross an OAuth connection boundary."""


class AssertionConfigurationError(ValueError):
    """An invalid workload identity profile."""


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


@dataclass(frozen=True, slots=True)
class MountedAssertion:
    file: str
    issuer: str | None
    subject: str | None
    client_id_hint: str | None = None
    token_endpoint_hint: str | None = None
    audience: str | list[str] | None = None


def discover_mounted_assertions() -> list[MountedAssertion]:
    """Find compact JWTs in the dedicated API mount, including projected symlinks."""
    try:
        root = _credential_root()
    except _CredentialFileError:
        return []

    discovered: list[MountedAssertion] = []
    projection = _automatic_projection()
    if projection is not None:
        candidate = _describe_mount(root, projection.name)
        return [candidate] if candidate is not None else []

    remaining = 256

    def scan(directory: Path, depth: int) -> None:
        nonlocal remaining
        try:
            with os.scandir(directory) as entries:
                visible = sorted(islice(entries, min(remaining, 64)), key=lambda entry: entry.name)
            remaining -= len(visible)
            for entry in visible:
                if len(discovered) >= 64:
                    return
                if entry.name.startswith("."):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if depth < 2 and remaining > 0:
                        scan(Path(entry.path), depth + 1)
                    continue
                candidate = _describe_mount(root, Path(entry.path).relative_to(root).as_posix())
                if candidate is not None:
                    discovered.append(candidate)
        except OSError:
            return

    scan(root, 0)
    return discovered


def _describe_mount(root: Path, file: str) -> MountedAssertion | None:
    claims = _mounted_claims(root, file)
    if claims is None:
        return None
    client_id, endpoint = _entra_projection_hints(root, file)
    return MountedAssertion(
        file=file,
        issuer=_display_claim(claims.get("iss")),
        subject=_display_claim(claims.get("sub")),
        client_id_hint=client_id,
        token_endpoint_hint=endpoint,
        audience=_audience_claim(claims.get("aud")),
    )


def _automatic_projection() -> Path | None:
    if os.environ.get(ASSERTION_DIRECTORY_ENV):
        return None
    projected = Path(os.environ.get("AZURE_FEDERATED_TOKEN_FILE", ""))
    return projected if projected.is_absolute() and projected.name else None


def is_mounted_assertion(file: str) -> bool:
    try:
        return _mounted_claims(_credential_root(), file) is not None
    except _CredentialFileError:
        return False


def _mounted_claims(root: Path, file: str) -> dict[str, Any] | None:
    """Read unverified claims for setup hints only. The provider verifies the JWT."""
    try:
        token = _read_regular_file(root, file, _MAX_ASSERTION_BYTES).decode("ascii").strip()
        if not _JWT.fullmatch(token):
            return None
        payload = token.split(".")[1]
        parsed = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, OSError, _CredentialFileError):
        return None


def _display_claim(value: object) -> str | None:
    if isinstance(value, str) and value.isprintable():
        return value[:512]
    return None


def _audience_claim(value: object) -> str | list[str] | None:
    """Return only compact, printable audience hints from an unverified JWT."""
    if isinstance(value, str):
        return _display_claim(value)
    if isinstance(value, list):
        audiences = [
            claim for item in value[:16]
            if (claim := _display_claim(item)) is not None
        ]
        return audiences or None
    return None


def _entra_projection_hints(root: Path, file: str) -> tuple[str | None, str | None]:
    projected_file = os.environ.get("AZURE_FEDERATED_TOKEN_FILE")
    if not projected_file or Path(projected_file).name != Path(file).name:
        return None, None
    try:
        if Path(projected_file).parent.resolve(strict=True) / Path(projected_file).name != root / file:
            return None, None
    except OSError:
        return None, None
    client_id = _display_claim(os.environ.get("AZURE_CLIENT_ID"))
    tenant_id = os.environ.get("AZURE_TENANT_ID")
    authority = os.environ.get("AZURE_AUTHORITY_HOST")
    if not tenant_id or not authority:
        return client_id, None
    try:
        endpoint = _https_url(f"{authority.rstrip('/')}/{_canonical_uuid(tenant_id)}/oauth2/v2.0/token")
    except AssertionConfigurationError:
        return client_id, None
    return client_id, endpoint


async def exchange_assertion(source: AssertionSource) -> dict[str, Any]:
    """Read the current mounted JWT and send it only to its approved endpoint."""
    try:
        assertion = _read_regular_file(
            _credential_root(), source._assertion_file, _MAX_ASSERTION_BYTES,
        ).decode("utf-8").strip()
    except (OSError, UnicodeDecodeError, _CredentialFileError):
        raise AssertionSourceError("Assertion credential is unavailable") from None
    if not assertion or any(char.isspace() or ord(char) < 32 for char in assertion):
        raise AssertionSourceError("Assertion credential is unavailable")

    form = {
        "grant_type": "client_credentials",
        "client_id": source.client_id,
        "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer",
        "client_assertion": assertion,
    }
    if source.scope:
        form["scope"] = source.scope
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=10.0) as client:
            response = await client.post(source.token_endpoint, data=form)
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
    projection = _automatic_projection()
    if directory:
        configured_root = Path(directory)
    elif projection is not None:
        configured_root = projection.parent
    else:
        raise _CredentialFileError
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
    projection = _automatic_projection()
    if projection is not None and relative_path != projection.name:
        raise _CredentialFileError
    try:
        relative = Path(relative_path)
    except (TypeError, ValueError) as exc:
        raise _CredentialFileError from exc
    if (
        not relative_path
        or not relative.parts
        or relative.is_absolute()
        or any(not part or part.startswith(".") for part in relative_path.split("/"))
    ):
        raise _CredentialFileError

    try:
        resolved = (root / relative).resolve(strict=True)
        resolved.relative_to(root)
        descriptor = os.open(resolved, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOFOLLOW)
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


def parse_assertion_source(entry: object) -> AssertionSource:
    required_keys = {
        "id", "name", "file", "client_id", "token_endpoint", "allowed_targets",
    }
    optional_keys = {"resource_url", "scope"}
    if (
        not isinstance(entry, dict)
        or not required_keys <= set(entry) <= required_keys | optional_keys
    ):
        raise AssertionConfigurationError
    source_id = _required_string(entry, "id")
    if not _SOURCE_ID.fullmatch(source_id):
        raise AssertionConfigurationError
    name = _required_string(entry, "name")
    if len(name) > 128 or any(ord(char) < 32 for char in name):
        raise AssertionConfigurationError
    assertion_file = _required_string(entry, "file")
    _validate_relative_file(assertion_file)
    client_id = _required_string(entry, "client_id")
    if (
        len(client_id) > 255
        or not client_id.strip()
        or any(ord(char) < 32 or ord(char) == 127 for char in client_id)
    ):
        raise AssertionConfigurationError
    token_endpoint = _https_url(_required_string(entry, "token_endpoint"))
    if len(token_endpoint) > 500:
        raise AssertionConfigurationError
    scope = _oauth_scope(entry.get("scope", ""))
    targets = _parse_targets(entry.get("allowed_targets"))
    resource_url = _resource_url(entry.get("resource_url"))
    if any(kind == "mcp" for _, kind in targets) and resource_url is None:
        raise AssertionConfigurationError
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
        raise AssertionConfigurationError
    return value


def _validate_relative_file(value: str) -> None:
    try:
        path = Path(value)
    except ValueError as exc:
        raise AssertionConfigurationError from exc
    if (
        not path.parts
        or path.is_absolute()
        or any(not part or part.startswith(".") for part in value.split("/"))
    ):
        raise AssertionConfigurationError


def _canonical_uuid(value: str) -> str:
    try:
        parsed = UUID(value)
    except (TypeError, ValueError, AttributeError) as exc:
        raise AssertionConfigurationError from exc
    if str(parsed) != value:
        raise AssertionConfigurationError
    return value


def _oauth_scope(value: object) -> str:
    if not isinstance(value, str) or len(value) > 1024:
        raise AssertionConfigurationError
    if value and not all(_SCOPE_TOKEN.fullmatch(token) for token in value.split(" ")):
        raise AssertionConfigurationError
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
        raise AssertionConfigurationError
    try:
        parsed = urlsplit(value)
        port = parsed.port
        transport_url = httpx.URL(value)
    except (ValueError, httpx.InvalidURL) as exc:
        raise AssertionConfigurationError from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or port == 0
        or not transport_url.host
    ):
        raise AssertionConfigurationError
    return value


def _parse_targets(value: object) -> frozenset[tuple[str, str]]:
    if not isinstance(value, list) or not value:
        raise AssertionConfigurationError
    targets: set[tuple[str, str]] = set()
    for entry in value:
        if not isinstance(entry, dict) or set(entry) != {"organization_id", "kind"}:
            raise AssertionConfigurationError
        organization_id = entry.get("organization_id")
        kind = entry.get("kind")
        if not isinstance(organization_id, str) or not isinstance(kind, str):
            raise AssertionConfigurationError
        canonical_organization = (
            _GLOBAL_TARGET
            if organization_id == _GLOBAL_TARGET
            else _canonical_uuid(organization_id)
        )
        if kind not in {"integration", "mcp"}:
            raise AssertionConfigurationError
        target = (canonical_organization, kind)
        if target in targets:
            raise AssertionConfigurationError
        targets.add(target)
    return frozenset(targets)
