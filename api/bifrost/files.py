"""
File management SDK for Bifrost.

Provides async Python API for file operations with two storage modes:
- local: Local filesystem (CWD, /tmp/bifrost/temp, /tmp/bifrost/uploads)
- cloud: S3 storage (default)

Location options:
- "workspace": Persistent workspace files (CWD in local mode, _repo/ in cloud mode)
- "temp": Temporary files (_tmp/ prefix in cloud, /tmp/bifrost/temp in local)
- "uploads": Files uploaded via form file fields (uploads/ prefix in cloud, /tmp/bifrost/uploads in local)
- Custom names like "reports" or "exports": scoped user-defined storage locations

Internal bucket prefixes "_repo", "_tmp", and "_apps" are blocked as
custom location names.

Usage:
    from bifrost import files

    # Write to workspace (cloud mode by default)
    await files.write("exports/report.csv", data)

    # Write to workspace (local mode)
    await files.write("exports/report.csv", data, mode="local")

    # Read from temp location
    content = await files.read("temp-data.txt", location="temp")

    # Read uploaded file
    content = await files.read("form_id/uuid/filename.txt", location="uploads")
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from collections.abc import AsyncIterable, AsyncIterator
from typing import Literal, TypedDict
from urllib.parse import urlencode, urljoin

import httpx

from .client import get_client, raise_for_status_with_detail
from ._context import resolve_scope, get_caller_solution, get_effective_solution

Mode = Literal["local", "cloud"]
# `location` is a free string. Special names: "workspace", "temp", "uploads".
# Anything else is a freeform user-defined location (e.g. "reports", "exports"),
# except blocked internal prefixes such as "_repo", "_tmp", and "_apps".

# Matches the files.move platform job's timeout, so the SDK never gives up on
# a job that is still allowed to run.
MOVE_TIMEOUT_SECONDS = 4 * 60 * 60


class FileUploadResult(TypedDict):
    """Metadata recorded for an SDK upload."""

    path: str
    size_bytes: int
    sha256: str
    content_type: str


class FileMoveError(RuntimeError):
    """``files.move`` could not move the file; ``status_code`` follows HTTP semantics."""

    def __init__(self, status_code: int, error: str | None, *, job_id: str) -> None:
        super().__init__(
            f"File move failed ({status_code}): {error or 'unknown error'} (platform job {job_id})"
        )
        self.status_code = status_code
        self.error = error
        self.job_id = job_id


class FileMoveJobError(RuntimeError):
    """The move platform job failed or was cancelled.

    ``results`` holds the per-item results when the job carried them (for
    example ``storage_unavailable``), so callers can see what had moved;
    it is ``None`` when the job left none.
    """

    def __init__(self, job_id: str, status: str, error: dict, results: list[dict] | None) -> None:
        super().__init__(
            f"File move platform job {job_id} {status}: {error.get('message') or status}"
        )
        self.job_id = job_id
        self.code = error.get("code")
        self.results = results


async def _run_move_job(
    path: str,
    body: dict,
    *,
    timeout_seconds: float,
    poll_interval_seconds: float,
) -> tuple[str, list[dict]]:
    """Enqueue a files.move job, then poll it with short requests until terminal."""
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be greater than zero.")
    if poll_interval_seconds <= 0:
        raise ValueError("poll_interval_seconds must be greater than zero.")
    client = get_client()
    response = await client.engine_request("POST", f"{path}{_solution_query()}", json=body)
    raise_for_status_with_detail(response)
    job_id = str(response.json()["job_id"])
    deadline = time.monotonic() + timeout_seconds
    while True:
        status_response = await client.engine_request("GET", f"/api/platform-jobs/{job_id}")
        raise_for_status_with_detail(status_response)
        job = status_response.json()
        if job["status"] == "succeeded":
            return job_id, list(job["result"]["results"])
        if job["status"] in ("failed", "cancelled"):
            result = job.get("result")
            results = result.get("results") if isinstance(result, dict) else None
            raise FileMoveJobError(
                job_id,
                job["status"],
                job.get("error") or {},
                list(results) if results is not None else None,
            )
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(poll_interval_seconds)
    raise TimeoutError(f"File move is still running as platform job {job_id}; the move may still be running.")



def _current_context():
    from ._context import _execution_context

    return _execution_context.get()


def _solution_query(solution: str | None = None) -> str:
    params: dict[str, str] = {}
    solution_id = get_effective_solution(solution)
    if solution_id:
        params["solution"] = str(solution_id)
    caller = get_caller_solution()
    if caller:
        params["caller_solution"] = str(caller)
    return f"?{urlencode(params)}" if params else ""


class files:
    """
    File management operations (async).

    Provides safe file access with two storage modes:
    - local: Local filesystem (for CLI usage)
    - cloud: S3 storage (for platform execution, default)

    Every operation sends the ordinary HTTP request through the shared
    ``BifrostClient``: over the worker's private Unix socket when the
    engine injected one, and over the network API otherwise. The worker
    parent owns the pooled database and protected storage credentials;
    an engine child holds neither, and a local attempt never falls back to
    the network API after a failure.

    All operations are performed via HTTP API endpoints. Buffered reads
    accept files up to 32 MiB. Use a signed download URL for larger cloud files.
    """

    @staticmethod
    async def read(
        path: str,
        location: str = "workspace",
        mode: Mode = "cloud",
        scope: str | None = None,
        solution: str | None = None,
    ) -> str:
        """
        Read a text file.

        Args:
            path: File path relative to location root
            location: Storage location. Special: "workspace", "temp", "uploads".
                Freeform names (e.g. "reports") are also allowed; internal
                prefixes "_repo", "_tmp", and "_apps" are blocked.
            mode: Storage mode (local or cloud, default: cloud)
            scope: Org scope. Defaults to the current execution's org.
                Provider orgs may pass an explicit scope to read from another org.

        Example:
            >>> from bifrost import files
            >>> content = await files.read("data/customers.csv")
            >>> uploaded = await files.read("form_id/uuid/file.txt", location="uploads")
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/read{_solution_query(solution)}",
            json={"path": path, "location": location, "mode": mode, "binary": False, "scope": effective_scope},
        )
        raise_for_status_with_detail(response)
        return response.json()["content"]

    @staticmethod
    async def read_versioned(
        path: str,
        location: str = "workspace",
        mode: Mode = "cloud",
        scope: str | None = None,
        solution: str | None = None,
    ) -> dict[str, str]:
        """
        Read a text file together with the version of exactly those bytes.

        One request replaces the ``stat`` / ``read`` / ``stat`` sequence a
        conflict-safe caller would otherwise need: the returned ``version`` is
        the value ``files.stat`` reports for the same content, so it can be
        passed as ``expected_version`` to ``files.write`` or ``files.delete``.

        Args:
            path: File path relative to location root
            location: Storage location (special or freeform)
            mode: Storage mode (local or cloud, default: cloud)
            scope: Org scope; provider-org override allowed.

        Returns:
            dict with keys: content, version

        Example:
            >>> snapshot = await files.read_versioned("state.json", location="reports")
            >>> state = json.loads(snapshot["content"])
            >>> await files.write("state.json", json.dumps(state), location="reports",
            ...                   expected_version=snapshot["version"])
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/read{_solution_query(solution)}",
            json={"path": path, "location": location, "mode": mode, "binary": False, "scope": effective_scope},
        )
        raise_for_status_with_detail(response)
        body = response.json()
        return {"content": body["content"], "version": body["version"]}

    @staticmethod
    async def read_bytes(
        path: str,
        location: str = "workspace",
        mode: Mode = "cloud",
        scope: str | None = None,
    ) -> bytes:
        """
        Read a binary file.

        Args:
            path: File path relative to location root
            location: Storage location (special or freeform)
            mode: Storage mode (local or cloud, default: cloud)
            scope: Org scope; provider-org override allowed.
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/read{_solution_query()}",
            json={"path": path, "location": location, "mode": mode, "binary": True, "scope": effective_scope},
        )
        raise_for_status_with_detail(response)
        import base64
        return base64.b64decode(response.json()["content"])

    @staticmethod
    async def write(
        path: str,
        content: str,
        location: str = "workspace",
        mode: Mode = "cloud",
        expected_version: str | None = None,
        create_only: bool = False,
        scope: str | None = None,
    ) -> None:
        """
        Write text to a file.

        Args:
            path: File path relative to location root
            content: Text content to write
            location: Storage location (special or freeform)
            mode: Storage mode (local or cloud, default: cloud)
            expected_version: Opaque version from ``files.stat`` required for
                a guarded replacement.
            create_only: Create a new file and fail if the path already exists.
            scope: Org scope; provider-org override allowed.
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/write{_solution_query()}",
            json={
                "path": path,
                "content": content,
                "location": location,
                "mode": mode,
                "binary": False,
                "expected_version": expected_version,
                "create_only": create_only,
                "scope": effective_scope,
            },
        )
        raise_for_status_with_detail(response)

    @staticmethod
    async def write_bytes(
        path: str,
        content: bytes,
        location: str = "workspace",
        mode: Mode = "cloud",
        expected_version: str | None = None,
        create_only: bool = False,
        scope: str | None = None,
    ) -> None:
        """
        Write binary data to a file.

        Args:
            path: File path relative to location root
            content: Binary content to write
            location: Storage location (special or freeform)
            mode: Storage mode (local or cloud, default: cloud)
            expected_version: Opaque version from ``files.stat`` required for
                a guarded replacement.
            create_only: Create a new file and fail if the path already exists.
            scope: Org scope; provider-org override allowed.
        """
        import base64
        encoded_content = base64.b64encode(content).decode('utf-8')
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/write{_solution_query()}",
            json={
                "path": path,
                "content": encoded_content,
                "location": location,
                "mode": mode,
                "binary": True,
                "expected_version": expected_version,
                "create_only": create_only,
                "scope": effective_scope,
            },
        )
        raise_for_status_with_detail(response)

    @staticmethod
    async def list(
        directory: str = "",
        location: str = "workspace",
        mode: Mode = "cloud",
        scope: str | None = None,
    ) -> list[str]:
        """
        List files in a directory.

        Args:
            directory: Directory path relative to location root (default: root)
            location: Storage location (special or freeform)
            mode: Storage mode (local or cloud, default: cloud)

        Returns:
            list[str]: List of file and directory names

        Raises:
            ValueError: If path is outside allowed directories

        Example:
            >>> from bifrost import files
            >>> items = await files.list("uploads")
            >>> for item in items:
            ...     print(item)
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/list{_solution_query()}",
            json={"directory": directory, "location": location, "mode": mode, "scope": effective_scope},
        )
        raise_for_status_with_detail(response)
        return response.json()["files"]

    @staticmethod
    async def delete(
        path: str,
        location: str = "workspace",
        mode: Mode = "cloud",
        expected_version: str | None = None,
        scope: str | None = None,
    ) -> None:
        """
        Delete a file.

        Args:
            path: File path relative to location root
            location: Storage location (special or freeform)
            mode: Storage mode (local or cloud, default: cloud)
            expected_version: Opaque version from ``files.stat`` required for
                a guarded delete.
            scope: Org scope; provider-org override allowed.

        Example:
            >>> from bifrost import files
            >>> await files.delete("temp/old_file.txt", location="temp")
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/delete{_solution_query()}",
            json={
                "path": path,
                "location": location,
                "mode": mode,
                "expected_version": expected_version,
                "scope": effective_scope,
            },
        )
        raise_for_status_with_detail(response)

    @staticmethod
    async def move_many(
        items: list[dict[str, str]],
        location: str,
        on_conflict: Literal["error", "rename"] = "error",
        scope: str | None = None,
        timeout_seconds: float = MOVE_TIMEOUT_SECONDS,
        poll_interval_seconds: float = 2,
    ) -> list[dict]:
        """
        Move up to 500 files within one location as a single durable job.

        Each file is copied server-side, its metadata (and so its file-policy
        access) follows it, and the original is deleted only after the copy
        is verified. Items succeed or fail independently; nothing is undone
        when another item fails. Workspace files cannot be moved.

        Args:
            items: ``[{"source": ..., "destination": ...}]``, 1–500 entries.
            location: A non-workspace location (required).
            on_conflict: ``"error"`` fails an item whose destination exists;
                ``"rename"`` uses the first free ``name (n).ext`` instead.
            scope: Org scope; provider-org override allowed. Solution context wins.
            timeout_seconds: How long to wait for the job (default: the job's
                own 4-hour limit). The calling workflow's ``timeout_seconds``
                must be at least this long, including time queued behind other
                moves in the same location.

        Returns:
            One result per item, in request order: ``source``, ``destination``,
            ``path`` (set when renamed), ``renamed``, ``adopted``,
            ``status_code`` (200, 400, 403, 404, 409, 500), and ``error``.
        """
        _, results = await _run_move_job(
            "/api/files/move-many",
            {
                "items": [
                    {"source": item["source"], "destination": item["destination"]}
                    for item in items
                ],
                "location": location,
                "scope": resolve_scope(scope),
                "on_conflict": on_conflict,
            },
            timeout_seconds=timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )
        return results

    @staticmethod
    async def move(
        source: str,
        destination: str,
        location: str,
        on_conflict: Literal["error", "rename"] = "error",
        scope: str | None = None,
        timeout_seconds: float = MOVE_TIMEOUT_SECONDS,
        poll_interval_seconds: float = 2,
    ) -> str:
        """
        Move one file within a location; returns its final path.

        Each call is its own durable job, so move more than one file with
        ``files.move_many``. Raises :class:`FileMoveError` with the item's
        status code when the move fails (for example 409 ``file_exists``).
        See ``files.move_many`` for the arguments.
        """
        job_id, (result,) = await _run_move_job(
            "/api/files/move",
            {
                "source": source,
                "destination": destination,
                "location": location,
                "scope": resolve_scope(scope),
                "on_conflict": on_conflict,
            },
            timeout_seconds=timeout_seconds,
            poll_interval_seconds=poll_interval_seconds,
        )
        if result["status_code"] != 200:
            raise FileMoveError(result["status_code"], result.get("error"), job_id=job_id)
        return result.get("path") or result["destination"]

    @staticmethod
    async def stat(
        path: str,
        location: str = "workspace",
        mode: Mode = "cloud",
        scope: str | None = None,
    ) -> dict:
        """
        Fetch file metadata for conflict-safe workflows.

        The version is the SHA-256 of the content. In cloud mode the server
        reuses the digest while the stored object is unchanged, so only the
        first stat after a change reads the file. Use ``files.read_versioned``
        to read content with its version, and ``files.exists`` when only an
        existence check is needed.

        Returns:
            dict with keys: path, exists, version, size, last_modified, updated_by
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/stat{_solution_query()}",
            json={"path": path, "location": location, "mode": mode, "scope": effective_scope},
        )
        raise_for_status_with_detail(response)
        return response.json()

    @staticmethod
    async def exists(
        path: str,
        location: str = "workspace",
        mode: Mode = "cloud",
        scope: str | None = None,
    ) -> bool:
        """
        Check if a file exists.

        Args:
            path: File path relative to location root
            location: Storage location (special or freeform)
            mode: Storage mode (local or cloud, default: cloud)
            scope: Org scope; provider-org override allowed.
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/exists{_solution_query()}",
            json={"path": path, "location": location, "mode": mode, "scope": effective_scope},
        )
        raise_for_status_with_detail(response)
        return response.json()["exists"]

    @staticmethod
    async def get_signed_url(
        path: str,
        method: Literal["PUT", "GET"] = "PUT",
        content_type: str = "application/octet-stream",
        location: str = "uploads",
        scope: str | None = None,
        expires_in: int = 600,
        *,
        create_only: bool = False,
    ) -> dict:
        """
        Generate a presigned S3 URL for direct file upload or download.

        Args:
            path: File path relative to location root (NOT including scope segment)
            method: "PUT" for upload, "GET" for download
            content_type: MIME type (only used for PUT)
            location: Storage location. Defaults to "uploads" for backwards
                compatibility with form upload flows. Use "workspace" to sign
                URLs for files written via `files.write_bytes(..., location="workspace")`.
            scope: Org scope; provider-org override allowed.
            expires_in: URL lifetime in seconds, from 1 second through 7 days.
            create_only: Require a signed conditional PUT. A deleted key can be recreated until expiry.

        Returns:
            dict with keys: url, path, expires_in, headers. Send all returned headers
            with the signed request; do not attach engine authorization headers.

        Example:
            >>> # Generate a download URL for a file written to workspace
            >>> await files.write_bytes("report.pdf", pdf_bytes, location="workspace")
            >>> signed = await files.get_signed_url(
            ...     "report.pdf", method="GET", location="workspace",
            ...     content_type="application/pdf",
            ... )
        """
        effective_scope = resolve_scope(scope)
        client = get_client()
        response = await client.engine_request(
            "POST",
            f"/api/files/signed-url{_solution_query()}",
            json={
                "path": path,
                "method": method,
                "content_type": content_type,
                "location": location,
                "scope": effective_scope,
                "expires_in": expires_in,
                **({"create_only": True} if create_only else {}),
            },
        )
        raise_for_status_with_detail(response)
        signed = response.json()
        if create_only and httpx.Headers(signed.get("headers", {})).get("If-None-Match") != "*":
            raise RuntimeError("Server did not return a create-only upload")
        return signed

    @staticmethod
    async def upload(
        path: str,
        source: bytes | AsyncIterable[bytes],
        *,
        size: int | None = None,
        content_type: str = "application/octet-stream",
        location: str = "workspace",
        scope: str | None = None,
        sha256: str | None = None,
        create_only: bool = False,
    ) -> FileUploadResult:
        """Upload bytes or a known-length async stream to managed storage.

        Supply the byte count in `size` for a stream. The SDK computes SHA-256
        and checks it against `sha256` when supplied. The upload uses the
        provider's signed request headers and records metadata through Bifrost
        after storage accepts the PUT. A completion failure can leave the
        object in storage with its metadata still unfinalized.
        """
        if size is None and isinstance(source, bytes):
            size = len(source)
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError("files.upload requires a nonnegative byte count for a stream")
        if sha256 is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
            raise ValueError("files.upload requires a hexadecimal SHA-256 digest")

        digest = hashlib.sha256()
        expected_size = size
        verified = False

        def verify_digest() -> None:
            nonlocal verified
            if sha256 is not None and digest.hexdigest() != sha256.lower():
                raise ValueError("files.upload source did not match the expected SHA-256")
            verified = True

        async def checked_chunks(chunks: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
            transferred = 0
            last = b""
            async for chunk in chunks:
                if not chunk:
                    continue
                transferred += len(chunk)
                if transferred > expected_size:
                    raise ValueError("files.upload source exceeded the expected byte count")
                digest.update(chunk)
                if transferred == expected_size:
                    # Hold the final chunk until EOF and digest verification so
                    # storage cannot accept a full request whose source failed.
                    last = chunk
                else:
                    yield chunk
            if transferred != expected_size:
                raise ValueError("files.upload source ended before the expected byte count")
            verify_digest()
            if last:
                yield last

        body: bytes | AsyncIterator[bytes]
        if isinstance(source, bytes):
            if len(source) != size:
                raise ValueError("files.upload source did not match the expected byte count")
            digest.update(source)
            verify_digest()
            body = source
        else:
            body = checked_chunks(source)

        client = get_client()
        effective_scope = resolve_scope(scope)
        solution_query = _solution_query()
        signed = await files.get_signed_url(
            path, method="PUT", content_type=content_type, location=location, scope=effective_scope,
            create_only=create_only,
        )
        if size == 0 and not isinstance(body, bytes):
            await anext(body, None)
            body = b""
        headers = httpx.Headers(signed["headers"])
        headers.setdefault("Content-Type", content_type)
        if headers.setdefault("Content-Length", str(size)) != str(size):
            raise ValueError("files.upload signed length does not match the expected byte count")
        url = urljoin(f"{client.api_url}/", signed["url"])
        async with httpx.AsyncClient(timeout=httpx.Timeout(60.0), follow_redirects=False) as storage:
            try:
                async with storage.stream("PUT", url, headers=headers, content=body) as put:
                    if not put.is_success:
                        raise RuntimeError(f"files.upload storage PUT failed (HTTP {put.status_code})")
            except httpx.RequestError:
                raise RuntimeError("files.upload could not complete the storage PUT") from None

        if not verified:
            raise RuntimeError("files.upload storage returned before consuming the source")

        result: FileUploadResult = {
            "path": path,
            "size_bytes": size,
            "sha256": digest.hexdigest(),
            "content_type": headers["Content-Type"],
        }
        response = await client.engine_request(
            "POST",
            "/api/files/complete-upload",
            params=solution_query.removeprefix("?"),
            json={**result, "location": location, "scope": effective_scope},
        )
        raise_for_status_with_detail(response)
        return result

    @staticmethod
    async def search(
        query: str,
        *,
        is_regex: bool = False,
        case_sensitive: bool = False,
        include_pattern: str | None = None,
        source: str = "all",
        solution_id: str | None = None,
        output_mode: str = "content",
        context_lines: int = 1,
        limit: int = 25,
        cursor: str | None = None,
    ) -> dict:
        """
        Search workspace and Solution source like grep, one page at a time.

        Note:
            Unlike the other ``files`` methods, ``search`` has no ``scope`` parameter.
            It searches source, not runtime file bytes: the instance ``_repo/``
            workspace and every Solution install's deployed source.

        Args:
            query: Literal text, or a Python ``re`` pattern when ``is_regex`` is true.
            is_regex: Treat query as a regular expression (default: False).
            case_sensitive: Case-sensitive matching (default: False).
            include_pattern: ripgrep-style glob, e.g. ``"*.py"`` or ``"workflows/**"``.
            source: ``"all"`` (default), ``"workspace"``, or ``"solutions"``.
            solution_id: Restrict to one Solution install's source.
            output_mode: ``"content"`` (matching lines) or ``"files"`` (one entry per file).
            context_lines: Lines of context around each match (0-5, default 1).
            limit: Results per page (1-200, default 25).
            cursor: ``next_cursor`` from the previous page of this exact search.

        Returns:
            dict with keys: query, output_mode, matches, files, returned,
            has_more_matches, response_complete, next_cursor, guidance,
            search_time_ms. Each match has file_path, line, column, text,
            context_before, context_after, and source (kind, solution_slug,
            editable).

        Example:
            >>> from bifrost import files
            >>> cursor = None
            >>> while True:
            ...     page = await files.search("TODO", include_pattern="*.py", cursor=cursor)
            ...     for m in page["matches"]:
            ...         print(f"{m['file_path']}:{m['line']}: {m['text']}")
            ...     if page["response_complete"]:
            ...         break
            ...     cursor = page["next_cursor"]
        """
        body: dict = {
            "query": query,
            "is_regex": is_regex,
            "case_sensitive": case_sensitive,
            "source": source,
            "output_mode": output_mode,
            "context_lines": context_lines,
            "limit": limit,
        }
        if include_pattern is not None:
            body["include_pattern"] = include_pattern
        if solution_id is not None:
            body["solution_id"] = solution_id
        if cursor is not None:
            body["cursor"] = cursor
        client = get_client()
        response = await client.engine_request("POST", "/api/files/search", json=body)
        raise_for_status_with_detail(response)
        return response.json()
