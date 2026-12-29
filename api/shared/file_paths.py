"""
File path resolution for the unified Files SDK.

All file operations (`read`, `write`, `list`, `delete`, `exists`, `signed-url`)
resolve their S3 keys through `resolve_s3_key()` here. One source of truth.

Layout:
    {location}/{scope}/{path}

Reserved (managed) locations:
    workspace -> _repo/{path}            (unscoped — platform codebase)
    uploads   -> uploads/{scope}/{path}  (form upload bucket)
    temp      -> _tmp/{scope}/{path}

Freeform (user-defined) locations:
    {name}    -> {name}/{scope}/{path}

`workspace` is the only unscoped location — it's conceptually a git repo
shared across orgs. Everything else requires scope. Scope semantics
(default-from-execution-context vs explicit override) are enforced upstream
in `bifrost._context.resolve_scope`.

Form-submission paths under `uploads/` are produced by `api/src/routers/forms.py`
as `{form_id}/{uuid}/{filename}` *relative to the location*; the resolver
prepends `uploads/{scope}/`. Existing form-upload references in storage that
predate this change live at `uploads/{form_id}/{uuid}/{filename}` (no scope
segment) and remain readable only via direct S3 access — they are not
addressable through the resolver.
"""

from __future__ import annotations

from uuid import UUID

from bifrost.file_locations import (
    BLOCKED_LOCATION_NAMES,
    FREEFORM_LOCATION_NAME_RE,
    RESERVED_LOCATIONS,
    validate_location_name,
)

__all__ = [
    "BLOCKED_LOCATION_NAMES",
    "FREEFORM_LOCATION_NAME_RE",
    "RESERVED_LOCATIONS",
    "validate_location_name",
    "resolve_s3_key",
    "validate_file_path",
    "scope_to_org_id",
]

WORKSPACE_PREFIX = "_repo/"
TEMP_PREFIX = "_tmp/"
UPLOADS_PREFIX = "uploads/"

def validate_file_path(path: str) -> None:
    if ".." in path.split("/"):
        raise ValueError(f"Invalid path: path traversal not allowed: {path}")
    if path.startswith("/"):
        raise ValueError(f"Invalid path: must be relative: {path}")
    segments = path.removesuffix("/").split("/") if path else []
    if any(segment in ("", ".") for segment in segments):
        raise ValueError("Invalid path: empty or dot segment")
    if "\\" in path or any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise ValueError("Invalid path: unsupported character")


def resolve_s3_key(location: str, scope: str | None, path: str) -> str:
    """Resolve `(location, scope, path)` to an S3 key.

    Raises:
        ValueError: invalid location name, traversal in path, or missing scope
            for a scoped location.
    """
    validate_location_name(location)
    validate_file_path(path)

    clean_path = path.lstrip("/")

    if location == "workspace":
        return f"{WORKSPACE_PREFIX}{clean_path}"

    if scope is None or scope == "":
        raise ValueError(f"Scope is required for location '{location}'.")

    if location == "uploads":
        return f"{UPLOADS_PREFIX}{scope}/{clean_path}"
    if location == "temp":
        return f"{TEMP_PREFIX}{scope}/{clean_path}"

    return f"{location}/{scope}/{clean_path}"


# Sentinel — returned by scope_to_org_id to signal "no metadata to write".
SCOPE_SKIP = object()


def scope_to_org_id(location: str, scope: str | None) -> "UUID | None | object":
    """Coerce a storage-scope string to the org UUID for FileMetadata rows.

    Returns:
        ``None``        — global (org IS NULL), and the unscoped workspace
        ``UUID(scope)`` — org-scoped row
        ``SCOPE_SKIP``  — no metadata row applies (missing or non-UUID scope)

    This is the NON-solution path. Solution rows use the install's org so
    the install UUID never ends up in organization_id (C2).
    """
    if location == "workspace":
        return None
    if scope is None:
        return SCOPE_SKIP
    if scope == "global":
        return None
    try:
        return UUID(scope)
    except ValueError:
        return SCOPE_SKIP
